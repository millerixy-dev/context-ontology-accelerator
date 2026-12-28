# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-06 — 联合计划（任务 1.1–1.2）的 serve 级验收。

VS-SDM-014 之后执行走整体 SQL 下推：提交前整体拒绝依旧零业务读取（跨库、
未知关系、笛卡尔积、未限定 ON 列、单侧越权、裸星号、无批准关系证明的连接、
伴生协议破损与未激活伴生模型）；交付类场景由获准的 SQL 服务一次计算完成
——INNER JOIN 两行（重数保留）、LEFT JOIN 三行（空侧 NULL）、分组计数 2 和 0，
每个计划恰好一次提交，行集路径零请求；参与者回显漂移在交付前整单失败；
联邦开启时的单表语句与停用栈交付同一行集。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    DETAIL_COLUMNS,
    DETAIL_SQL,
    build_rowset,
    sql_envelope,
)
from vs_sdm_05_harness import (
    StubSqlWriter,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
    stage_outcomes,
)
from vs_sdm_06_harness import (
    COMPANION_CODE,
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
    companion_protocol,
    federation_stack,
    join_participants,
    respond_join_count,
    respond_join_inner,
    respond_join_left,
)

pytestmark = pytest.mark.unit


def no_submissions(stack: FederationServeStack) -> bool:
    """Whether the canned SQL service saw no submission at all."""
    return stack.service.requests == []


def submissions(stack: FederationServeStack) -> list[dict[str, Any] | None]:
    """The SQL service bodies this stack submitted."""
    return list(stack.service.requests)


def canned_detail(rows: int) -> list[dict[str, Any]]:
    """The canned single-model detail projection over the first ``rows`` snapshot rows."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(rows)]


def federated_stack(tmp_path, sql: str, **kwargs: Any) -> tuple[QueryFixtureServer, FederationServeStack]:
    """An activated federated serve stack with one pinned federated statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


class TestFederatedPlan:
    """任务 1.1–1.2：提交前整体拒绝，一次提交交付联合结果。"""

    async def test_inner_join_delivers_both_models_rows_with_multiplicity(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 2  # M-0001 matches two material rows; multiplicity is kept
        assert set(rows[0]) == {"id", "materials_id", "materials_name"}
        assert rows[0] == {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}
        assert rows[1] == rows[0]
        assert len(submissions(stack)) == 1  # the whole plan went to the service once
        submitted = submissions(stack)[0]
        assert submitted is not None and COMPANION_CODE in submitted["statement"]
        assert loopback.business_requests() == []  # no model rowset page was read
        loopback.close()

    async def test_left_join_keeps_unmatched_primary_row_with_null_companion_columns(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_LEFT_SQL)
        respond_join_left(stack.service)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 3  # two M-0001 rows plus the unmatched M-0002 row
        assert rows[2] == {"id": 2, "materials_id": "M-0002", "materials_name": None}
        assert rows[0]["materials_name"] == "螺栓" and rows[1]["materials_name"] == "螺栓"
        assert len(submissions(stack)) == 1 and loopback.business_requests() == []
        loopback.close()

    async def test_grouped_count_counts_two_and_zero(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_COUNT_SQL)
        respond_join_count(stack.service)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert {row["materials_id"]: row["material_cnt"] for row in rows} == {"M-0001": 2, "M-0002": 0}
        assert len(submissions(stack)) == 1 and loopback.business_requests() == []
        loopback.close()

    async def test_cross_database_relation_refuses_before_submission(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_CROSS_DB_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert "result" not in body
        assert no_submissions(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_unknown_relation_refuses_before_submission(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_UNKNOWN_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_cartesian_product_refuses_before_submission(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_CARTESIAN_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_join_without_fk_evidence_refuses(self, tmp_path) -> None:
        """空声明不自动产生关联：ON 两列都有授权，但批准关系中没有任何方向证明它。"""
        loopback, stack = federated_stack(tmp_path, JOIN_NO_FK_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_unqualified_on_column_refuses(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_UNQUALIFIED_ON_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_single_side_unauthorized_column_refuses(self, tmp_path) -> None:
        """单侧越权：伴生模型的 warehouse_code 不在批准列内，整计划提交前拒绝。"""
        loopback, stack = federated_stack(tmp_path, JOIN_UNAUTHORIZED_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_bare_star_refuses_in_a_joined_plan(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_STAR_SQL)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_companion_echo_drift_fails_before_delivery(self, tmp_path) -> None:
        """参与者回显漂移：伴生以别的批次计算，结果在交付前整单失败。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        echo = join_participants()
        echo[1]["snapshot"] = "batch-other"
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
        # the strategy retries a failing plan once, so more than one submission is legal;
        # what must hold is zero delivery and zero rowset reads
        assert submissions(stack) and all(
            request and COMPANION_CODE in request["statement"] for request in submissions(stack)
        )
        assert loopback.business_requests() == []
        assert "result" not in body  # zero delivery
        assert stage_outcomes(stack) == [("error", "dispatch")]
        loopback.close()

    async def test_broken_companion_protocol_refuses_before_submission(self, tmp_path) -> None:
        """同版本下伴生协议的查询声明漂移在提交前拒绝；零提交。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        broken = companion_protocol()
        broken["apiProtocol"]["queryPath"] = "not-a-path"
        stack.companion_protocol_doc = broken
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert no_submissions(stack)
        loopback.close()

    async def test_not_activated_companion_refuses_the_plan_before_submission(self, tmp_path) -> None:
        """未激活伴生模型：引用它的联合计划在提交前整体拒绝（VS-SDM-10 后由计划解析拒绝，而非入口）。"""
        loopback = QueryFixtureServer()
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate(companion=False)
        stack = FederationServeStack(trust, loopback, writer=StubSqlWriter(JOIN_INNER_SQL))
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert no_submissions(stack)
        assert loopback.business_requests() == []
        loopback.close()

    async def test_single_table_replay_matches_the_federation_off_stack(self, tmp_path) -> None:
        """联邦开启时的单表语句与停用栈交付同一行集。"""
        detail = sql_envelope(DETAIL_COLUMNS, canned_detail(2))
        loopback_on, stack_on = federated_stack(tmp_path, DETAIL_SQL)
        stack_on.service.respond_default(200, detail)
        rows_on = serve_body(await post_invoke(stack_on, sql_payload()))["result"]["resultRows"]
        loopback_off, stack_off = federated_stack(tmp_path, DETAIL_SQL, federation=False)
        stack_off.service.respond_default(200, detail)
        rows_off = serve_body(await post_invoke(stack_off, sql_payload()))["result"]["resultRows"]
        assert rows_on == rows_off
        assert len(submissions(stack_on)) == 1 and len(submissions(stack_off)) == 1
        loopback_on.close()
        loopback_off.close()
