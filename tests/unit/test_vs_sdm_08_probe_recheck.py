# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-08 任务 2.1–2.2 — 激活与准入复核、请求内范围复核探针。

激活与请求准入复核源绑定、凭据资格、审批与活动发布：queryable 为真但范围证据
缺失时目标查询在业务读取前拒绝；绑定清单漂移到其他域、伴生模型半完成激活、
查询凭据未配置同样禁止读取。恢复顺序记录在用例中：修复漂移的信任输入，恢复
源 queryable 状态并重新激活（漂移复核已撤记录），或恢复凭据后重新装配。

VS-SDM-014 之后每次执行只有一笔整体 SQL 提交，EP8.3 组合探针在执行器的两个
阶段（首次提交前、交付前）重读两侧证据并与请求钉住记录比较：撤权、过期、版本
切换或收窄到已核准计划之下都终止请求。提交期间撤权由交付前探针捕获——结果
已到达 SDM 服务并返回，但在交付前丢弃，零交付、零新增提交。纠错与并发主体
不共享权限：纠错第二发在同一个钉住范围内执行，越权首发零提交；并发请求各自
解析证据，一个主体撤权不影响另一主体。拒绝在线上只暴露受控错误，列名与范围
原因留在服务端。
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Callable
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    CODE,
    DETAIL_SQL,
    METADATA_VALUE,
    NS,
    QUERY_REF,
    SRC,
    SQL_PATH,
    QueryFixtureServer,
    make_context,
    make_executor,
    sql_envelope,
)
from vs_sdm_05_harness import (
    APPROVED_COLUMNS,
    TEST_SUBJECT,
    ServeStack,
    StubSqlWriter,
    TrustState,
    activated,
    fixture_credential,
    fixture_grant,
    fixture_scope_resolver,
    fixture_server,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
)
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CODE,
    JOIN_INNER_SQL,
    FederationServeStack,
    FederationTrust,
    respond_join_inner,
)
from sdm_connector.credentials import SdmCredentialResolver
from sdm_connector.query_credentials import BearerQueryCredentialProvider
from sdm_connector.query_executor import SdmExecutionFailed, SdmExecutionRefused
from sdm_connector.readiness import READY_FLAG_FIELD
from sdm_connector.scope_resolution import ModelScopeEvidence, RequestScopePin
from sdm_connector.sql_pushdown import SdmPushdownEngine, SdmSqlClient

pytestmark = pytest.mark.unit

OTHER_SUBJECT = "user-sdm-08-b"
OTHER_NAMESPACE = "ns-sdm-08-other"
SUBJECT_04 = "user-sdm-04"  # the subject make_context pins
WITHOUT_FILTER_COLUMN = ("id", "materials_id", "materials_name", "material_necessity", "materials_type")
MINIMAL_PAIR = ("id", "materials_id", "materials_name")
OVERBROAD_SQL = "SELECT materials_name, copy_cnt FROM sdm_gz.item_material_requirement ORDER BY id"
MINIMAL_SQL = "SELECT materials_name FROM sdm_gz.item_material_requirement ORDER BY id"
# A deployment environment carrying only the metadata credential: the query
# reference resolves to nothing, so no SQL submission can be authenticated.
METADATA_ONLY_ENV = {"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE}
# The SDM-computed answer to the minimal projection — the shape the narrow
# plans below ask the service for.
MINIMAL_ANSWER = sql_envelope(
    ("materials_name",),
    [{"materials_name": "材料-0001"}, {"materials_name": "材料-0002"}],
    types={"materials_name": "Utf8"},
)

GrantStore = dict[tuple[str, str, str], dict[str, Any]]
ScopeStore = dict[tuple[str, str], dict[str, Any]]


def backend_with_environ(server: Any, environ: dict[str, str]) -> Any:
    """A backend factory whose SQL client resolves its credential from ``environ``.

    Local helper for a harness gap: after 014 the serve builds its SQL client
    at assembly from the 04 harness's fixed credential, and the 05 harness's
    ``CREDENTIAL_ENV`` is consumed by no seam, so a missing query credential
    is simulated by injecting a client whose environment lacks the entry.
    """
    provider = BearerQueryCredentialProvider(resolver=SdmCredentialResolver(environ=environ), ref=QUERY_REF)
    client = SdmSqlClient(server.endpoint, SQL_PATH, credential_provider=provider)
    return lambda: SdmPushdownEngine(client=client)  # noqa: E731 — one backend per execution


def pin_of(evidence: ModelScopeEvidence, *, subject: str = SUBJECT_04, namespace: str = NS) -> RequestScopePin:
    """The request pin one resolved evidence record produces."""
    return RequestScopePin(
        subject=subject,
        namespace_id=namespace,
        model_code=evidence.model_code,
        credential_ref="sdm-query",
        authorized_columns=evidence.authorized_columns,
        credential_scope_columns=evidence.credential_scope_columns,
        authorization_version=evidence.subject_version,
        credential_version=evidence.credential_version,
        row_policy_ref=evidence.row_policy_ref,
        detail_fetch_allowed=evidence.detail_fetch_allowed,
    )


def zero_business_reads(server: Any) -> bool:
    """Whether the fixture server saw no business request at all.

    After 014 the only business read is one POST to the formal SQL path; the
    legacy rowset GET path is still recorded so a zero-read assertion covers
    both.
    """
    return server.sql_requests() == [] and server.business_requests() == []


class TestPinReVerification:
    """每个探针阶段重读证据并与钉住记录比较，漂移与收窄一律拒绝。"""

    def evidence(
        self,
        grants: GrantStore | None = None,
        scopes: ScopeStore | None = None,
    ) -> tuple[dict[str, ModelScopeEvidence], Any, GrantStore, ScopeStore]:
        """One resolver pass plus the mutable stores it reads, keyed like the stubs."""
        grants = grants if grants is not None else {(SUBJECT_04, NS, CODE): fixture_grant(APPROVED_COLUMNS)}
        scopes = scopes if scopes is not None else {(NS, CODE): fixture_credential(APPROVED_COLUMNS)}
        resolver = fixture_scope_resolver(grants, scopes)
        evidence = resolver.resolve(SUBJECT_04, NS, {CODE: frozenset(APPROVED_COLUMNS)})
        return evidence, resolver, grants, scopes

    def test_an_unchanged_pin_reproves(self) -> None:
        evidence, resolver, _, _ = self.evidence()
        resolver.verify_pins({CODE: pin_of(evidence[CODE])})  # no refusal

    def test_a_withdrawn_grant_refuses(self) -> None:
        evidence, resolver, grants, _ = self.evidence()
        del grants[(SUBJECT_04, NS, CODE)]
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-missing"

    def test_an_expired_grant_refuses_mid_request(self) -> None:
        evidence, resolver, grants, _ = self.evidence()
        grants[(SUBJECT_04, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, valid_until=1.0)
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-expired"

    def test_a_subject_version_switch_refuses(self) -> None:
        evidence, resolver, grants, _ = self.evidence()
        grants[(SUBJECT_04, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, version="v-switched")
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-drift"

    def test_a_credential_version_switch_refuses(self) -> None:
        evidence, resolver, _, scopes = self.evidence()
        scopes[(NS, CODE)] = fixture_credential(APPROVED_COLUMNS, version="v-switched")
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-drift"

    def test_a_narrowed_grant_refuses(self) -> None:
        evidence, resolver, grants, _ = self.evidence()
        grants[(SUBJECT_04, NS, CODE)] = fixture_grant(WITHOUT_FILTER_COLUMN)
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-narrowed"
        assert "copy_cnt" in str(refused.value)

    def test_a_narrowed_credential_refuses(self) -> None:
        evidence, resolver, _, scopes = self.evidence()
        scopes[(NS, CODE)] = fixture_credential(WITHOUT_FILTER_COLUMN)
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "scope-evidence-narrowed"

    def test_a_row_policy_switch_refuses(self) -> None:
        evidence, resolver, grants, _ = self.evidence()
        grants[(SUBJECT_04, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, policy="other-row-policy")
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins({CODE: pin_of(evidence[CODE])})
        assert refused.value.reason == "row-policy-unproven"

    def test_each_participant_is_pinned_separately(self) -> None:
        """联邦逐模型钉住：伴生收窄拒绝，主模型的钉住不受影响地复核通过。"""
        grants: GrantStore = {
            (SUBJECT_04, NS, CODE): fixture_grant(APPROVED_COLUMNS),
            (SUBJECT_04, NS, COMPANION_CODE): fixture_grant(COMPANION_APPROVED),
        }
        scopes: ScopeStore = {
            (NS, CODE): fixture_credential(APPROVED_COLUMNS),
            (NS, COMPANION_CODE): fixture_credential(COMPANION_APPROVED),
        }
        resolver = fixture_scope_resolver(grants, scopes)
        evidence = resolver.resolve(
            SUBJECT_04, NS, {CODE: frozenset(APPROVED_COLUMNS), COMPANION_CODE: frozenset(COMPANION_APPROVED)}
        )
        pins = {code: pin_of(evidence[code]) for code in evidence}
        resolver.verify_pins(pins)  # both prove
        grants[(SUBJECT_04, NS, COMPANION_CODE)] = fixture_grant(("id", "materials_id"))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.verify_pins(pins)
        assert refused.value.reason == "scope-evidence-narrowed"
        grants[(SUBJECT_04, NS, COMPANION_CODE)] = fixture_grant(COMPANION_APPROVED)
        resolver.verify_pins({CODE: pins[CODE]})  # the primary pin still proves


class TestFirstReadRecheck:
    """首次提交前复核：证据在批准后撤下或换版，计划零业务请求终止。"""

    async def _execute_with_pin_drift(self, mutate: Callable[[GrantStore, ScopeStore], None]) -> None:
        server = QueryFixtureServer()
        grants: GrantStore = {(SUBJECT_04, NS, CODE): fixture_grant(APPROVED_COLUMNS)}
        scopes: ScopeStore = {(NS, CODE): fixture_credential(APPROVED_COLUMNS)}
        resolver = fixture_scope_resolver(grants, scopes)
        evidence = resolver.resolve(SUBJECT_04, NS, {CODE: frozenset(APPROVED_COLUMNS)})
        pins = {CODE: pin_of(evidence[CODE])}
        mutate(grants, scopes)
        context = make_context(server.endpoint, probe=lambda: resolver.verify_pins(pins))
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "revoked"
        assert zero_business_reads(server)
        server.close()

    async def test_a_grant_withdrawn_after_approval_refuses_before_the_first_read(self) -> None:
        def mutate(grants: GrantStore, scopes: ScopeStore) -> None:
            del grants[(SUBJECT_04, NS, CODE)]

        await self._execute_with_pin_drift(mutate)

    async def test_a_credential_version_switched_after_approval_refuses_before_the_first_read(self) -> None:
        def mutate(grants: GrantStore, scopes: ScopeStore) -> None:
            scopes[(NS, CODE)] = fixture_credential(APPROVED_COLUMNS, version="v-switched")

        await self._execute_with_pin_drift(mutate)


class TestServeStageRecheck:
    """serve 级阶段复核：提交期间收窄或换版，结果到达后交付前丢弃，纠错重发零新增提交。"""

    async def test_a_narrowing_during_submission_stops_the_delivery(
        self, tmp_path, caplog: pytest.LogCaptureFixture
    ) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def narrow_on_submission() -> None:
            stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(WITHOUT_FILTER_COLUMN)

        server.sql_service.on_submit = narrow_on_submission
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert len(server.sql_requests()) == 1  # the plan went once; the result arrived, never delivered
        assert server.business_requests() == []  # no model rowset page on any path
        assert len(stack.writer.correct_calls) == 1  # the refused delivery triggered exactly one correction
        assert len(stack.probes) == 1 and stack.probes[0].calls == 3
        # before-first-read passed, before-delivery refused, the corrected shot's first probe refused again
        # 脱敏：线上正文、审计记录与服务端日志都不携带列名或范围原因
        assert "copy_cnt" not in json.dumps(body)
        assert "scope-evidence" not in json.dumps(body)
        assert "copy_cnt" not in str(stack.audit)
        assert all("copy_cnt" not in record.getMessage() for record in caplog.records)
        server.close()

    async def test_a_version_switch_during_submission_stops_the_delivery(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def switch_on_submission() -> None:
            stack.credential_scopes[(NS, CODE)] = fixture_credential(APPROVED_COLUMNS, version="v-switched")

        server.sql_service.on_submit = switch_on_submission
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body  # rows were computed by the service, never delivered
        assert len(server.sql_requests()) == 1  # one submission; the corrected shot never reached the service
        assert server.business_requests() == []
        assert len(stack.probes) == 1 and stack.probes[0].calls == 3
        server.close()

    async def test_a_narrowing_between_requests_repins_without_probe_drift(self, tmp_path) -> None:
        """请求之间收窄证据走解析期重新钉住，新请求按新证据交付。"""
        server = fixture_server(rows=2)
        server.sql_service.respond_default(200, MINIMAL_ANSWER)  # the minimal projection, not the detail one
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(MINIMAL_SQL))
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(MINIMAL_PAIR)
        stack.credential_scopes[(NS, CODE)] = fixture_credential(MINIMAL_PAIR)
        body = serve_body(await post_invoke(stack, sql_payload(MINIMAL_SQL)))
        assert len(body["result"]["resultRows"]) == 2
        server.close()

    def _trust(self, directory: pathlib.Path, server: Any) -> TrustState:
        """An activated trust state under its own directory."""
        directory.mkdir()
        trust = TrustState(directory, server.endpoint)
        activated(trust)
        return trust

    def as_subject(self, stack: ServeStack, subject: str) -> None:
        """Re-point the stack's identity stub at another subject."""
        original_resolve = stack.provider.resolve

        def resolve_as_subject(token: Any) -> Any:
            identity = original_resolve(token)
            identity.principal.user_id = subject
            return identity

        stack.provider.resolve = resolve_as_subject  # type: ignore[method-assign]

    async def test_concurrent_subjects_do_not_share_permissions(self, tmp_path) -> None:
        """并发主体各自解析证据：一个主体正常交付，另一个主体证据缺失拒绝。"""
        server_a = fixture_server(rows=2)
        trust_a = self._trust(tmp_path / "a", server_a)
        activated(trust_a)
        stack_a = ServeStack(trust_a, server_a)
        server_b = fixture_server(rows=2)
        trust_b = self._trust(tmp_path / "b", server_b)
        activated(trust_b)
        stack_b = ServeStack(trust_b, server_b)
        self.as_subject(stack_b, OTHER_SUBJECT)
        del stack_b.subject_grants[(TEST_SUBJECT, NS, CODE)]  # the other subject holds no grant

        body_a, body_b = await asyncio.gather(
            post_invoke(stack_a, sql_payload()),
            post_invoke(stack_b, sql_payload()),
        )
        delivered = serve_body(body_a)
        assert len(delivered["result"]["resultRows"]) == 2  # subject A delivered under its own pin
        refused = refusal_body(body_b)
        assert refused["statusCode"] == 403  # subject B's missing evidence refused only B
        server_a.close()
        server_b.close()

    async def test_concurrent_subjects_deliver_their_own_scopes(self, tmp_path) -> None:
        server_a = fixture_server(rows=2)
        trust_a = self._trust(tmp_path / "a", server_a)
        stack_a = ServeStack(trust_a, server_a)
        server_b = fixture_server(rows=2)
        server_b.sql_service.respond_default(200, MINIMAL_ANSWER)  # SDM answers the minimal projection only
        trust_b = self._trust(tmp_path / "b", server_b)
        stack_b = ServeStack(trust_b, server_b, writer=StubSqlWriter(MINIMAL_SQL))
        self.as_subject(stack_b, OTHER_SUBJECT)
        stack_b.subject_grants[(OTHER_SUBJECT, NS, CODE)] = fixture_grant(MINIMAL_PAIR)
        stack_b.credential_scopes[(NS, CODE)] = fixture_credential(MINIMAL_PAIR)

        body_a, body_b = await asyncio.gather(
            post_invoke(stack_a, sql_payload()),
            post_invoke(stack_b, sql_payload(MINIMAL_SQL)),
        )
        wide = serve_body(body_a)["result"]["resultRows"]
        narrow = serve_body(body_b)["result"]["resultRows"]
        assert set(wide[0]) == {"materials_name", "copy_cnt", "material_necessity"}
        assert set(narrow[0]) == {"materials_name"}  # B's narrower pin never saw A's scope
        # B's approved plan is the narrow projection; the wider columns never left COA for B
        assert "copy_cnt" in server_a.sql_requests()[0]["body"]["statement"]
        assert "copy_cnt" not in server_b.sql_requests()[0]["body"]["statement"]
        assert server_a.business_requests() == [] and server_b.business_requests() == []
        server_a.close()
        server_b.close()

    async def test_correction_cannot_widen_the_scope(self, tmp_path) -> None:
        """纠错第二发在同一钉住范围内执行：越权首发零提交，修正后交付。"""
        server = fixture_server(rows=2)
        server.sql_service.respond_default(200, MINIMAL_ANSWER)  # SDM answers the minimal projection only
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        writer = StubSqlWriter(MINIMAL_SQL)

        async def generate(question: str, **kwargs: Any) -> Any:
            writer.generate_calls.append({"question": question})
            result = writer._result()
            result.sql = OVERBROAD_SQL  # the first shot reaches beyond the narrowed grant
            return result

        writer.generate = generate  # type: ignore[method-assign]
        stack = ServeStack(trust, server, writer=writer)
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(MINIMAL_PAIR)
        stack.credential_scopes[(NS, CODE)] = fixture_credential(MINIMAL_PAIR)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 2 and set(rows[0]) == {"materials_name"}
        assert len(writer.correct_calls) == 1  # the refused shot triggered exactly one correction
        assert len(server.sql_requests()) == 1  # only the corrected shot reached the service
        assert "copy_cnt" not in server.sql_requests()[0]["body"]["statement"]  # the overbroad shot never left
        assert server.business_requests() == []
        server.close()


class TestAdmissionAndActivationRecheck:
    """激活与准入复核：queryable 为真不等于可读，恢复顺序记录在用例中。"""

    async def test_queryable_source_without_subject_evidence_refuses_and_recovers(self, tmp_path) -> None:
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        del stack.subject_grants[(TEST_SUBJECT, NS, CODE)]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert zero_business_reads(server)
        # 恢复顺序：补回主体授权记录即可，证据按请求重读，无需重启
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS)
        recovered = serve_body(await post_invoke(stack, sql_payload()))
        assert len(recovered["result"]["resultRows"]) == 2
        server.close()

    async def test_queryable_source_without_credential_evidence_refuses_and_recovers(self, tmp_path) -> None:
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        del stack.credential_scopes[(NS, CODE)]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert zero_business_reads(server)
        stack.credential_scopes[(NS, CODE)] = fixture_credential(APPROVED_COLUMNS)
        recovered = serve_body(await post_invoke(stack, sql_payload()))
        assert len(recovered["result"]["resultRows"]) == 2
        server.close()

    async def test_a_binding_moved_to_another_domain_refuses_and_recovers(self, tmp_path) -> None:
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        manifest_path = tmp_path / "binding-manifest.json"
        original = manifest_path.read_text(encoding="utf-8")
        document = json.loads(original)
        entries = document["entries"]
        entries[f"{OTHER_NAMESPACE}/{SRC}/{CODE}"] = entries[f"{NS}/{SRC}/{CODE}"]
        del entries[f"{NS}/{SRC}/{CODE}"]
        manifest_path.write_text(json.dumps(document), encoding="utf-8")
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502  # the drift verify refuses before any read
        assert body["error"] == "DataSourceUnavailableError"
        assert zero_business_reads(server)
        # 恢复顺序：恢复绑定清单 → 源 queryable 标志已被漂移撤回，恢复为真 →
        # 重新激活发布指纹（漂移复核已撤记录）→ 请求恢复，无需重启
        manifest_path.write_text(original, encoding="utf-8")
        trust.source_row[READY_FLAG_FIELD] = True
        trust.coordinator.activate(NS, SRC, CODE)
        recovered = serve_body(await post_invoke(stack, sql_payload()))
        assert len(recovered["result"]["resultRows"]) == 2
        server.close()

    async def test_a_half_completed_activation_refuses_and_recovers(self, tmp_path) -> None:
        loopback = QueryFixtureServer()
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate(companion=False)
        stack = FederationServeStack(trust, loopback, writer=StubSqlWriter(JOIN_INNER_SQL))
        respond_join_inner(stack.service)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stack.service.requests == [] and loopback.business_requests() == []
        # 恢复顺序：补齐伴生模型的激活记录后，联邦请求立即恢复，仍是一笔 SQL 提交
        trust.activate()
        recovered = serve_body(await post_invoke(stack, sql_payload()))
        assert len(recovered["result"]["resultRows"]) == 2
        assert len(stack.service.requests) == 1 and loopback.business_requests() == []
        loopback.close()

    async def test_a_missing_query_credential_refuses_and_recovers(self, tmp_path) -> None:
        """查询凭据缺失：SQL 提交前受控失败（502），无业务请求、无交付；补齐凭据后重新装配即恢复。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, backend_factory=backend_with_environ(server, METADATA_ONLY_ENV))
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body
        assert zero_business_reads(server)  # nothing is sent without a credential
        # 恢复顺序：恢复凭据条目对应的凭据并重新装配 serve
        recovered_stack = ServeStack(trust, server)
        recovered = serve_body(await post_invoke(recovered_stack, sql_payload()))
        assert len(recovered["result"]["resultRows"]) == 2
        assert len(server.sql_requests()) == 1 and server.business_requests() == []
        server.close()
