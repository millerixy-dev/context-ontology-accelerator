# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-06 — 联合计划（任务 1.1–1.2）的 serve 级验收。

读取前整体拒绝：跨库、未知关系、笛卡尔积、未限定 ON 列、单侧越权、裸星号、
无批准关系证明的连接（空声明不自动关联）、伴生协议破损与未激活伴生模型全部
零业务读取；批次不兼容在读取时全局取消。同请求内逐表注册与共享预算交付：
INNER JOIN 两行（重数保留）、LEFT JOIN 三行（空侧 NULL）、分组计数 2 和 0，
联邦开启时的单表语句与停用栈交付同一行集。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import QUERY_PATH, TABLE
from vs_sdm_05_harness import (
    StubSqlWriter,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
    stage_outcomes,
)
from vs_sdm_06_harness import (
    COMPANION_QUERY_PATH,
    COMPANION_TABLE,
    FederationServeStack,
    FederationTrust,
    JOIN_CARTESIAN_SQL,
    JOIN_COUNT_SQL,
    JOIN_CROSS_DB_SQL,
    JOIN_INNER_SQL,
    JOIN_LEFT_SQL,
    JOIN_NO_FK_SQL,
    JOIN_STAR_SQL,
    JOIN_UNAUTHORIZED_SQL,
    JOIN_UNQUALIFIED_ON_SQL,
    JOIN_UNKNOWN_SQL,
    QueryFixtureServer,
    build_rowset,
    companion_protocol,
    federation_stack,
)

pytestmark = pytest.mark.unit

# The single-table statement every single-model replay uses.
DETAIL_SQL = "SELECT materials_name, copy_cnt, material_necessity FROM sdm_gz.item_material_requirement ORDER BY id"


def no_reads(stack: FederationServeStack) -> bool:
    """Whether the stub page reader saw no request on either model's query path."""
    return stack.reader.requests == []


def path_reads(stack: FederationServeStack, path: str) -> list[tuple[str, int, str, str]]:
    """The recorded page requests for one model's query path."""
    return [request for request in stack.reader.requests if request[0] == path]


def federated_stack(tmp_path, sql: str, **kwargs: Any) -> tuple[QueryFixtureServer, FederationServeStack]:
    """An activated federated serve stack with one pinned federated statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


class TestFederatedPlan:
    """任务 1.1–1.2：读取前整体拒绝，同一请求内逐表注册与共享预算交付。"""

    async def test_inner_join_delivers_both_models_rows_with_multiplicity(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 2  # M-0001 matches two material rows; multiplicity is kept
        assert set(rows[0]) == {"id", "materials_id", "materials_name"}
        assert rows[0] == {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}
        assert rows[1] == rows[0]
        assert path_reads(stack, QUERY_PATH) and path_reads(stack, COMPANION_QUERY_PATH)
        assert [relation for relation, _, _ in stack.session_factory.sessions[0].registered] == [
            TABLE,
            COMPANION_TABLE,
        ]
        loopback.close()

    async def test_left_join_keeps_unmatched_primary_row_with_null_companion_columns(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_LEFT_SQL)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 3  # two M-0001 rows plus the unmatched M-0002 row
        assert rows[2] == {"id": 2, "materials_id": "M-0002", "materials_name": None}
        assert rows[0]["materials_name"] == "螺栓" and rows[1]["materials_name"] == "螺栓"
        loopback.close()

    async def test_grouped_count_counts_two_and_zero(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_COUNT_SQL)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert {row["materials_id"]: row["material_cnt"] for row in rows} == {"M-0001": 2, "M-0002": 0}
        loopback.close()

    async def test_cross_database_relation_refuses_before_reads(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_CROSS_DB_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert "result" not in body
        assert no_reads(stack)
        assert stack.session_factory.sessions == []
        loopback.close()

    async def test_unknown_relation_refuses_before_reads(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_UNKNOWN_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_cartesian_product_refuses_before_reads(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_CARTESIAN_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_join_without_fk_evidence_refuses(self, tmp_path) -> None:
        """空声明不自动产生关联：ON 两列都有授权，但批准关系中没有任何方向证明它。"""
        loopback, stack = federated_stack(tmp_path, JOIN_NO_FK_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_unqualified_on_column_refuses(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_UNQUALIFIED_ON_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_single_side_unauthorized_column_refuses(self, tmp_path) -> None:
        """单侧越权：伴生模型的 warehouse_code 不在批准列内，整计划读取前拒绝。"""
        loopback, stack = federated_stack(tmp_path, JOIN_UNAUTHORIZED_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_bare_star_refuses_in_a_joined_plan(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_STAR_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_companion_batch_mismatch_fails_during_read(self, tmp_path) -> None:
        """批次不兼容：伴生页不回显共同批次，全局取消且零交付。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, batch_for={COMPANION_QUERY_PATH: "batch-other"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert path_reads(stack, QUERY_PATH)  # the primary's pages were read
        assert "result" not in body  # zero delivery
        assert stage_outcomes(stack) == [("error", "dispatch")]
        loopback.close()

    async def test_broken_companion_protocol_refuses_before_reads(self, tmp_path) -> None:
        """共同批次核准在读取前核对每个参与者的协议；伴生协议破损零读取。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        broken = companion_protocol()
        broken["apiProtocol"]["pageEndSemantics"] = "unknown"
        stack.companion_protocol_doc = broken
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_reads(stack)
        loopback.close()

    async def test_not_activated_companion_refuses_the_plan_before_reads(self, tmp_path) -> None:
        """未激活伴生模型：引用它的联合计划在读取前整体拒绝（VS-SDM-10 后由计划解析拒绝，而非入口）。"""
        loopback = QueryFixtureServer()
        loopback.httpd.rows = build_rowset(2)
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate(companion=False)
        stack = FederationServeStack(trust, loopback, writer=StubSqlWriter(JOIN_INNER_SQL))
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert no_reads(stack)
        assert stack.session_factory.sessions == []
        loopback.close()

    async def test_single_table_replay_matches_the_federation_off_stack(self, tmp_path) -> None:
        """联邦开启时的单表语句与停用栈交付同一行集。"""
        loopback_on, stack_on = federated_stack(tmp_path, DETAIL_SQL)
        rows_on = serve_body(await post_invoke(stack_on, sql_payload()))["result"]["resultRows"]
        loopback_off, stack_off = federated_stack(tmp_path, DETAIL_SQL, federation=False)
        rows_off = serve_body(await post_invoke(stack_off, sql_payload()))["result"]["resultRows"]
        assert rows_on == rows_off
        loopback_on.close()
        loopback_off.close()
