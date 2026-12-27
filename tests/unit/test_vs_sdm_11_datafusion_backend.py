# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-11 — 任务 2.1-2.2：DataFusionEngine 注入与共享执行约束。

注入 DataFusionEngine 重放 04、05、06 的既有用例：空集、跨页、NULL、聚合、
联邦、列序与截断结果与旧路径逐行一致。预算、资源上限、授权探针与 finally
清理走同一份共享路径：任何失败释放一次后端句柄，不交付部分结果，下一次
请求拿到全新后端实例。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    DETAIL_SQL,
    NS,
    RequestBudget,
    SRC,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
)
from vs_sdm_05_harness import (
    ServeStack,
    StubSqlWriter,
    TrustState,
    activated,
    fixture_server,
    post_invoke,
    serve_body,
    sql_payload,
)
from vs_sdm_06_harness import JOIN_INNER_SQL, federation_stack
from vs_sdm_11_harness import PARAM_SQL, PARAM_VALUES, RecordingBackend, make_recording_executor
from sdm_connector.execution_backend import (
    DATAFUSION_BACKEND_NAME,
    DataFusionEngine,
    ExecutionBackend,
    resolve_execution_backend_factory,
)
from sdm_connector.query_executor import SdmExecutionFailed
from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

pytestmark = pytest.mark.unit

NULL_COLUMNS_SQL = (
    "SELECT materials_name, requirement_qty, warehouse_code, remark FROM sdm_gz.item_material_requirement ORDER BY id"
)
REVERSED_SQL = "SELECT copy_cnt, materials_name FROM sdm_gz.item_material_requirement ORDER BY id"


class CountingDataFusion(DataFusionEngine):
    """The real engine plus a release counter the lifecycle assertions read."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


def make_datafusion_executor(server: Any, **overrides: Any) -> Any:
    """The real executor wired to a real DataFusionEngine over the 04 fixtures."""
    return make_executor(server, make_context(server.endpoint, **overrides), backend_factory=DataFusionEngine)


async def parity_pair(
    server: Any, sql: str, *, params: dict[str, Any] | None = None, max_rows: int = 1000
) -> tuple[Any, Any]:
    """Run one query through the legacy path and the injected engine path."""
    legacy = await make_executor(server, make_context(server.endpoint)).execute(
        sql, namespace=NS, data_source_id=SRC, params=params, max_rows=max_rows, timeout_seconds=30
    )
    backend = await make_datafusion_executor(server).execute(
        sql, namespace=NS, data_source_id=SRC, params=params, max_rows=max_rows, timeout_seconds=30
    )
    return legacy, backend


def assert_parity(legacy: Any, backend: Any) -> None:
    """The engine path must deliver the legacy path's exact result."""
    assert backend.columns == legacy.columns
    assert backend.column_types == legacy.column_types
    assert backend.rows == legacy.rows
    assert backend.row_count == legacy.row_count
    assert backend.truncated == legacy.truncated


class TestDataFusionParity:
    """EP11.3 — the injected engine replays every legacy single-model result."""

    async def test_an_empty_rowset_keeps_the_declared_shape(self) -> None:
        server = QueryFixtureServer()  # the rowset stays empty
        try:
            legacy, backend = await parity_pair(server, DETAIL_SQL)
        finally:
            server.close()
        assert legacy.row_count == 0 and backend.row_count == 0
        assert_parity(legacy, backend)

    async def test_a_cross_page_rowset_matches_the_legacy_path(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        try:
            legacy, backend = await parity_pair(server, DETAIL_SQL)
        finally:
            server.close()
        assert legacy.row_count == 501  # two pages: 500 + 1
        assert_parity(legacy, backend)

    async def test_nullable_columns_round_trip_identically(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        nullable_grant = ("id", "materials_id", "materials_name", "requirement_qty", "warehouse_code", "remark")
        legacy = await make_executor(server, make_context(server.endpoint, authorized=nullable_grant)).execute(
            NULL_COLUMNS_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30
        )
        backend = await make_executor(
            server,
            make_context(server.endpoint, authorized=nullable_grant),
            backend_factory=DataFusionEngine,
        ).execute(NULL_COLUMNS_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
        server.close()
        assert any(row["requirement_qty"] is None for row in backend.rows)
        assert any(row["warehouse_code"] is None for row in backend.rows)
        assert any(row["remark"] == '{"note": "payload"}' for row in backend.rows)
        assert_parity(legacy, backend)

    async def test_an_aggregate_matches_the_legacy_path(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        try:
            legacy, backend = await parity_pair(server, AGGREGATE_SQL)
        finally:
            server.close()
        assert backend.row_count == 2  # type A first with 500 rows, then type B
        assert backend.rows[0]["material_count"] == 500
        assert_parity(legacy, backend)

    async def test_column_order_and_truncation_match_the_legacy_path(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        try:
            legacy, backend = await parity_pair(server, REVERSED_SQL, max_rows=100)
        finally:
            server.close()
        assert backend.columns == ["copy_cnt", "materials_name"]  # the SELECT order, not the manifest order
        assert legacy.truncated and backend.truncated
        assert legacy.row_count == backend.row_count == 100
        assert backend.rows == legacy.rows

    async def test_typed_parameters_match_the_legacy_path(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        try:
            legacy, backend = await parity_pair(server, PARAM_SQL, params=dict(PARAM_VALUES))
        finally:
            server.close()
        assert legacy.row_count == backend.row_count == 1
        assert_parity(legacy, backend)

    async def test_the_federated_join_matches_the_legacy_path(self, tmp_path: Path) -> None:
        loopback, legacy_stack = federation_stack(tmp_path, StubSqlWriter(JOIN_INNER_SQL))
        try:
            legacy_rows = serve_body(await post_invoke(legacy_stack, sql_payload()))["result"]["resultRows"]
        finally:
            loopback.close()
        loopback, engine_stack = federation_stack(
            tmp_path, StubSqlWriter(JOIN_INNER_SQL), backend_factory=DataFusionEngine
        )
        try:
            engine_rows = serve_body(await post_invoke(engine_stack, sql_payload()))["result"]["resultRows"]
        finally:
            loopback.close()
        assert len(legacy_rows) == 2  # the known M-0001 multiplicity
        assert engine_rows == legacy_rows

    async def test_the_serve_replay_matches_the_legacy_single_model_path(self, tmp_path: Path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        legacy_stack = ServeStack(trust, server)
        engine_stack = ServeStack(trust, server, backend_factory=DataFusionEngine)
        try:
            legacy_rows = serve_body(await post_invoke(legacy_stack, sql_payload()))["result"]["resultRows"]
            engine_rows = serve_body(await post_invoke(engine_stack, sql_payload()))["result"]["resultRows"]
        finally:
            server.close()
        assert len(legacy_rows) == 501
        assert engine_rows == legacy_rows


class TestFactoryResolution:
    """EP11.3 — the registry resolves the named backend and refuses unknown ones."""

    def test_the_factory_resolves_datafusion(self) -> None:
        factory = resolve_execution_backend_factory(DATAFUSION_BACKEND_NAME)
        assert isinstance(factory(), ExecutionBackend)

    def test_an_unregistered_name_is_refused_with_the_available_list(self) -> None:
        with pytest.raises(ValueError, match="datafusion"):
            resolve_execution_backend_factory("missing-engine")


class TestServeFactoryBinding:
    """The serve config binds the deployment's execution backend by name."""

    @staticmethod
    def _config_payload(tmp_path: Path) -> dict[str, Any]:
        return {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelCode": "S00017H",
            "registryPath": str(tmp_path / "registry.json"),
            "versionManifestPath": str(tmp_path / "versions.json"),
            "bindingManifestPath": str(tmp_path / "bindings.json"),
            "readinessStorePath": str(tmp_path / "readiness.json"),
            "snapshotBasis": "batch-2026-12-26",
        }

    def test_the_config_defaults_to_sdm(self, tmp_path: Path) -> None:
        from sdm_connector.sql_pushdown import SDM_BACKEND_NAME

        payload = self._config_payload(tmp_path) | {"sqlQueryPath": "/v1/console/views/execute-sql"}
        path = tmp_path / "serve-config.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        config = load_sql_serve_config(path)
        assert config.execution_backend == SDM_BACKEND_NAME

    def test_the_config_parses_a_registered_backend_name(self, tmp_path: Path) -> None:
        payload = self._config_payload(tmp_path) | {"executionBackend": DATAFUSION_BACKEND_NAME}
        path = tmp_path / "serve-config.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        config = load_sql_serve_config(path)
        assert config.execution_backend == "datafusion"

    def test_a_blank_backend_name_is_refused(self, tmp_path: Path) -> None:
        payload = self._config_payload(tmp_path) | {"executionBackend": "   "}
        path = tmp_path / "serve-config.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(SqlServeConfigError, match="executionBackend"):
            load_sql_serve_config(path)


class TestSharedExecutionConstraints:
    """EP11.2 — budget, probes and release discipline ride the shared path."""

    async def test_an_exhausted_budget_gates_before_the_backend_exists(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        engine = CountingDataFusion()
        executor = make_executor(
            server,
            make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=0.0)),
            backend_factory=lambda: engine,
        )
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason == "budget-exhausted"
        assert engine.closed == 0  # the factory was never reached
        assert not server.business_requests()

    async def test_the_resource_ceiling_stops_the_backend_read_and_releases_once(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        engine = CountingDataFusion()
        executor = make_executor(
            server, make_context(server.endpoint), backend_factory=lambda: engine, max_full_rows=300
        )
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason == "resource-limit"
        assert engine.closed == 1  # the backend handle released exactly once

    async def test_a_revoked_probe_blocks_before_any_backend_execution(self) -> None:
        server = QueryFixtureServer()

        def withdrawn() -> None:
            raise PermissionError("grant withdrawn")

        backend = RecordingBackend()
        executor = make_recording_executor(server, backend, probe=withdrawn)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(
                    PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100
                )
        finally:
            server.close()
        assert failed.value.reason == "revoked"
        assert len(backend.prepared) == 1  # prepare ran: compilation reads nothing
        assert backend.executions == []  # the execution never started
        assert backend.closed == 1
        assert not server.business_requests()

    async def test_revocation_at_the_delivery_gate_still_blocks_delivery(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)

        class DeliveryProbe:
            """Authorized until reads complete; revoked at the delivery gate."""

            def __init__(self) -> None:
                self.calls = 0

            def __call__(self) -> None:
                self.calls += 1
                # Two pages: the before-first-read probe, both between-pages
                # probes and the before-delivery gate — call 4 is the gate.
                if self.calls >= 4:
                    raise PermissionError("grant withdrawn")

        engine = CountingDataFusion()
        executor = make_executor(
            server, make_context(server.endpoint, probe=DeliveryProbe()), backend_factory=lambda: engine
        )
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason == "revoked"
        assert "before-delivery" in failed.value.message
        assert engine.closed == 1

    async def test_a_failing_execute_releases_once_and_delivers_nothing(self) -> None:
        server = QueryFixtureServer()
        backend = RecordingBackend(execute_raises=SdmExecutionFailed("engine-failed", "the engine stopped"))
        executor = make_recording_executor(server, backend)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(
                    PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100
                )
        finally:
            server.close()
        assert failed.value.reason == "engine-failed"
        assert backend.closed == 1  # exactly one release despite the failure
        assert not server.business_requests()

    async def test_cancellation_releases_the_backend_and_aborts_delivery(self) -> None:
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)
        server.httpd.mode = "slow"
        server.httpd.slow_seconds = 2.0
        engine = CountingDataFusion()
        executor = make_executor(server, make_context(server.endpoint), backend_factory=lambda: engine)
        try:
            task = asyncio.create_task(
                executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
            )
            await asyncio.sleep(0.3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            server.close()
        assert engine.closed == 1  # cancellation releases the backend handle

    async def test_each_execution_gets_its_own_backend_instance(self) -> None:
        server = QueryFixtureServer()
        instances: list[RecordingBackend] = []

        def factory() -> RecordingBackend:
            backend = RecordingBackend()
            instances.append(backend)
            return backend

        executor = make_executor(server, make_context(server.endpoint), backend_factory=factory)
        try:
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
            await executor.execute(PARAM_SQL, namespace=NS, data_source_id=SRC, params=dict(PARAM_VALUES), max_rows=100)
        finally:
            server.close()
        assert len(instances) == 2  # one per execution, never reused
        assert instances[0] is not instances[1]
        assert all(backend.closed == 1 for backend in instances)
