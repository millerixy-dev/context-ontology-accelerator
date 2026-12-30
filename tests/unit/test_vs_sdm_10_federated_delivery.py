# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-10 — 联合计算、故障与单 SQL 基准对照（任务 2.1–2.2、4.1–4.2）的 serve 级验收。

按需解析的参与集合仍沿用 06/07/08 的逐模型契约与独立授权：INNER 两行、LEFT 三行、
按右键计数 2 和 0；同名列不串权（调用方对 B 的 materials_id 无授权时，A 的同名列
不能替它放行）；共享预算约束两侧合计行集——超出最终上限的行数即截断证据，
不限制聚合输入。

任务 4.1（受控环境）：每条计划仅一次 SQL、零模型分页，INNER、LEFT 与
COUNT(*)/COUNT(右表非空键) 的交付对照逐模型行集在进程内独立计算的基准。

VS-SDM-014 之后整个联合计划是一次整体 SQL 下推，提交体单键 `sql`：不存在页间复核
与会话，冻结的参与集合改为在提交前、执行中及交付前复核：单侧撤权、服务 401/403/502、
超时与读取后撤回 B 的就绪记录都整单取消并零部分交付，错误脱敏；真实契约无参与者
回显，陈旧回显字段不是交付证据。

任务 4.2（受控环境）：未支持函数等远端错误让整条联合 SQL 被服务拒绝——整体终止、
零交付、零逐表取行，每次提交都仍是完整计划的单一 `sql` 体，不拆分、不补算。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

# isort: off

# The harness puts deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import NS, QUERY_BEARER, SRC, sql_envelope
from vs_sdm_05_harness import (
    TEST_SUBJECT,
    StubSqlWriter,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
)
from vs_sdm_06_harness import (
    COMPANION_CODE,
    JOIN_BOTH_COUNTS_SQL,
    JOIN_COUNT_SQL,
    JOIN_INNER_SQL,
    JOIN_LEFT_SQL,
    TABLE,
    build_companion_rowset,
    build_primary_rowset,
    federation_stack,
    respond_join_count,
    respond_join_inner,
    respond_join_left,
)

pytestmark = pytest.mark.unit

# Same-name columns: materials_id is published and approved on both models; the join
# reads it on both sides, so each side needs its own grant.
JOIN_ON_SHARED_NAME_SQL = JOIN_INNER_SQL
JOIN_COLUMNS = ("id", "materials_id", "materials_name")
JOIN_COLUMNS_FOR_COUNTS = ("materials_id", "row_cnt", "matched_cnt")
ONE_MATCHED_ROW = [{"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}]


def computed_left_join(left_rows: list[dict[str, Any]], right_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The per-model baseline: LEFT JOIN semantics computed in process from the rowsets alone."""
    combined: list[dict[str, Any]] = []
    for left in left_rows:
        matches = [right for right in right_rows if right["materials_id"] == left["materials_id"]]
        if not matches:
            combined.append({"id": left["id"], "materials_id": left["materials_id"], "materials_name": None})
        else:
            combined.extend(
                {"id": left["id"], "materials_id": left["materials_id"], "materials_name": right["materials_name"]}
                for right in matches
            )
    return combined


def federated_stack(tmp_path: Any, sql: str, **kwargs: Any) -> tuple[Any, Any]:
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


def submissions(stack: Any) -> list[dict[str, Any] | None]:
    """The SQL service bodies this stack submitted."""
    return list(stack.service.requests)


def all_submissions_name_both_participants(stack: Any) -> bool:
    """Whether every submission carried the whole approved plan in the single sql body."""
    return bool(submissions(stack)) and all(
        request is not None and set(request) == {"sql"} and COMPANION_CODE in request["sql"]
        for request in submissions(stack)
    )


class TestPerModelAuthorization:
    """任务 2.1：逐模型契约与独立授权，同名列不串权，共享预算。"""

    @pytest.mark.parametrize(
        ("sql", "respond", "expected"),
        [
            pytest.param(JOIN_INNER_SQL, respond_join_inner, "two rows, multiplicity kept", id="inner"),
            pytest.param(
                JOIN_LEFT_SQL, respond_join_left, "three rows, the unmatched one null on the companion side", id="left"
            ),
            pytest.param(JOIN_COUNT_SQL, respond_join_count, {"M-0001": 2, "M-0002": 0}, id="count"),
        ],
    )
    async def test_the_synthetic_relation_replays_inner_left_and_counts(self, tmp_path, sql, respond, expected) -> None:
        loopback, stack = federated_stack(tmp_path, sql)
        respond(stack.service)
        rows = serve_body(await post_invoke(stack, sql_payload()))["result"]["resultRows"]
        if sql == JOIN_LEFT_SQL:
            assert len(rows) == 3
            assert rows[2] == {"id": 2, "materials_id": "M-0002", "materials_name": None}
        elif sql == JOIN_COUNT_SQL:
            assert {row["materials_id"]: row["material_cnt"] for row in rows} == expected
        else:
            assert rows == ONE_MATCHED_ROW * 2
        submitted = submissions(stack)
        assert len(submitted) == 1  # the whole plan went to the approved service once
        assert submitted[0] is not None and set(submitted[0]) == {"sql"}
        assert COMPANION_CODE in submitted[0]["sql"]
        assert loopback.business_requests() == []  # no model rowset page was read on either side
        loopback.close()

    async def test_a_same_name_column_needs_its_own_grant_on_each_side(self, tmp_path) -> None:
        """同名列不串权：调用方对 B 的 materials_id 无授权，A 的同名授权不能替 B 放行连接列。"""
        loopback, stack = federated_stack(tmp_path, JOIN_ON_SHARED_NAME_SQL)
        stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]["readableColumns"] = ["id", "materials_name"]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert stack.service.requests == []  # refused before the single submission
        assert loopback.business_requests() == []
        loopback.close()

    async def test_the_companion_column_needs_the_companion_credential_scope(self, tmp_path) -> None:
        """B 的列只看 B 的凭据范围：收窄 B 的凭据范围后，A 的凭据范围不能替 B 返回 materials_name。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.credential_scopes[(NS, COMPANION_CODE)]["reachableColumns"] = ["id", "materials_id"]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403  # materials_name is outside B's credential scope
        assert stack.service.requests == []
        assert loopback.business_requests() == []
        loopback.close()

    async def test_the_shared_budget_bounds_the_delivered_rows(self, tmp_path) -> None:
        """共享预算：两侧合计结果超出最终上限即截断，不限制聚合输入；提交仍单键。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        three_rows = ONE_MATCHED_ROW * 3
        stack.service.respond_default(200, sql_envelope(JOIN_COLUMNS, three_rows))
        body = serve_body(await post_invoke(stack, sql_payload(options={"maxResults": 2})))
        submitted = submissions(stack)
        assert len(submitted) == 1 and submitted[0] is not None and set(submitted[0]) == {"sql"}
        assert len(body["result"]["resultRows"]) == 2  # the 3rd row is positive evidence of more
        assert loopback.business_requests() == []
        loopback.close()


class TestSingleSqlBaseline:
    """任务 4.1（受控环境）：每条计划仅一次 SQL、零模型分页，交付与逐模型行集独立基准相符。"""

    async def test_the_inner_delivery_matches_the_per_model_baseline(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        baseline = computed_left_join(build_primary_rowset(), build_companion_rowset())
        expected_inner = [row for row in baseline if row["materials_name"] is not None]
        respond_join_inner(stack.service)
        rows = serve_body(await post_invoke(stack, sql_payload()))["result"]["resultRows"]
        assert rows == expected_inner
        assert len(submissions(stack)) == 1 and all_submissions_name_both_participants(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_the_left_delivery_matches_the_per_model_baseline(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_LEFT_SQL)
        baseline = computed_left_join(build_primary_rowset(), build_companion_rowset())
        respond_join_left(stack.service)
        rows = serve_body(await post_invoke(stack, sql_payload()))["result"]["resultRows"]
        assert rows == baseline  # the unmatched matter keeps its row with a null companion side
        assert len(submissions(stack)) == 1 and all_submissions_name_both_participants(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_both_counts_match_the_per_model_baseline(self, tmp_path) -> None:
        """COUNT(*) 记未匹配行而 COUNT(右表非空键) 不记：M-0002 为 row_cnt=1、matched_cnt=0。"""
        loopback, stack = federated_stack(tmp_path, JOIN_BOTH_COUNTS_SQL)
        baseline = computed_left_join(build_primary_rowset(), build_companion_rowset())
        expected: dict[str, dict[str, int]] = {}
        for row in baseline:
            bucket = expected.setdefault(row["materials_id"], {"row_cnt": 0, "matched_cnt": 0})
            bucket["row_cnt"] += 1
            if row["materials_name"] is not None:
                bucket["matched_cnt"] += 1
        stack.service.respond_default(
            200,
            sql_envelope(
                JOIN_COLUMNS_FOR_COUNTS,
                [
                    {"materials_id": key, "row_cnt": counts["row_cnt"], "matched_cnt": counts["matched_cnt"]}
                    for key, counts in sorted(expected.items())
                ],
            ),
        )
        rows = serve_body(await post_invoke(stack, sql_payload()))["result"]["resultRows"]
        delivered = {
            row["materials_id"]: {"row_cnt": row["row_cnt"], "matched_cnt": row["matched_cnt"]} for row in rows
        }
        assert delivered == expected
        assert expected["M-0002"] == {"row_cnt": 1, "matched_cnt": 0}  # the two aggregates diverge on the null side
        assert len(submissions(stack)) == 1 and all_submissions_name_both_participants(stack)
        assert loopback.business_requests() == []
        loopback.close()


class TestFrozenParticipantRecheck:
    """任务 2.2：冻结的参与集合在提交前、执行中及交付前复核，整体取消并零部分交付。"""

    async def test_single_side_revocation_mid_execution_cancels_the_whole_plan(self, tmp_path) -> None:
        """单侧撤权：提交后、交付前收窄调用方对 B 的授权，探针在交付前复核到 B 的 pin。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)

        def narrow_companion_grant() -> None:
            stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]["readableColumns"] = ["id"]

        stack.service.on_submit = narrow_companion_grant
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert all_submissions_name_both_participants(stack)  # B was bound in flight when its grant narrowed
        assert loopback.business_requests() == []
        loopback.close()

    @pytest.mark.parametrize("status", [401, 403, 502])
    async def test_a_refusing_or_failing_service_cancels_before_delivery(self, tmp_path, status: int) -> None:
        """服务拒绝（401/403）或故障（502）整单失败：零交付，零行集读取，不试用第二种凭据。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.service.respond_default(status, {"message": "injected fault"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body
        assert "injected fault" not in str(body)  # the service's own message never reaches the client
        assert all_submissions_name_both_participants(stack)
        sql_reads = loopback.sql_requests()
        assert sql_reads and all(request["authorization"] == QUERY_BEARER for request in sql_reads)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_a_slow_service_times_out_before_delivery(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, query_budget_s=1.0)
        respond_join_inner(stack.service)
        stack.service.on_submit = lambda: time.sleep(1.2)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert "result" not in body
        assert submissions(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_unknown_echo_fields_carry_no_verification_weight(self, tmp_path) -> None:
        """真实契约无参与者回显：陈旧批次字段不是证据，交付只依赖提交前逐模型实时协议核对。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        payload = sql_envelope(JOIN_COLUMNS, ONE_MATCHED_ROW * 2)
        payload["participants"] = [{"code": COMPANION_CODE, "publishedVersion": "v1", "snapshot": "batch-other"}]
        stack.service.respond_default(200, payload)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert len(body["result"]["resultRows"]) == 2
        assert all_submissions_name_both_participants(stack)  # the submission still named the approved plan
        assert loopback.business_requests() == []
        loopback.close()

    async def test_withdrawing_the_bound_companion_before_delivery_refuses(self, tmp_path) -> None:
        """交付前复核覆盖按需绑定的 B：提交后撤回 B 的就绪记录，整体不交付。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)

        def withdraw_companion() -> None:
            stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        stack.service.on_submit = withdraw_companion
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body
        assert all_submissions_name_both_participants(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_an_unsupported_function_terminates_the_whole_plan(self, tmp_path) -> None:
        """任务 4.2（受控环境）：未支持函数被服务整体拒绝——零交付、零逐表取行，不拆分也不补算。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.service.respond_default(400, {"error": "unsupported function jsonb_array_elements"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body
        assert "jsonb_array_elements" not in str(body)  # the service's own message never reaches the client
        assert all_submissions_name_both_participants(stack)  # every attempt is the whole plan in one sql body
        assert loopback.business_requests() == []
        loopback.close()

    async def test_an_unreferenced_companion_withdrawal_before_delivery_does_not_block(self, tmp_path) -> None:
        """未参与计划的 B 在提交后失效，不影响 A 的单表交付。"""
        loopback, stack = federated_stack(tmp_path, f"SELECT materials_name, copy_cnt FROM sdm_gz.{TABLE} ORDER BY id")
        stack.service.respond_default(
            200,
            sql_envelope(
                ("materials_name", "copy_cnt"),
                [{"materials_name": "材料-0001", "copy_cnt": 2}],
            ),
        )

        def withdraw_companion() -> None:
            stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        stack.service.on_submit = withdraw_companion
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert body["result"]["resultRows"]
        submitted = submissions(stack)
        assert len(submitted) == 1 and submitted[0] is not None and set(submitted[0]) == {"sql"}
        assert "S00017H" in submitted[0]["sql"] and COMPANION_CODE not in submitted[0]["sql"]
        assert loopback.business_requests() == []
        loopback.close()
