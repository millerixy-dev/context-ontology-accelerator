# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-11 — 任务 1.2：ExecutionBackend 协议与执行器复核边界。

注入记录型后端重放已授权查询：prepare 只收到一次冻结计划与只读上下文，
构造与 prepare 阶段零业务读取；目标扩大字段范围、改变谓词、参数、连接或
排序语义时，执行器在任何业务请求前拒绝并只释放一次资源。
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    CODE,
    NS,
    QUERY_BEARER,
    RequestBudget,
    SRC,
    TABLE,
    make_context,
    make_executor,
)
from vs_sdm_11_harness import (
    PARAM_SQL,
    PARAM_VALUES,
    RecordingBackend,
    make_recording_executor,
    tampered_target,
)
from sdm_connector.execution_backend import ExecutionBackend
from sdm_connector.query_executor import ModelReadSpec, SdmExecutionRefused, TrustedQueryContext

pytestmark = pytest.mark.unit

AUTHORIZED_SCOPE = frozenset(
    {"id", "materials_id", "materials_name", "copy_cnt", "material_necessity", "materials_type"}
)

INVALID_TARGET_MODES = ("unparseable", "garbage", "wrong-dialect", "cte")
DIVERGENT_TARGET_MODES = (
    "extra-column",
    "changed-predicate",
    "dropped-predicate",
    "changed-param",
    "extra-relation",
    "changed-order",
)


class TestBackendProtocol:
    """EP11.2 — the protocol admits any object with the three runtime methods."""

    def test_the_protocol_admits_method_bearing_objects(self) -> None:
        assert isinstance(RecordingBackend(), ExecutionBackend)
        assert not isinstance(object(), ExecutionBackend)


class TestPreparePhase:
    """The recording backend receives one frozen plan and reads nothing."""

    async def test_prepare_receives_the_frozen_plan_once_without_any_business_read(self) -> None:
        server = make_server()
        backend = RecordingBackend()
        executor = make_recording_executor(server, backend)
        try:
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
        finally:
            server.close()
        assert len(backend.prepared) == 1
        logical = backend.prepared[0]
        assert "WHERE id = 10" in logical.normalized_statement  # the frozen bound text
        assert not server.business_requests()  # zero reads through construction and prepare
        assert len(backend.executions) == 1
        assert backend.closed == 1

    async def test_the_execution_context_is_read_only_and_carries_the_plan_once(self) -> None:
        server = make_server()
        budget = RequestBudget(wall_clock_seconds=60.0)
        backend = RecordingBackend()
        executor = make_recording_executor(server, backend, budget=budget)
        try:
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
        finally:
            server.close()
        target, execution = backend.executions[0]
        plan = execution.plan
        assert plan.logical is backend.prepared[0]  # the handed plan is the frozen one
        assert target.statement  # the executor verified a compiled target before handing context
        specs = execution.specs
        assert isinstance(specs, tuple) and len(specs) == 1
        assert isinstance(specs[0], ModelReadSpec)
        assert specs[0].relation == TABLE and specs[0].model_code == CODE
        assert execution.budget is budget  # the request's shared budget, not a copy
        assert isinstance(execution.deadline, float) and execution.deadline > 0.0
        assert callable(execution.probe) and execution.reader is not None  # one bound page reader
        assert execution.max_full_rows == 50_000  # the executor's configured full-read cap
        # VS-SDM-10: the frozen plan's referenced columns — what an empty rowset
        # still needs to compile — and never wider than the credential scope.
        assert execution.schema_scope == plan.referenced_columns == {"materials_name", "copy_cnt", "id"}
        assert execution.schema_scope <= AUTHORIZED_SCOPE
        await execution.probe("context-check")  # the probe re-checks authorization when called
        assert not isinstance(execution, TrustedQueryContext)
        names = {entry.name for entry in fields(execution)}
        assert "query_bearer" not in names and "credential" not in " ".join(names)
        carried = {str(getattr(execution, entry.name)) for entry in fields(execution)}
        assert QUERY_BEARER not in carried  # the context never carries the query credential


class TestTamperedTargets:
    """A divergent compilation is refused before any read or backend execution."""

    @staticmethod
    async def refuse_tampered(server: Any, mode: str) -> SdmExecutionRefused:
        reference = make_executor(server, make_context(server.endpoint))
        plan = reference._policy.approve(PARAM_SQL, dict(PARAM_VALUES), 100, make_context(server.endpoint))
        backend = RecordingBackend(target=tampered_target(plan.logical, mode))
        executor = make_recording_executor(server, backend)
        with pytest.raises(SdmExecutionRefused) as excinfo:
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
        return excinfo.value

    @pytest.mark.parametrize("mode", INVALID_TARGET_MODES)
    async def test_an_unusable_target_is_refused_as_invalid(self, mode: str) -> None:
        server = make_server()
        try:
            refused = await self.refuse_tampered(server, mode)
        finally:
            server.close()
        assert refused.reason == "backend-target-invalid"

    @pytest.mark.parametrize("mode", DIVERGENT_TARGET_MODES)
    async def test_a_semantically_divergent_target_is_refused_as_divergence(self, mode: str) -> None:
        server = make_server()
        try:
            refused = await self.refuse_tampered(server, mode)
        finally:
            server.close()
        assert refused.reason == "backend-target-divergence"


class TestPrepareFailure:
    """A failing prepare releases the backend once and never executes."""

    async def test_a_refusing_prepare_propagates_and_releases_once(self) -> None:
        server = make_server()
        backend = RecordingBackend(
            prepare_raises=SdmExecutionRefused("backend-plan-unreadable", "the engine cannot read the plan")
        )
        executor = make_recording_executor(server, backend)
        try:
            with pytest.raises(SdmExecutionRefused) as excinfo:
                await executor.execute(
                    PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100
                )
        finally:
            server.close()
        assert excinfo.value.reason == "backend-plan-unreadable"
        assert backend.executions == [] and backend.closed == 1
        assert not server.business_requests()

    async def test_an_unexpected_prepare_failure_still_releases_once(self) -> None:
        server = make_server()
        backend = RecordingBackend(prepare_raises=ValueError("boom"))
        executor = make_recording_executor(server, backend)
        try:
            with pytest.raises(ValueError, match="boom"):
                await executor.execute(
                    PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100
                )
        finally:
            server.close()
        assert backend.executions == [] and backend.closed == 1
        assert not server.business_requests()


def make_server() -> Any:
    """The loopback fixture server; rowsets stay empty because nothing reads."""
    from vs_sdm_04_harness import QueryFixtureServer

    return QueryFixtureServer()


__all__ = ["AUTHORIZED_SCOPE", "DIVERGENT_TARGET_MODES", "INVALID_TARGET_MODES"]
