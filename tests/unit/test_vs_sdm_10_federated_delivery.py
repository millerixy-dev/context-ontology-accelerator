# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-10 — 联合计算与故障（任务 2.1–2.2）的 serve 级验收。

按需解析的参与集合仍沿用 06/07/08 的逐模型契约与独立授权：INNER 两行、LEFT 三行、
按右键计数 2 和 0；同名列不串权（调用方对 B 的 materials_id 无授权时，A 的同名列
不能替它放行）；共享预算约束两侧合计行集。冻结的参与集合在页间与交付前复核：
单侧撤权、第二侧 502、超时、批次不符与读取后撤回 B 的就绪记录都整体取消、释放
会话并零部分交付。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import DATABASE, NS, QUERY_PATH, SRC, TABLE
from vs_sdm_05_harness import TEST_SUBJECT, StubSqlWriter, post_invoke, refusal_body, serve_body, sql_payload
from vs_sdm_06_harness import (
    COMPANION_CODE,
    COMPANION_QUERY_PATH,
    COMPANION_TABLE,
    JOIN_COUNT_SQL,
    JOIN_INNER_SQL,
    JOIN_LEFT_SQL,
    federation_stack,
)

pytestmark = pytest.mark.unit

# Same-name columns: materials_id is published and approved on both models; the join
# reads it on both sides, so each side needs its own grant.
JOIN_ON_SHARED_NAME_SQL = JOIN_INNER_SQL


def federated_stack(tmp_path: Any, sql: str, **kwargs: Any) -> tuple[Any, Any]:
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


def companion_path_reads(stack: Any) -> list[Any]:
    return [request for request in stack.reader.requests if request[0] == COMPANION_QUERY_PATH]


def all_sessions_closed(stack: Any) -> bool:
    return all(session.closed for session in stack.session_factory.sessions)


class TestPerModelAuthorization:
    """任务 2.1：逐模型契约与独立授权，同名列不串权，共享预算。"""

    @pytest.mark.parametrize(
        ("sql", "expected"),
        [
            pytest.param(
                JOIN_INNER_SQL, [{"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}] * 2, id="inner"
            ),
            pytest.param(JOIN_LEFT_SQL, "three rows, the unmatched one null on the companion side", id="left"),
            pytest.param(JOIN_COUNT_SQL, {"M-0001": 2, "M-0002": 0}, id="count"),
        ],
    )
    async def test_the_synthetic_relation_replays_inner_left_and_counts(self, tmp_path, sql, expected) -> None:
        loopback, stack = federated_stack(tmp_path, sql)
        rows = serve_body(await post_invoke(stack, sql_payload()))["result"]["resultRows"]
        if sql == JOIN_LEFT_SQL:
            assert len(rows) == 3
            assert rows[2] == {"id": 2, "materials_id": "M-0002", "materials_name": None}
        elif sql == JOIN_COUNT_SQL:
            assert {row["materials_id"]: row["material_cnt"] for row in rows} == expected
        else:
            assert rows == expected
        assert [relation for relation, _, _ in stack.session_factory.sessions[0].registered] == [
            TABLE,
            COMPANION_TABLE,
        ]
        loopback.close()

    async def test_a_same_name_column_needs_its_own_grant_on_each_side(self, tmp_path) -> None:
        """同名列不串权：调用方对 B 的 materials_id 无授权，A 的同名授权不能替 B 放行连接列。"""
        loopback, stack = federated_stack(tmp_path, JOIN_ON_SHARED_NAME_SQL)
        stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]["readableColumns"] = ["id", "materials_name"]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert stack.reader.requests == []
        loopback.close()

    async def test_the_companion_column_needs_the_companion_credential_scope(self, tmp_path) -> None:
        """B 的列只看 B 的凭据范围：收窄 B 的凭据范围后，A 的凭据范围不能替 B 返回 materials_name。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.credential_scopes[(NS, COMPANION_CODE)]["reachableColumns"] = ["id", "materials_id"]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403  # materials_name is outside B's credential scope
        assert stack.reader.requests == []
        loopback.close()

    async def test_the_shared_budget_bounds_both_sides_together(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, max_full_rows=2)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert "result" not in body
        assert stack.session_factory.sessions == []
        loopback.close()


class TestFrozenParticipantRecheck:
    """任务 2.2：按冻结的参与集合在页间与交付前复核，整体取消并释放资源。"""

    async def test_single_side_revocation_mid_read_cancels_the_whole_plan(self, tmp_path) -> None:
        """单侧撤权：读取 B 的首页后收窄调用方对 B 的授权，探针在页间复核到 B 的 pin。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)

        def narrow_companion_grant(path: str, page: int) -> None:
            if path == COMPANION_QUERY_PATH:
                stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]["readableColumns"] = ["id"]

        stack.reader.on_page_served = narrow_companion_grant
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert companion_path_reads(stack)  # B was being read when its grant narrowed
        assert all_sessions_closed(stack)
        loopback.close()

    async def test_second_side_502_cancels_before_delivery(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, fail_on={COMPANION_QUERY_PATH: 1})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert "result" not in body
        assert all_sessions_closed(stack)
        loopback.close()

    async def test_second_side_timeout_cancels_before_delivery(self, tmp_path) -> None:
        loopback, stack = federated_stack(
            tmp_path, JOIN_INNER_SQL, slow_on={COMPANION_QUERY_PATH: 1.2}, query_budget_s=1.0
        )
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert "result" not in body
        assert all_sessions_closed(stack)
        loopback.close()

    async def test_batch_mismatch_cancels_before_delivery(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, batch_for={COMPANION_QUERY_PATH: "batch-other"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert "result" not in body
        assert all_sessions_closed(stack)
        loopback.close()

    async def test_withdrawing_the_bound_companion_before_delivery_refuses(self, tmp_path) -> None:
        """交付前复核覆盖按需绑定的 B：读取后撤回 B 的就绪记录，整体不交付。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)

        def withdraw_companion(path: str, page: int) -> None:
            if path == COMPANION_QUERY_PATH:
                stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        stack.reader.on_page_served = withdraw_companion
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert "result" not in body
        assert companion_path_reads(stack)
        assert all_sessions_closed(stack)
        loopback.close()

    async def test_an_unreferenced_companion_withdrawal_before_delivery_does_not_block(self, tmp_path) -> None:
        """未参与计划的 B 在读取后失效，不影响 A 的单表交付。"""
        loopback, stack = federated_stack(
            tmp_path, f"SELECT materials_name, copy_cnt FROM {DATABASE}.{TABLE} ORDER BY id"
        )

        def withdraw_companion(path: str, page: int) -> None:
            if path == QUERY_PATH:
                stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        stack.reader.on_page_served = withdraw_companion
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert body["result"]["resultRows"]
        assert companion_path_reads(stack) == []
        loopback.close()
