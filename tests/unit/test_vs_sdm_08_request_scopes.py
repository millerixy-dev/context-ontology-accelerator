# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-08 任务 1.2 — 审批投影与两方范围分别注入请求。

请求范围不再复用审批集合自证：主体授权与凭据范围由 ScopeResolver 按请求解析。
隐藏排序键、隐藏过滤列、隐藏分组列的越权计划在业务读取前拒绝；收窄但一致的
主体-凭据对正常交付；证据按请求重读，收窄后下一请求立即生效。范围比较规则
（见 scope_resolution 模块文档）在策略层钉住两个边界的不同拒绝原因；联邦路径
按模型解析证据，同名列不跨模型授权。

VS-SDM-014 之后每次执行是一笔整体 SQL 提交：零业务读取即零 SQL 提交且零模型
行集读取；联邦交付是一笔携带全部参与者绑定的提交，不存在按模型分别取行。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harnesses put deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    DATABASE,
    DETAIL_SQL,
    NS,
    SRC,
    TABLE,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
    sql_envelope,
)
from vs_sdm_05_harness import (
    APPROVED_COLUMNS,
    CODE,
    TEST_SUBJECT,
    ServeStack,
    StubSqlWriter,
    TrustState,
    activated,
    fixture_credential,
    fixture_grant,
    fixture_server,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
    stage_outcomes,
)
from vs_sdm_06_harness import (
    COMPANION_CODE,
    JOIN_INNER_SQL,
    BackendTracker,
    FederationServeStack,
    FederationTrust,
    federation_stack,
    respond_join_inner,
)

from sdm_connector.query_executor import SdmExecutionRefused

pytestmark = pytest.mark.unit

# The subject grant keeps every column but one; the credential pair travels with it.
WITHOUT_SORT_KEY = ("id", "materials_name", "copy_cnt", "material_necessity", "materials_type")
WITHOUT_FILTER_COLUMN = ("id", "materials_id", "materials_name", "material_necessity", "materials_type")
WITHOUT_GROUP_COLUMN = ("id", "materials_id", "materials_name", "copy_cnt", "material_necessity")
# A deliverable narrow pair must still cover the approved order key (id).
MINIMAL_PAIR = ("id", "materials_id", "materials_name")

SORT_KEY_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} ORDER BY materials_id"
FILTER_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} WHERE copy_cnt > 0 ORDER BY id"
MINIMAL_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} ORDER BY id"
# The SDM-computed answer to the minimal projection — the shape the narrow plan
# asks the service for (the service answers the approved statement, nothing wider).
MINIMAL_ANSWER = sql_envelope(
    ("materials_name",),
    [{"materials_name": "材料-0001"}, {"materials_name": "材料-0002"}],
)


def narrow(
    stack: ServeStack,
    *,
    grant: tuple[str, ...] = APPROVED_COLUMNS,
    credential: tuple[str, ...] = APPROVED_COLUMNS,
) -> None:
    """Rewrite the model's evidence records; the stub providers re-read per request."""
    stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(grant)
    stack.credential_scopes[(NS, CODE)] = fixture_credential(credential)


async def refuse(stack: ServeStack, payload: dict) -> dict:
    """One request expected to answer with a controlled error envelope."""
    return refusal_body(await post_invoke(stack, payload))


def zero_business_reads(server: Any) -> bool:
    """Whether the fixture server saw no business request at all.

    After 014 the only business read is one POST to the formal SQL path; the
    legacy rowset GET path is still recorded so a zero-read assertion covers
    both.
    """
    return server.sql_requests() == [] and server.business_requests() == []


class TestServeScopeInjection:
    """审批投影、主体授权与凭据范围分别到达请求，越权计划零业务读取。"""

    async def test_a_hidden_sort_key_refuses_before_reads(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(SORT_KEY_SQL))
        narrow(stack, grant=WITHOUT_SORT_KEY, credential=WITHOUT_SORT_KEY)
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert zero_business_reads(server)
        server.close()

    async def test_a_hidden_filter_column_refuses_before_reads(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(FILTER_SQL))
        narrow(stack, grant=WITHOUT_FILTER_COLUMN, credential=WITHOUT_FILTER_COLUMN)
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert zero_business_reads(server)
        server.close()

    async def test_a_hidden_group_column_refuses_before_reads(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(AGGREGATE_SQL))
        narrow(stack, grant=WITHOUT_GROUP_COLUMN, credential=WITHOUT_GROUP_COLUMN)
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert zero_business_reads(server)
        server.close()

    async def test_a_narrowed_but_consistent_pair_still_delivers(self, tmp_path) -> None:
        """授权与凭据一致收窄到最小可读集时，引用范围内的语句照常交付，且只提交一笔 SQL。"""
        server = fixture_server(rows=2)
        server.sql_service.respond_default(200, MINIMAL_ANSWER)  # SDM answers the minimal projection only
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(MINIMAL_SQL))
        narrow(stack, grant=MINIMAL_PAIR, credential=MINIMAL_PAIR)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 2
        assert set(rows[0]) == {"materials_name"}
        assert len(server.sql_requests()) == 1 and server.business_requests() == []
        server.close()

    async def test_scope_evidence_is_reread_per_request(self, tmp_path) -> None:
        """证据按请求重读：收窄记录后，下一请求立即拒绝且零新增读取。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert len(body["result"]["resultRows"]) == 2
        reads_after_delivery = len(server.business_requests())
        narrow(stack, grant=WITHOUT_FILTER_COLUMN, credential=WITHOUT_FILTER_COLUMN)
        refused = await refuse(stack, sql_payload())
        assert refused["statusCode"] == 403
        assert stage_outcomes(stack) == [("admitted", "dispatch"), ("error", "dispatch")]
        assert len(server.business_requests()) == reads_after_delivery
        server.close()


class TestPolicyScopeReasons:
    """两个范围的边界在策略层各有名字：主体授权与凭据可及分开拒绝。"""

    async def test_a_column_outside_the_grant_names_the_subject_boundary(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(2)
        context = make_context(
            server.endpoint,
            authorized=("id", "materials_id", "materials_name", "material_necessity", "materials_type"),
        )
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == "column-not-authorized"
        assert server.business_requests() == [] and server.sql_requests() == []
        server.close()

    async def test_a_column_outside_the_credential_names_the_source_boundary(self) -> None:
        """授权齐全但凭据不可及时拒绝原因落在凭据边界，且读取前终止。"""
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(2)
        context = make_context(server.endpoint, scope=WITHOUT_FILTER_COLUMN)
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == "column-outside-credential-scope"
        assert server.business_requests() == [] and server.sql_requests() == []
        server.close()

    async def test_an_order_column_outside_the_credential_refuses_before_reads(self) -> None:
        """014 之后排序键不再是分页专属概念：ORDER BY 引用的列越出凭据范围时按列规则拒绝，读取前终止。"""
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(2)
        context = make_context(server.endpoint, scope=WITHOUT_SORT_KEY)
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(SORT_KEY_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == "column-outside-credential-scope"
        assert server.business_requests() == [] and server.sql_requests() == []
        server.close()


class TestFederatedPerModelScopes:
    """联邦路径按模型解析证据：同名列不跨模型授权，收窄互不牵连。"""

    async def test_a_same_name_column_is_not_authorized_by_name_across_models(self, tmp_path) -> None:
        """伴生模型收窄掉 materials_name 后，JOIN 引用它的计划整体拒绝：零提交、零执行后端。"""
        loopback = QueryFixtureServer()
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate()
        tracker = BackendTracker(loopback)
        stack = FederationServeStack(trust, loopback, writer=StubSqlWriter(JOIN_INNER_SQL), backend_factory=tracker)
        respond_join_inner(stack.service)
        stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)] = fixture_grant(("id", "materials_id"))
        stack.credential_scopes[(NS, COMPANION_CODE)] = fixture_credential(("id", "materials_id"))
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert "result" not in body
        assert stack.service.requests == [] and loopback.business_requests() == []
        assert tracker.engines == []  # the plan was refused before any execution backend existed
        loopback.close()

    async def test_narrowing_one_model_does_not_limit_the_other(self, tmp_path) -> None:
        """主模型收窄到连接所需的最小集，伴生模型仍按自己的证据交付 materials_name。"""
        loopback, stack = federation_stack(tmp_path, StubSqlWriter(JOIN_INNER_SQL))
        respond_join_inner(stack.service)
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(("id", "materials_id"))
        stack.credential_scopes[(NS, CODE)] = fixture_credential(("id", "materials_id"))
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 2
        assert set(rows[0]) == {"id", "materials_id", "materials_name"}
        assert len(stack.service.requests) == 1  # one whole-plan submission over both models
        submission = stack.service.requests[0]
        assert submission is not None
        assert set(submission) == {"sql"}  # the real contract carries the statement alone
        assert CODE in submission["sql"] and COMPANION_CODE in submission["sql"]
        assert loopback.business_requests() == []  # neither model's rowset page was read
        loopback.close()
