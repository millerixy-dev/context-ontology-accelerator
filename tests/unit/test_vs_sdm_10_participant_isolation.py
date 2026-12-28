# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-10 — 参与模型隔离（任务 1.1–1.2）的 serve 级验收。

A 就绪、B 未就绪：仅查 A 的结果与权限在联邦启停两栈完全一致，提交体只携带 A 的
绑定，B 的就绪记录从未被核验、行集路径零请求；引用 B 的联合计划在两侧业务读取前
整体拒绝，不退化成只执行 A。别名连接、跨库、未知关系、未批准关系与纠错后引入 B
的新计划都按计划解析重新核验；非法的静态联邦配置仍在启动时拒绝。

VS-SDM-014 之后执行是整体 SQL 下推：一次执行恰好一笔提交，提交体逐参与者携带
绑定，不存在跨参与方的分页读取或会话；参与者回显缺失、多出或漂移到其他模型时
整单在交付前失败，零交付。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    ARN,
    DATABASE,
    DETAIL_COLUMNS,
    NS,
    SRC,
    TABLE,
    SqlFixtureService,
    sql_envelope,
)
from vs_sdm_05_harness import (
    DETAIL_TYPES,
    SERVE_ORIGIN,
    SERVE_PORT,
    SNAPSHOT_BASIS,
    TEST_SUBJECT,
    TEST_TOKEN_VALUE,
    StubSqlWriter,
    canned_detail,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
    stage_outcomes,
)
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CODE,
    COMPANION_TABLE,
    JOIN_CROSS_DB_SQL,
    JOIN_INNER_SQL,
    JOIN_NO_FK_SQL,
    JOIN_UNKNOWN_SQL,
    FederationTrust,
    QueryFixtureServer,
    build_companion_entry,
    companion_protocol,
    federation_stack,
    join_participants,
    respond_join_inner,
)
from vs_sdm_07_harness import (
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    QUERY_VALUE,
    ContractRecordingServer,
    admit_named_source_in_dynamo,
    build_named_entry,
    named_protocol_doc,
    stub_replay_admission,
    write_named_serve_config,
    write_named_trust_files,
)
from sdm_connector.readiness import (
    READY_FLAG_FIELD,
    ActivationCoordinator,
    BindingManifest,
    ConnectorRegistry,
    ReadinessRecordStore,
    VersionManifest,
)

pytestmark = pytest.mark.unit

DETAIL_SQL = f"SELECT materials_name, copy_cnt, material_necessity FROM {DATABASE}.{TABLE} ORDER BY id"
UNAUTHORIZED_SQL = f"SELECT materials_name, warehouse_code FROM {DATABASE}.{TABLE} ORDER BY id"
# The join resolved through table aliases: r and m name the two participants.
JOIN_UNQUALIFIED_ON_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON materials_id = materials_id ORDER BY r.id"
)
FOREIGN_CODE = "S00000Z"

DETAIL_GRANT = ("id", "materials_id", "materials_name", "copy_cnt", "material_necessity")
NAMED_PARTICIPANTS = [{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS}]
SOURCES_TABLE = "test-sdm-10-isolation"


# -- factory replay helpers (the 07 integration module is not a harness) ------


def prepare_replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process environment one factory replay needs."""
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", QUERY_VALUE)
    monkeypatch.setenv("SDM_SQL_LLM_FACTORY", "vs_sdm_07_stubs:sql_llm_client")
    monkeypatch.setenv("SDM_SQL_VECTOR_FACTORY", "vs_sdm_07_stubs:sql_vector_client")
    monkeypatch.setenv("SOURCES_TABLE", SOURCES_TABLE)
    monkeypatch.setenv("SCL_DISABLE_CEDAR", "true")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)


def write_federated_files(server: ContractRecordingServer, tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    """The two-model trust files and their SQL-only serve configuration file."""
    entry = build_named_entry(server.endpoint)
    paths = write_named_trust_files(
        tmp_path, server.endpoint, entry, approved=DETAIL_GRANT, companion_entry=build_companion_entry()
    )
    return (
        write_named_serve_config(
            tmp_path,
            paths,
            federation_models=(COMPANION_CODE,),
            scope_columns={NAMED_CODE: DETAIL_GRANT, COMPANION_CODE: COMPANION_APPROVED},
        ),
        paths,
    )


def activate_models(paths: dict[str, Path], codes: tuple[str, ...]) -> None:
    """Publish readiness records for ``codes`` over the file-backed trust stores."""
    source_row: dict[str, Any] = {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "datasourceId": SRC,
        "configuration": json.dumps({"connectorFunctionArn": ARN, "databaseName": DATABASE, "tableFilter": ""}),
        READY_FLAG_FIELD: False,
    }

    def run_federation_branch(namespace_id: str, source_id: str, datasource_id: str) -> dict[str, Any]:
        source_row[READY_FLAG_FIELD] = True
        return {READY_FLAG_FIELD: True}

    coordinator = ActivationCoordinator(
        registry=ConnectorRegistry.from_path(paths["registry"]),
        version_manifest=VersionManifest(paths["versions"]),
        binding_manifest=BindingManifest(paths["bindings"]),
        readiness_store=ReadinessRecordStore(paths["readiness"]),
        sources_reader=lambda namespace_id, source_id: source_row if (namespace_id, source_id) == (NS, SRC) else None,
        federation_runner=run_federation_branch,
    )
    for code in codes:
        coordinator.activate(NS, SRC, code)


async def invoke(app: Any, payload: dict[str, Any]) -> httpx.Response:
    """One /invoke request against the in-process factory app."""
    headers = {"host": f"127.0.0.1:{SERVE_PORT}", "authorization": f"Bearer {TEST_TOKEN_VALUE}"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=SERVE_ORIGIN) as client:
        return await client.post("/invoke", json=payload, headers=headers)


# -- the in-process stack helpers ---------------------------------------------


def federated_stack(tmp_path: Any, sql: str, **kwargs: Any) -> tuple[Any, Any]:
    """An activated federated serve stack (or a primary-only one) with one pinned statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


def no_submissions(stack: Any) -> bool:
    """Whether the canned SQL service saw no submission at all."""
    return stack.service.requests == []


def submissions(stack: Any) -> list[dict[str, Any] | None]:
    """The SQL service bodies this stack submitted."""
    return list(stack.service.requests)


def respond_detail(stack: Any) -> None:
    """The canned single-model detail answer with the primary's binding echoed."""
    stack.service.respond_default(200, sql_envelope(DETAIL_COLUMNS, canned_detail(2), types=DETAIL_TYPES))


def verified_codes(trust: FederationTrust) -> list[str]:
    """Wrap the coordinator so every readiness verification is recorded by model code."""
    codes: list[str] = []
    original = trust.coordinator.verify

    def spy(namespace_id: str, source_id: str, code: str) -> dict[str, Any]:
        codes.append(code)
        return original(namespace_id, source_id, code)

    trust.coordinator.verify = spy  # type: ignore[method-assign]
    return codes


class TestUnreadyCompanionIsolation:
    """任务 1.1：B 未就绪不阻断 A，A 的结果与权限在联邦启停两栈一致。"""

    async def test_an_unready_companion_does_not_block_the_primary_single_table(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        codes = verified_codes(stack.trust)
        respond_detail(stack)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert body["result"]["resultRows"]  # A's rows are delivered
        submitted = submissions(stack)
        assert len(submitted) == 1  # one whole-plan SQL submission for A
        assert submitted[0] is not None and submitted[0]["participants"] == [
            {"code": "S00017H", "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS}
        ]  # the binding echo names A only
        assert loopback.business_requests() == []  # the model rowset path saw nothing
        assert COMPANION_CODE not in codes  # B's readiness was never consulted
        loopback.close()

    async def test_the_primary_single_table_matches_the_federation_off_stack(self, tmp_path) -> None:
        loopback_on, stack_on = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        respond_detail(stack_on)
        rows_on = serve_body(await post_invoke(stack_on, sql_payload()))["result"]["resultRows"]
        loopback_off, stack_off = federated_stack(tmp_path, DETAIL_SQL, federation=False)
        respond_detail(stack_off)
        rows_off = serve_body(await post_invoke(stack_off, sql_payload()))["result"]["resultRows"]
        assert rows_on == rows_off
        assert [column for column in rows_on[0]] == [column for column in rows_off[0]]
        assert len(submissions(stack_on)) == 1 and len(submissions(stack_off)) == 1
        assert loopback_on.business_requests() == [] and loopback_off.business_requests() == []
        loopback_on.close()
        loopback_off.close()

    async def test_the_primary_permissions_match_the_federation_off_stack(self, tmp_path) -> None:
        """A 的越权列在两栈同样拒绝，且拒绝发生在任何业务读取之前。"""
        loopback_on, stack_on = federated_stack(tmp_path, UNAUTHORIZED_SQL, companion=False)
        body_on = refusal_body(await post_invoke(stack_on, sql_payload()))
        loopback_off, stack_off = federated_stack(tmp_path, UNAUTHORIZED_SQL, federation=False)
        body_off = refusal_body(await post_invoke(stack_off, sql_payload()))
        assert {key: value for key, value in body_on.items() if key != "requestId"} == {
            key: value for key, value in body_off.items() if key != "requestId"
        }
        assert body_on["statusCode"] == 403
        assert no_submissions(stack_on) and no_submissions(stack_off)
        assert loopback_on.business_requests() == [] and loopback_off.business_requests() == []
        loopback_on.close()
        loopback_off.close()

    async def test_an_unready_companion_needs_no_scope_evidence_at_entry(self, tmp_path) -> None:
        """入口不再为 B 解析范围证据：撤销调用方对 B 的全部授权，A 仍可交付。"""
        loopback, stack = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        del stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]
        del stack.credential_scopes[(NS, COMPANION_CODE)]
        respond_detail(stack)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert body["result"]["resultRows"]
        submitted = submissions(stack)
        assert len(submitted) == 1 and submitted[0] is not None
        assert [binding["code"] for binding in submitted[0]["participants"]] == ["S00017H"]
        assert loopback.business_requests() == []
        loopback.close()


class TestWholePlanSubmission:
    """任务 1.2 / VS-SDM-014：联合计划恰有一次提交，参与者回显必须与提交体一致。"""

    async def test_the_join_is_one_submission_naming_exactly_the_bound_participants(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert len(body["result"]["resultRows"]) == 2
        submitted = submissions(stack)
        assert len(submitted) == 1  # no per-participant read: the whole plan went out once
        assert submitted[0] is not None and submitted[0]["participants"] == join_participants()
        assert COMPANION_CODE in submitted[0]["statement"] and "S00017H" in submitted[0]["statement"]
        assert submitted[0]["maxRows"] > 0
        assert len(loopback.sql_requests()) == 1
        assert loopback.business_requests() == []  # the model rowset path saw nothing on either side
        loopback.close()

    @pytest.mark.parametrize(
        ("drift",),
        [
            pytest.param("missing", id="missing participant"),
            pytest.param("extra", id="extra participant"),
            pytest.param("foreign", id="foreign participant"),
        ],
    )
    async def test_a_participant_echo_that_differs_from_the_submission_fails_before_delivery(
        self, tmp_path, drift: str
    ) -> None:
        """回显与提交体不一致（缺一方、多一方或换成其他模型）整单失败，零交付。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        echo = join_participants()
        if drift == "missing":
            echo = echo[:1]
        elif drift == "extra":
            echo = [*echo, {"code": FOREIGN_CODE, "publishedVersion": "v9", "snapshot": SNAPSHOT_BASIS}]
        else:
            echo[1]["code"] = FOREIGN_CODE
        stack.service.respond_default(
            200,
            sql_envelope(
                ("id", "materials_id", "materials_name"),
                [{"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}],
                participants=echo,
            ),
        )
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body  # zero delivery
        # a failing plan is retried once; what must hold is that every submission
        # named the approved pair and nothing was read from the model rowset path
        assert submissions(stack) and all(
            request and request["participants"] == join_participants() for request in submissions(stack)
        )
        assert loopback.business_requests() == []
        assert stage_outcomes(stack) == [("error", "dispatch")]
        loopback.close()


class TestPlanParticipantResolution:
    """任务 1.1–1.2：引用 B 的计划在两侧业务读取前拒绝，不退化成只执行 A。"""

    async def test_a_join_naming_an_unready_companion_refuses_before_submission(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, companion=False)
        codes = verified_codes(stack.trust)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert no_submissions(stack)  # neither A nor B was submitted
        assert loopback.business_requests() == []
        assert COMPANION_CODE in codes  # the plan resolved B on demand and caught its state
        loopback.close()

    async def test_an_alias_resolved_join_is_refused_the_same_way(self, tmp_path) -> None:
        """别名连接：解析后的参与集合仍包含 B，B 未就绪时整体拒绝。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL.replace("JOIN", "INNER JOIN"), companion=False)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert no_submissions(stack)
        assert loopback.business_requests() == []
        loopback.close()

    @pytest.mark.parametrize(
        ("sql", "reason"),
        [
            pytest.param(JOIN_CROSS_DB_SQL, 403, id="cross-database relation"),
            pytest.param(JOIN_UNKNOWN_SQL, 403, id="unknown relation"),
            pytest.param(JOIN_NO_FK_SQL, 403, id="relation without approved evidence"),
            pytest.param(JOIN_UNQUALIFIED_ON_SQL, 403, id="unqualified join columns"),
        ],
    )
    async def test_the_admission_matrix_refuses_before_submission(self, tmp_path, sql: str, reason: int) -> None:
        """计划准入矩阵：跨库、未知关系、无批准关系与未限定连接列均零提交拒绝。"""
        loopback, stack = federated_stack(tmp_path, sql)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == reason
        assert no_submissions(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_the_same_matrix_refuses_when_the_companion_is_unready(self, tmp_path) -> None:
        """B 未就绪时，矩阵中引用 B 的计划仍整体拒绝，且不提交任何一侧。"""
        for sql in (JOIN_INNER_SQL, JOIN_CROSS_DB_SQL, JOIN_UNKNOWN_SQL, JOIN_NO_FK_SQL):
            loopback, stack = federated_stack(tmp_path, sql, companion=False)
            body = refusal_body(await post_invoke(stack, sql_payload()))
            assert body["statusCode"] in (403, 502), sql
            assert no_submissions(stack), sql
            assert loopback.business_requests() == [], sql
            loopback.close()

    async def test_a_corrected_plan_introducing_the_companion_is_reverified(self, tmp_path) -> None:
        """纠错引入 B 的新计划按计划重新核验：首计划只读 A，纠错计划引用失效的 B 时整体拒绝。"""
        loopback, stack = federated_stack(tmp_path, UNAUTHORIZED_SQL)  # the first shot is refused (no reads)
        stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        async def correct(question: str, ddl_context: str = "", **kwargs: Any) -> tuple[str, float]:
            return JOIN_INNER_SQL, 0.9

        stack.writer.correct = correct  # type: ignore[method-assign]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] in (403, 502)
        assert no_submissions(stack)  # the corrected plan never reached the SQL service
        assert loopback.business_requests() == []
        loopback.close()

    async def test_an_unapproved_model_code_never_rides_the_submission(self, tmp_path) -> None:
        """计划只能命名已批准的参与模型：提交体永远不含未配置的模型编码。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        serve_body(await post_invoke(stack, sql_payload()))
        submitted = submissions(stack)
        assert len(submitted) == 1 and submitted[0] is not None
        assert [binding["code"] for binding in submitted[0]["participants"]] == ["S00017H", COMPANION_CODE]
        assert FOREIGN_CODE not in submitted[0]["statement"]
        loopback.close()


class TestStartupConfiguration:
    """任务 1.1：静态配置错误仍在启动时拒绝。"""

    def test_a_companion_without_a_discovered_contract_refuses_at_startup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime

        prepare_replay_env(monkeypatch)
        server = QueryFixtureServer()
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(
                tmp_path, server.endpoint, entry, approved=DETAIL_GRANT, companion_entry=build_companion_entry()
            )
            config_path = write_named_serve_config(
                tmp_path,
                paths,
                federation_models=(FOREIGN_CODE,),
                scope_columns={NAMED_CODE: DETAIL_GRANT},
            )
            args = build_parser().parse_args(["--config", str(config_path)])
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                with pytest.raises(SqlServeConfigError, match=FOREIGN_CODE):
                    build_sql_serve_runtime(args)
        finally:
            server.close()


class TestRealFactoryReplay:
    """任务 1.1：经真实启动工厂装配的服务在 B 未就绪时仍交付 A，联合计划整体拒绝。"""

    async def test_the_factory_serves_the_primary_and_refuses_the_join(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
        from vs_sdm_05_harness import DETAIL_SQL as FACTORY_DETAIL_SQL

        server = ContractRecordingServer(
            row_count=2,
            route_console_for={NAMED_VIEW_ID: named_protocol_doc(), COMPANION_CODE: companion_protocol()},
        )
        service = SqlFixtureService()
        service.respond_default(
            200, sql_envelope(DETAIL_COLUMNS, canned_detail(2), types=DETAIL_TYPES, participants=NAMED_PARTICIPANTS)
        )
        # the recording server registers a request handler, not the service object
        server.attach_sql_service(service.handle)
        try:
            config_path, paths = write_federated_files(server, tmp_path)
            args = build_parser().parse_args(["--config", str(config_path), "--port", "8903"])
            prepare_replay_env(monkeypatch)
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                # Only the primary is activated: the companion's readiness record never exists.
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
                assert [model.code for model in strategy._federation.companions] == [COMPANION_CODE]
                strategy._sql_generator = StubSqlWriter(FACTORY_DETAIL_SQL)
                body = serve_body(await invoke(app, sql_payload()))
                assert body["result"]["resultRows"]
                submitted = server.sql_requests()
                assert len(submitted) == 1  # one SQL submission carried the detail
                assert submitted[0]["body"]["participants"] == NAMED_PARTICIPANTS
                assert server.business_requests() == []  # the model rowset path saw nothing
                assert server.business_requests(NAMED_QUERY_PATH) == []
                strategy._sql_generator = StubSqlWriter(JOIN_INNER_SQL)
                refused = await invoke(app, sql_payload())
                assert "result" not in refused.json()
                assert len(server.sql_requests()) == 1  # the join submitted nothing further
                assert server.business_requests() == []
        finally:
            server.close()
