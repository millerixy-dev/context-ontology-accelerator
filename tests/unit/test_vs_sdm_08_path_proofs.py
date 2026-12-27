# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-08 任务 3.1–3.2 — 两条执行路径的逐模型资格证明（EP8.4）。

记录型端点验证同一身份能否分别提交聚合与取行：只读聚合始终可用，取行需要
主体授权记录放行 detailRead（缺省字段按既有部署继续放行，false 则仅计算）。
隐藏分组键、JOIN 单侧越权与仅控制台身份都在业务读取前拒绝，越权零请求。

任务 3.2 模拟服务端执行期间撤权和策略漂移：detailRead 在页间撤回时请求立即
终止，不再翻页；最后一页后撤回时已读页在交付前丢弃。逐模型逐路径资格矩阵
（移交 SDM-12）：

| 模型 | detailRead | 路径 | 结果 |
| --- | --- | --- | --- |
| 主模型 | 缺省（true） | sql-computation | 交付 |
| 主模型 | 缺省（true） | detail-fetch | 交付 |
| 主模型 | false | sql-computation | 交付 |
| 主模型 | false | detail-fetch | detail-fetch-unproven |
| 伴生模型 | 缺省（true） | detail-fetch | 交付 |
| 伴生模型 | false | sql-computation | 交付 |
| 伴生模型 | false | detail-fetch | detail-fetch-unproven |
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import AGGREGATE_SQL, DETAIL_SQL, NS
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
)
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CODE,
    COMPANION_QUERY_PATH,
    JOIN_COUNT_SQL,
    JOIN_INNER_SQL,
    JOIN_UNAUTHORIZED_SQL,
    FederationServeStack,
    federation_stack,
)

pytestmark = pytest.mark.unit

CONSOLE_ONLY = "user-console-only"
WITHOUT_GROUP_COLUMN = ("id", "materials_id", "materials_name", "copy_cnt", "material_necessity")
AGGREGATE_QUESTION = "按材料类型统计物料数量"


class QuestionSqlWriter(StubSqlWriter):
    """A writer returning one canned statement per question."""

    def __init__(self, by_question: dict[str, str]) -> None:
        self._by_question = by_question
        self.sql = DETAIL_SQL
        self.error = None
        self.generate_calls: list[dict[str, Any]] = []
        self.correct_calls: list[Any] = []

    async def generate(self, question: str, **kwargs: Any) -> Any:
        self.generate_calls.append({"question": question})
        self.sql = self._by_question.get(question, DETAIL_SQL)
        return self._result()


# 逐模型逐路径资格矩阵：(范围, 主模型 detailRead, 伴生模型 detailRead, 语句, 是否交付)
MATRIX = (
    ("primary", None, None, DETAIL_SQL, True),
    ("primary", None, None, AGGREGATE_SQL, True),
    ("primary", False, None, DETAIL_SQL, False),
    ("primary", False, None, AGGREGATE_SQL, True),
    ("federation", None, None, JOIN_INNER_SQL, True),
    ("federation", None, False, JOIN_INNER_SQL, False),
    ("federation", None, False, JOIN_COUNT_SQL, True),
)


def make_stack(
    tmp_path: Any,
    server: Any,
    sql: str,
    *,
    scope: str,
    primary_detail: bool | None,
    companion_detail: bool | None,
) -> tuple[Any, Any]:
    """One activated serve whose grants carry the matrix cell's detailRead flags.

    ``None`` keeps the record without the field — the existing-deployment
    back-compat reading. A federation cell builds the two-model stack; a
    primary cell builds the single-model one. Returns (fixture server, stack).
    """
    if scope == "federation":
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(sql))
        primary_record: dict[str, Any] = fixture_grant(APPROVED_COLUMNS)
        if primary_detail is not None:
            primary_record["detailRead"] = primary_detail
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = primary_record
        companion_record: dict[str, Any] = fixture_grant(COMPANION_APPROVED)
        if companion_detail is not None:
            companion_record["detailRead"] = companion_detail
        stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)] = companion_record
        return loopback, stack
    if server is None:
        server = fixture_server(rows=2)
    trust = TrustState(tmp_path, server.endpoint)
    activated(trust)
    stack = ServeStack(trust, server, writer=StubSqlWriter(sql))
    primary_record = fixture_grant(APPROVED_COLUMNS)
    if primary_detail is not None:
        primary_record["detailRead"] = primary_detail
    stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = primary_record
    return server, stack


def reads(stack: Any, server: Any) -> int:
    """How many business requests the recording endpoint saw, whatever the stack shape."""
    if isinstance(stack, FederationServeStack):
        return len(stack.reader.requests)
    return len(server.business_requests())


class TestSameIdentityPathQualification:
    """同一身份分别提交聚合与取行：记录型端点核验每条路径的资格。"""

    async def test_the_same_identity_submits_aggregation_then_detail_rows(self, tmp_path) -> None:
        """缺省授权（未记录 detailRead）下聚合与取行都交付，两条路径互相独立。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=QuestionSqlWriter({AGGREGATE_QUESTION: AGGREGATE_SQL}))
        aggregate = serve_body(await post_invoke(stack, sql_payload(AGGREGATE_QUESTION)))
        assert aggregate["result"]["resultRows"]
        detail = serve_body(await post_invoke(stack, sql_payload(DETAIL_SQL)))
        assert len(detail["result"]["resultRows"]) == 2
        server.close()

    async def test_a_detail_read_false_grant_keeps_aggregation_and_refuses_detail_rows(self, tmp_path) -> None:
        """detailRead: false 后同一身份仍可提交聚合，取行在业务读取前拒绝。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=QuestionSqlWriter({AGGREGATE_QUESTION: AGGREGATE_SQL}))
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, detailRead=False)
        refused = refusal_body(await post_invoke(stack, sql_payload(DETAIL_SQL)))
        assert refused["statusCode"] == 403
        assert refused["error"] == "AccessDeniedError"
        assert "result" not in refused
        assert server.business_requests() == []
        aggregate = serve_body(await post_invoke(stack, sql_payload(AGGREGATE_QUESTION)))
        assert aggregate["result"]["resultRows"]
        server.close()

    async def test_a_grant_without_the_group_column_refuses_before_any_read(self, tmp_path) -> None:
        """隐藏分组键：聚合列越出主体授权，记录型端点零业务请求。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(AGGREGATE_SQL))
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(WITHOUT_GROUP_COLUMN)
        stack.credential_scopes[(NS, CODE)] = fixture_credential(WITHOUT_GROUP_COLUMN)
        refused = refusal_body(await post_invoke(stack, sql_payload(AGGREGATE_SQL)))
        assert refused["statusCode"] == 403
        assert server.business_requests() == []
        server.close()

    async def test_a_console_only_identity_refuses_before_any_read(self, tmp_path) -> None:
        """仅控制台身份：准入放行但无任何模型范围证据，聚合与取行都零请求。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_INNER_SQL))
        original_resolve = stack.provider.resolve

        def resolve_as_console_only(token: Any) -> Any:
            identity = original_resolve(token)
            identity.principal.user_id = CONSOLE_ONLY
            return identity

        stack.provider.resolve = resolve_as_console_only  # type: ignore[method-assign]
        detail = refusal_body(await post_invoke(stack, sql_payload(JOIN_INNER_SQL)))
        assert detail["statusCode"] == 403
        computation = refusal_body(await post_invoke(stack, sql_payload(JOIN_COUNT_SQL)))
        assert computation["statusCode"] == 403
        assert stack.reader.requests == []
        loopback.close()

    async def test_a_join_over_reaching_one_side_refuses_before_any_read(self, tmp_path) -> None:
        """JOIN 单侧越权：伴生模型 warehouse_code 越出其授权，零读取。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_UNAUTHORIZED_SQL))
        refused = refusal_body(await post_invoke(stack, sql_payload(JOIN_UNAUTHORIZED_SQL)))
        assert refused["statusCode"] == 403
        assert stack.reader.requests == []
        loopback.close()


class TestPerModelPathMatrix:
    """逐模型逐路径资格矩阵：每个格子的行为都在本机装配上实测（移交 SDM-12）。"""

    @pytest.mark.parametrize(("scope", "primary_detail", "companion_detail", "sql", "delivered"), MATRIX)
    async def test_the_matrix_cell_holds_on_the_assembled_serve(
        self,
        tmp_path,
        scope: str,
        primary_detail: bool | None,
        companion_detail: bool | None,
        sql: str,
        delivered: bool,
    ) -> None:
        server, stack = make_stack(
            tmp_path, None, sql, scope=scope, primary_detail=primary_detail, companion_detail=companion_detail
        )
        response = await post_invoke(stack, sql_payload(sql))
        if delivered:
            body = serve_body(response)
            assert body["result"]["resultRows"]
        else:
            refused = refusal_body(response)
            assert refused["statusCode"] == 403
            assert "result" not in refused
            assert reads(stack, server) == 0  # an unproven path never reaches the source
        server.close()


class TestMidFlightPolicyDrift:
    """服务端执行期间的撤权与策略漂移：交付前丢弃，无改走分页，无泄密。"""

    async def test_a_detail_read_revoked_between_pages_stops_the_read(self, tmp_path) -> None:
        """页间撤回取行资格：下一页不再请求，交付前丢弃，线上与审计无范围细节。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def revoke_after_first_page(page: int) -> None:
            stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, detailRead=False)

        server.httpd.on_page_served = revoke_after_first_page
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert "result" not in body
        assert len(server.business_requests()) == 1  # page 1 read, the pager never advanced
        assert "detailRead" not in str(body) and "scope-evidence" not in str(body)
        assert "detailRead" not in str(stack.audit)
        server.close()

    async def test_a_detail_read_revoked_after_the_last_page_stops_the_delivery(self, tmp_path) -> None:
        """最后一页后撤回：两页都已读取，交付探针在响应前丢弃全部行。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def revoke_after_last_page(page: int) -> None:
            if page >= 2:  # pages are 1-based; the 501-row snapshot spans pages 1 and 2
                stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, detailRead=False)

        server.httpd.on_page_served = revoke_after_last_page
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert "result" not in body
        assert len(server.business_requests()) == 2  # both pages read, delivery refused
        server.close()

    async def test_a_companion_row_policy_drifting_mid_request_stops_the_federation(self, tmp_path) -> None:
        """伴生模型行策略漂移：整条联邦请求终止，之后零新请求，线上无策略名。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_INNER_SQL))
        reads_at_drift: list[int] = []

        def drift_when_the_companion_page_serves(query_path: str, page: int) -> None:
            if query_path == COMPANION_QUERY_PATH and not reads_at_drift:
                reads_at_drift.append(len(stack.reader.requests))
                stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)] = fixture_grant(
                    COMPANION_APPROVED, policy="policy-switched-mid-request"
                )

        stack.reader.on_page_served = drift_when_the_companion_page_serves
        body = refusal_body(await post_invoke(stack, sql_payload(JOIN_INNER_SQL)))
        assert body["statusCode"] == 403
        assert "result" not in body  # rows computed over both models, never delivered
        assert len(stack.reader.requests) == reads_at_drift[0]  # no read after the drift
        assert "policy-switched-mid-request" not in str(body)
        loopback.close()
