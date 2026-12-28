# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 2.2 — request isolation, resource release and safe diagnostics.

Concurrent requests get isolated backends and their own grants; a failing
request never leaks into a healthy one. Every execution — success, failure and
cancellation alike — releases its backend exactly once, so no execution
resource outlives the request. Diagnostics name the refusing stage without row
values, credential values or endpoints. Closing the assembly blocks its own
executor only, and a grant withdrawn after the SQL result arrives still blocks
delivery of details and aggregates.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    METADATA_VALUE,
    NS,
    QUERY_VALUE,
    SQL_PATH,
    SRC,
    SqlFixtureService,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
    make_sql_client,
    sql_envelope,
)
from sdm_connector.query_executor import (
    ExecutorUnavailable,
    RequestBudget,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    TrustedQueryContext,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine
from sdm_connector.sql_pushdown import SdmSqlClient as _SdmSqlClient

pytestmark = pytest.mark.unit


class BackendTracker:
    """A backend factory recording every engine it created and its closure."""

    def __init__(self, server: QueryFixtureServer, *, client: _SdmSqlClient | None = None) -> None:
        self.engines: list[CountingPushdown] = []
        self._client = client or make_sql_client(server)

    def __call__(self) -> CountingPushdown:
        engine = CountingPushdown(client=self._client)
        self.engines.append(engine)
        return engine

    @property
    def all_closed(self) -> bool:
        return all(engine.closed == 1 for engine in self.engines)


class CountingPushdown(SdmPushdownEngine):
    """The real engine plus a release counter the lifecycle assertions read."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


def detail_rows(rows: int) -> list[dict[str, object]]:
    """The canned SDM detail projection for ``rows`` snapshot rows."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(rows)]


def attach_detail_service(server: QueryFixtureServer, *, rows: int = 501) -> SqlFixtureService:
    """A canned SQL service answering the standard detail projection."""
    service = SqlFixtureService()
    types = {DETAIL_COLUMNS[0]: "Utf8", DETAIL_COLUMNS[1]: "Int64", DETAIL_COLUMNS[2]: "Boolean"}
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, detail_rows(rows), types=types))
    service.attach(server)
    return service


@pytest.mark.asyncio
async def test_backends_are_request_scoped_and_released() -> None:
    """Each execution gets its own backend; the backend closes on success."""
    server = QueryFixtureServer()
    service = attach_detail_service(server)
    tracker = BackendTracker(server)
    executor = make_executor(server, make_context(server.endpoint), backend_factory=tracker)
    await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert len(tracker.engines) == 1
    assert tracker.all_closed
    assert len(service.requests) == 1
    server.close()


@pytest.mark.asyncio
async def test_failed_execution_releases_its_backend() -> None:
    """A submission the service rejects still closes the backend exactly once."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    service.respond_default(502, {"message": "bad gateway"})
    service.attach(server)
    tracker = BackendTracker(server)
    executor = make_executor(server, make_context(server.endpoint), backend_factory=tracker)
    with pytest.raises(SdmExecutionFailed):
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert len(tracker.engines) == 1
    assert tracker.all_closed
    server.close()


@pytest.mark.asyncio
async def test_concurrent_requests_are_isolated() -> None:
    """Concurrent executors get separate grants; one revocation spares the rest."""
    server = QueryFixtureServer()
    attach_detail_service(server)
    healthy = make_executor(server, make_context(server.endpoint))

    def withdrawn() -> None:
        raise PermissionError("grant withdrawn")

    broken = make_executor(server, make_context(server.endpoint, probe=withdrawn))  # type: ignore[arg-type]
    results = await asyncio.gather(
        healthy.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
        broken.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
        return_exceptions=True,
    )
    success, failure = results
    assert isinstance(failure, SdmExecutionFailed)
    assert failure.reason == "revoked"
    assert not isinstance(success, BaseException)
    assert success.row_count == 501
    server.close()


@pytest.mark.asyncio
async def test_cancellation_releases_the_backend_and_aborts_delivery() -> None:
    """Cancelling mid-execution closes the backend and returns no rows."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, detail_rows(501)))
    release = threading.Event()

    def block_until_released() -> None:
        release.wait(timeout=30)

    service.on_submit = block_until_released
    service.attach(server)
    tracker = BackendTracker(server)
    executor = make_executor(server, make_context(server.endpoint), backend_factory=tracker)
    task = asyncio.create_task(
        executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    )
    while not tracker.engines:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tracker.all_closed
    release.set()
    server.close()


@pytest.mark.asyncio
async def test_diagnostics_carry_no_secrets_or_rows() -> None:
    """Failure messages name the stage without values, credentials or endpoints."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    service.attach(server)
    context = make_context(server.endpoint)
    executor = make_executor(server, context)
    messages: list[str] = []

    service.respond_default(502, {"message": "bad gateway"})
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    messages.append(str(failed.value))

    service.respond_default(
        200,
        sql_envelope(("materials_name",), [{"materials_name": "材料-0001", "extra": "x"}]),
    )
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    messages.append(str(failed.value))

    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute("SELECT remark FROM sdm_gz.item_material_requirement", namespace=NS, data_source_id=SRC)
    messages.append(str(refused.value))

    for message in messages:
        assert QUERY_VALUE not in message
        assert METADATA_VALUE not in message
        assert server.endpoint not in message
        assert SQL_PATH not in message
        assert "材料" not in message  # no row values in diagnostics
    server.close()


@pytest.mark.asyncio
async def test_revocation_before_delivery_blocks_delivery() -> None:
    """A grant withdrawn after the SQL result arrives still blocks detail and aggregate."""
    for sql, label in ((DETAIL_SQL, "detail"), (AGGREGATE_SQL, "aggregate")):
        server = QueryFixtureServer()
        service = SqlFixtureService()
        if sql is DETAIL_SQL:
            envelope = sql_envelope(
                DETAIL_COLUMNS,
                [{"materials_name": "材料-0001", "copy_cnt": 1, "material_necessity": True}],
                types={"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"},
            )
        else:
            envelope = sql_envelope(
                ("materials_type", "material_count"),
                [{"materials_type": "A", "material_count": 1}],
                types={"materials_type": "Utf8", "material_count": "Int64"},
            )
        service.respond_default(200, envelope)
        service.attach(server)

        class DeliveryProbe:
            """Authorized until reads complete; revoked at the delivery gate."""

            def __init__(self) -> None:
                self.calls = 0

            def __call__(self) -> None:
                self.calls += 1
                # One SQL submission per plan: probe 1 passes (before-first-read),
                # probe 2 is the before-delivery gate and refuses.
                if self.calls >= 2:
                    raise PermissionError("grant withdrawn")

        probe = DeliveryProbe()
        context = make_context(server.endpoint, probe=probe)  # type: ignore[arg-type]
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(sql, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
        assert failed.value.reason == "revoked", label
        assert "before-delivery" in failed.value.message, label
        assert probe.calls == 2, label
        server.close()


@pytest.mark.asyncio
async def test_closed_assembly_blocks_only_its_own_executor() -> None:
    """Closing the assembly blocks its executor; a fresh one serves normally."""
    server = QueryFixtureServer()
    attach_detail_service(server)
    closed = make_executor(server, make_context(server.endpoint))
    await closed.close()
    with pytest.raises(ExecutorUnavailable):
        await closed.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    health = await closed.health_check()
    assert health == {"ok": False, "reason": "closed"}
    fresh = make_executor(server, make_context(server.endpoint))
    result = await fresh.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == 501
    assert result.engine == "sdm"
    server.close()


@pytest.mark.asyncio
async def test_each_request_gets_its_own_query_credential_header() -> None:
    """Concurrent requests each carry their own credential on the SQL submission."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]))
    service.attach(server)

    def make(subject: str, value: str) -> SdmQueryExecutor:
        context = TrustedQueryContext(
            subject=subject,
            namespace_id=NS,
            source_id=SRC,
            authorized_columns=frozenset({"id", "materials_id", "materials_name"}),
            credential_scope_columns=frozenset({"id", "materials_id", "materials_name"}),
            snapshot_basis="batch-2026-12-26",
            authorization_probe=lambda: None,
            budget=RequestBudget(wall_clock_seconds=60.0),
        )
        return make_executor(
            server,
            context,
            backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server, value=value)),
        )

    first = make("user-a", QUERY_VALUE)
    second = make("user-b", "query-credential-second")
    await asyncio.gather(
        first.execute(
            "SELECT materials_name FROM sdm_gz.item_material_requirement",
            namespace=NS,
            data_source_id=SRC,
            max_rows=1000,
            timeout_seconds=30,
        ),
        second.execute(
            "SELECT materials_name FROM sdm_gz.item_material_requirement",
            namespace=NS,
            data_source_id=SRC,
            max_rows=1000,
            timeout_seconds=30,
        ),
    )
    by_bearer = {request["authorization"] for request in server.sql_requests()}
    assert by_bearer == {f"Bearer {QUERY_VALUE}", "Bearer query-credential-second"}
    assert server.business_requests() == []  # no request ever touched the rowset path
    server.close()
