# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-11 — 任务 1.1：两条策略冻结不可变逻辑计划，缺逻辑计划的旧计划拒绝。

EP11.1 在绑定与审计完成、方言渲染之前冻结调用侧计划：规范化文本（trino，
参数已绑定，表名为不带库名的裸逻辑名）、类型化参数对、关系与列映射、审批链
摘要。SDM 下推后端（VS-SDM-014）的目标编译与提交以冻结文本为唯一输入；
旧策略只提供 statement 而没有冻结计划时，执行器在构造后端和任何提交前拒绝，
零取行、零会话。
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
import sqlglot

# isort: off

# The harnesses put deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    DETAIL_SQL,
    NS,
    SRC,
    TABLE,
    QueryFixtureServer,
    SqlFixtureService,
    build_binding_candidate,
    make_context,
    make_executor,
)
from vs_sdm_05_harness import StubSqlWriter, post_invoke, serve_body, sql_payload
from vs_sdm_06_harness import CODE, COMPANION_CODE, COMPANION_TABLE, JOIN_INNER_SQL, federation_stack
from vs_sdm_11_harness import PARAM_SQL, PARAM_VALUES, RecordingBackend, make_recording_executor
from sdm_connector.execution_backend import approval_digest
from sdm_connector.query_executor import ApprovedPlan, SdmExecutionRefused

pytestmark = pytest.mark.unit

# The witness statement: trino and postgres render the cast target differently,
# so the frozen text proves which dialect the plan was frozen in.
CAST_SQL = f"SELECT CAST(copy_cnt AS DOUBLE) AS scale, materials_name FROM sdm_gz.{TABLE} ORDER BY id"
# The ordering witness: the approved direction is frozen in the caller dialect,
# and only the engine statement renders the NULL ordering.
DESC_SQL = f"SELECT materials_name, copy_cnt FROM sdm_gz.{TABLE} ORDER BY copy_cnt DESC, id"


class TestSingleModelPlan:
    """EP11.1 — the default policy freezes the caller-side plan before rendering."""

    def test_the_frozen_plan_keeps_the_caller_dialect_and_column_map(self) -> None:
        server = QueryFixtureServer()
        context = make_context(server.endpoint)
        executor = make_executor(server, context)
        try:
            plan = executor._policy.approve(CAST_SQL, None, 100, context)
        finally:
            server.close()
        assert plan.logical is not None
        logical = plan.logical
        tree = sqlglot.parse_one(logical.normalized_statement, read="trino")
        assert tree.sql(dialect="trino") == logical.normalized_statement  # round-trips in trino
        assert "CAST(copy_cnt AS DOUBLE)" in logical.normalized_statement  # the caller dialect
        assert "DOUBLE PRECISION" not in logical.normalized_statement  # frozen before engine rendering
        assert "DOUBLE PRECISION" in plan.statement  # the engine statement renders postgres
        assert logical.column_map == {TABLE: frozenset({"id", "materials_name", "copy_cnt"})}
        assert logical.params == ()
        assert len(logical.policy_digest) == 64 and int(logical.policy_digest, 16) >= 0

    def test_the_frozen_plan_keeps_the_bare_logical_name_and_the_approved_direction(self) -> None:
        """VS-SDM-014 — 表名是不带库名的裸逻辑名，DESC 只在引擎语句里补 NULLS LAST。"""
        server = QueryFixtureServer()
        context = make_context(server.endpoint)
        executor = make_executor(server, context)
        try:
            plan = executor._policy.approve(DESC_SQL, None, 100, context)
        finally:
            server.close()
        assert plan.logical is not None
        tree = sqlglot.parse_one(plan.logical.normalized_statement, read="trino")
        tables = list(tree.find_all(sqlglot.exp.Table))
        assert [table.name for table in tables] == [TABLE]  # the bare logical name the executor verifies
        assert all(table.db == "" and table.catalog == "" for table in tables)  # no database prefix rides the plan
        assert "ORDER BY copy_cnt DESC, id" in plan.logical.normalized_statement  # frozen in the caller dialect
        assert "NULLS LAST" not in plan.logical.normalized_statement
        assert "ORDER BY copy_cnt DESC NULLS LAST, id" in plan.statement  # only the engine statement renders it

    async def test_the_frozen_plan_records_typed_parameters(self) -> None:
        server = QueryFixtureServer()
        backend = RecordingBackend()
        executor = make_recording_executor(server, backend)
        try:
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
        finally:
            server.close()
        logical = backend.prepared[0]
        assert logical.params == (("id", 10),)
        assert "WHERE id = 10" in logical.normalized_statement  # bound before freezing
        assert ":" not in logical.normalized_statement

    async def test_the_policy_digest_tracks_the_approval_chain(self) -> None:
        server = QueryFixtureServer()
        backend = RecordingBackend()
        executor = make_recording_executor(server, backend)
        try:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=100)
            first_digest = backend.prepared[0].policy_digest
        finally:
            server.close()
        server = QueryFixtureServer()
        executor = make_executor(server, make_context(server.endpoint))
        try:
            plan = executor._policy.approve(DETAIL_SQL, None, 100, make_context(server.endpoint))
            assert plan.logical is not None and plan.logical.policy_digest == first_digest
        finally:
            server.close()
        # The same approval chain with a different approved key digest-differs.
        server = QueryFixtureServer()
        candidate = dict(build_binding_candidate(build_binding_candidate_source(server)))
        candidate["primaryKey"] = ("materials_id",)
        executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
        try:
            plan = executor._policy.approve(DETAIL_SQL, None, 100, make_context(server.endpoint))
            assert plan.logical is not None and plan.logical.policy_digest != first_digest
        finally:
            server.close()


class TestFederatedPlan:
    """EP11.1 — the federated policy freezes one plan covering both participants."""

    async def test_the_federated_plan_records_both_relations_and_shared_digest(self, tmp_path: Any) -> None:
        backend = RecordingBackend()
        loopback, stack = federation_stack(tmp_path, StubSqlWriter(JOIN_INNER_SQL), backend_factory=lambda: backend)
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            loopback.close()
        assert body["result"]["resultRows"] == [{"materials_name": "螺栓"}]  # the canned recording result
        assert len(backend.prepared) == 1
        logical = backend.prepared[0]
        assert set(logical.column_map) == {TABLE, COMPANION_TABLE}
        assert logical.column_map[TABLE] and logical.column_map[COMPANION_TABLE]
        target, context = backend.executions[0]
        assert len(context.specs) == 2  # one read spec per participant, primary first
        assert [spec.model_code for spec in context.specs] == [CODE, COMPANION_CODE]
        candidates = {
            CODE: stack.trust.bindings.candidate(NS, SRC, CODE),
            COMPANION_CODE: stack.trust.bindings.candidate(NS, SRC, COMPANION_CODE),
        }
        assert logical.policy_digest == approval_digest(candidates)


class TestLegacyPlans:
    """VS-SDM-014 — a policy that freezes no logical plan refuses before any backend or submission."""

    async def test_a_plan_without_a_logical_plan_never_reaches_a_backend(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.attach(server)
        reference = make_executor(server, make_context(server.endpoint))
        approved = reference._policy.approve(DETAIL_SQL, None, 1000, make_context(server.endpoint))
        assert approved.logical is not None

        class LegacyPolicy:
            """Replays the reference approval with the logical plan stripped."""

            def approve(self, statement: str, params: Any, max_rows: int, context: Any) -> ApprovedPlan:
                return dataclasses.replace(approved, logical=None)

            def declared_columns(self) -> list[tuple[str, str]]:
                return reference._policy.declared_columns()

        backend = RecordingBackend()
        factory_calls: list[int] = []

        def backend_factory() -> RecordingBackend:
            factory_calls.append(1)
            return backend

        executor = make_executor(server, make_context(server.endpoint), backend_factory=backend_factory)
        executor._policy = LegacyPolicy()
        try:
            with pytest.raises(SdmExecutionRefused) as excinfo:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert excinfo.value.reason == "execution-plan-missing"
        assert factory_calls == []  # no engine was ever built: zero row fetch, zero session
        assert backend.prepared == [] and backend.executions == [] and backend.closed == 0
        assert service.requests == []  # nothing was submitted to the SQL service
        assert server.business_requests() == []  # and no model rowset page was read


def build_binding_candidate_source(server: Any) -> dict[str, Any]:
    """The manifest entry the default approval chain cites."""
    from vs_sdm_04_harness import build_manifest_entry

    return build_manifest_entry(server.endpoint)
