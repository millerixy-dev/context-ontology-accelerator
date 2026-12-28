# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-08 任务 3.1–3.2 — 每次执行的逐模型资格证明（EP8.4）。

VS-SDM-014 之后执行只有一条路径：每个获准计划整体提交一次到 SDM 正式 SQL
服务，零模型明细分页、零自托管会话。记录型 SQL 服务验证同一身份能否分别提交
聚合与明细：两者都是 SDM 侧的 SQL 计算，COA 不再取行，因此取行授权
（detailRead）不再是 SQL 执行前提（014 设计：单独辨认仅用于分页的排序键、
页长、终页和取行授权，不作为 SQL 执行前提），也不改变提交体。隐藏分组键、
JOIN 单侧越权与仅控制台身份都在业务读取前拒绝，越权零提交。逐模型资格矩阵
（移交 SDM-12）：

| 模型 | detailRead | 语句 | 结果 |
| --- | --- | --- | --- |
| 主模型 | 缺省（true） | 明细 | 交付，一笔 SQL |
| 主模型 | 缺省（true） | 聚合 | 交付，一笔 SQL |
| 主模型 | false | 明细 | 交付，同一笔 SQL |
| 主模型 | false | 聚合 | 交付，一笔 SQL |
| 伴生模型 | 缺省（true） | JOIN 明细 | 交付，一笔 SQL，两个参与者 |
| 伴生模型 | false | JOIN 明细 | 交付，同一笔 SQL |
| 伴生模型 | false | JOIN 聚合 | 交付，一笔 SQL |

任务 3.2 模拟服务端执行期间撤权和策略漂移：取行资格或伴生模型行策略在 SQL
提交期间被撤回时，请求钉住的范围证据与重读结果不再一致，交付前探针拒绝，
已到达的结果在交付前丢弃；纠错重发在同一个钉住范围内再次被拒，不再追加
提交，线上与审计无范围细节。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import AGGREGATE_SQL, DETAIL_SQL, NS, sql_envelope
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
    JOIN_COUNT_SQL,
    JOIN_INNER_SQL,
    JOIN_UNAUTHORIZED_SQL,
    FederationServeStack,
    federation_stack,
    respond_join_count,
    respond_join_inner,
)

pytestmark = pytest.mark.unit

CONSOLE_ONLY = "user-console-only"
WITHOUT_GROUP_COLUMN = ("id", "materials_id", "materials_name", "copy_cnt", "material_necessity")
AGGREGATE_QUESTION = "按材料类型统计物料数量"
AGGREGATE_COLUMNS = ("materials_type", "material_count")
AGGREGATE_TYPES = {"materials_type": "Utf8", "material_count": "Int64"}
AGGREGATE_ROWS = [{"materials_type": "A", "material_count": 500}, {"materials_type": "B", "material_count": 1}]
AGGREGATE_ANSWER = sql_envelope(AGGREGATE_COLUMNS, AGGREGATE_ROWS, types=AGGREGATE_TYPES)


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


def answer_aggregate(stack_or_server: Any) -> None:
    """Canned SDM-computed aggregate answer for any statement carrying COUNT(*).

    After 014 the approved statement reaches the service rendered in the
    pushdown dialect (the model code as relation), so suites match on the
    aggregate expression rather than the Trino text the writer emits.
    """
    if isinstance(stack_or_server, FederationServeStack):
        stack_or_server.service.respond_matching("COUNT(*)", AGGREGATE_ANSWER)
    else:
        stack_or_server.sql_service.respond_matching("COUNT(*)", AGGREGATE_ANSWER)


# 逐模型资格矩阵：(范围, 主模型 detailRead, 伴生模型 detailRead, 语句, 提交体携带的参与者)
# VS-SDM-014：取行授权不再是 SQL 执行前提，每个格子都是同一笔整体提交。
MATRIX = (
    ("primary", None, None, DETAIL_SQL, (CODE,)),
    ("primary", None, None, AGGREGATE_SQL, (CODE,)),
    ("primary", False, None, DETAIL_SQL, (CODE,)),
    ("primary", False, None, AGGREGATE_SQL, (CODE,)),
    ("federation", None, None, JOIN_INNER_SQL, (CODE, COMPANION_CODE)),
    ("federation", None, False, JOIN_INNER_SQL, (CODE, COMPANION_CODE)),
    ("federation", None, False, JOIN_COUNT_SQL, (CODE, COMPANION_CODE)),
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
    primary cell builds the single-model one. The canned SQL answer matches
    the cell's statement. Returns (fixture server, stack).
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
        if sql == JOIN_INNER_SQL:
            respond_join_inner(stack.service)
        else:
            respond_join_count(stack.service)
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
    if sql == AGGREGATE_SQL:
        answer_aggregate(server)
    return server, stack


def business_reads(server: Any) -> int:
    """Every business request the recording endpoint saw: SQL submissions plus rowset reads.

    After 014 the only business read is one POST to the formal SQL path; the
    rowset GET path is recorded so a zero-read assertion covers both.
    """
    return len(server.sql_requests()) + len(server.business_requests())


class TestSameIdentityPathQualification:
    """同一身份分别提交聚合与取行：记录型 SQL 服务核验每条计划的资格。"""

    async def test_the_same_identity_submits_aggregation_then_detail_rows(self, tmp_path) -> None:
        """缺省授权（未记录 detailRead）下聚合与取行都交付，各自一笔 SQL，零分页读取。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=QuestionSqlWriter({AGGREGATE_QUESTION: AGGREGATE_SQL}))
        answer_aggregate(server)
        aggregate = serve_body(await post_invoke(stack, sql_payload(AGGREGATE_QUESTION)))
        assert aggregate["result"]["resultRows"] == AGGREGATE_ROWS
        assert len(server.sql_requests()) == 1  # the aggregate plan went once to the approved service
        detail = serve_body(await post_invoke(stack, sql_payload(DETAIL_SQL)))
        assert len(detail["result"]["resultRows"]) == 2
        assert len(server.sql_requests()) == 2  # one submission per approved plan
        assert server.business_requests() == []  # no model rowset page on either path
        assert [probe.calls for probe in stack.probes] == [2, 2]  # before-first-read and before-delivery each
        server.close()

    async def test_a_detail_read_false_grant_changes_neither_sql_path(self, tmp_path) -> None:
        """detailRead: false 不再区分取行与计算：明细与聚合都交付，提交体与缺省授权一致。"""
        server = fixture_server(rows=2)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=QuestionSqlWriter({AGGREGATE_QUESTION: AGGREGATE_SQL}))
        stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, detailRead=False)
        answer_aggregate(server)
        detail = serve_body(await post_invoke(stack, sql_payload(DETAIL_SQL)))
        assert len(detail["result"]["resultRows"]) == 2
        aggregate = serve_body(await post_invoke(stack, sql_payload(AGGREGATE_QUESTION)))
        assert aggregate["result"]["resultRows"] == AGGREGATE_ROWS
        assert len(server.sql_requests()) == 2  # one submission per approved plan, neither path refused
        assert [request["body"]["participants"] for request in server.sql_requests()] == [
            [{"code": CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}]
        ] * 2
        assert server.business_requests() == []  # detailRead never opens the rowset path either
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
        assert business_reads(server) == 0
        server.close()

    async def test_a_console_only_identity_refuses_before_any_read(self, tmp_path) -> None:
        """仅控制台身份：准入放行但无任何模型范围证据，明细与聚合计数都零请求。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_INNER_SQL))
        respond_join_inner(stack.service)
        original_resolve = stack.provider.resolve

        def resolve_as_console_only(token: Any) -> Any:
            identity = original_resolve(token)
            identity.principal.user_id = CONSOLE_ONLY
            return identity

        stack.provider.resolve = resolve_as_console_only  # type: ignore[method-assign]
        detail = refusal_body(await post_invoke(stack, sql_payload(JOIN_INNER_SQL)))
        assert detail["statusCode"] == 403
        assert "result" not in detail
        computation = refusal_body(await post_invoke(stack, sql_payload(JOIN_COUNT_SQL)))
        assert computation["statusCode"] == 403
        assert "result" not in computation
        assert stack.service.requests == [] and loopback.business_requests() == []
        assert stack.probes == []  # no executor was ever built for an unproven identity
        loopback.close()

    async def test_a_join_over_reaching_one_side_refuses_before_any_read(self, tmp_path) -> None:
        """JOIN 单侧越权：伴生模型 warehouse_code 越出其授权，零读取。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_UNAUTHORIZED_SQL))
        refused = refusal_body(await post_invoke(stack, sql_payload(JOIN_UNAUTHORIZED_SQL)))
        assert refused["statusCode"] == 403
        assert "result" not in refused
        assert stack.service.requests == [] and loopback.business_requests() == []
        loopback.close()


class TestPerModelPathMatrix:
    """逐模型资格矩阵：每个格子的行为都在本机装配上实测（移交 SDM-12）。"""

    @pytest.mark.parametrize(("scope", "primary_detail", "companion_detail", "sql", "participants"), MATRIX)
    async def test_the_matrix_cell_holds_on_the_assembled_serve(
        self,
        tmp_path,
        scope: str,
        primary_detail: bool | None,
        companion_detail: bool | None,
        sql: str,
        participants: tuple[str, ...],
    ) -> None:
        server, stack = make_stack(
            tmp_path, None, sql, scope=scope, primary_detail=primary_detail, companion_detail=companion_detail
        )
        body = serve_body(await post_invoke(stack, sql_payload(sql)))
        assert body["result"]["resultRows"]
        assert len(server.sql_requests()) == 1  # one whole-plan submission, whatever detailRead records
        assert [item["code"] for item in server.sql_requests()[0]["body"]["participants"]] == list(participants)
        assert [probe.calls for probe in stack.probes] == [2]  # before-first-read and before-delivery
        assert server.business_requests() == []  # no model rowset page on any cell
        server.close()


class TestMidFlightPolicyDrift:
    """服务端执行期间的撤权与策略漂移：交付前丢弃，无改走分页，无泄密。"""

    async def test_a_detail_read_revoked_during_submission_stops_the_delivery(self, tmp_path) -> None:
        """提交期间撤回取行资格：结果已到达，交付探针在响应前丢弃，纠错重发零新增提交。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def revoke_on_submission() -> None:
            stack.subject_grants[(TEST_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, detailRead=False)

        server.sql_service.on_submit = revoke_on_submission
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert len(server.sql_requests()) == 1  # the whole plan went once; the result arrived, never delivered
        assert server.business_requests() == []
        assert len(stack.writer.correct_calls) == 1  # the refused delivery triggered exactly one correction
        assert len(stack.probes) == 1 and stack.probes[0].calls == 3
        # before-first-read passed, before-delivery refused, the corrected shot's first probe refused again
        assert "detailRead" not in str(body) and "scope-evidence" not in str(body)
        assert "detailRead" not in str(stack.audit)
        server.close()

    async def test_a_companion_row_policy_drifting_mid_submission_stops_the_federation(self, tmp_path) -> None:
        """伴生模型行策略漂移：整条联邦请求终止，交付前丢弃，之后零新提交，线上无策略名。"""
        loopback, stack = federation_stack(tmp_path, writer=StubSqlWriter(JOIN_INNER_SQL))
        respond_join_inner(stack.service)
        submissions_at_drift: list[int] = []

        def drift_on_submission() -> None:
            if not submissions_at_drift:
                submissions_at_drift.append(len(stack.service.requests))
                stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)] = fixture_grant(
                    COMPANION_APPROVED, policy="policy-switched-mid-request"
                )

        stack.service.on_submit = drift_on_submission
        body = refusal_body(await post_invoke(stack, sql_payload(JOIN_INNER_SQL)))
        assert body["statusCode"] == 403
        assert "result" not in body  # rows computed over both models, never delivered
        assert len(stack.service.requests) == submissions_at_drift[0] == 1  # no submission after the drift
        assert loopback.business_requests() == []
        assert len(stack.probes) == 1 and stack.probes[0].calls == 2  # before-delivery caught the drift
        assert "policy-switched-mid-request" not in str(body)
        assert "policy-switched-mid-request" not in str(stack.audit)
        loopback.close()
