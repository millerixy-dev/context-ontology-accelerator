# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 2.2 — request isolation, resource release and safe diagnostics.

Concurrent requests get isolated sessions and their own grants; a failing
request never leaks into a healthy one. Every execution — success, failure and
cancellation alike — releases its session, so no rowset outlives the request.
Diagnostics name the refusing stage without row values, credential values or
endpoints. Closing the assembly blocks its own executor only, and a grant
withdrawn after the last page still blocks delivery of details and aggregates.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    ACTIVE_RELEASE,
    AGGREGATE_SQL,
    DETAIL_SQL,
    METADATA_VALUE,
    NS,
    QUERY_BEARER,
    QUERY_VALUE,
    SRC,
    QueryFixtureServer,
    build_binding,
    build_binding_candidate,
    build_manifest_entry,
    build_rowset,
    make_context,
    make_executor,
    make_protocol_reader,
)
from sdm_connector.query_client import SdmQueryClient
from sdm_connector.query_executor import (
    ExecutorUnavailable,
    RequestBudget,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    SingleModelPolicy,
    TrustedQueryContext,
)
from sdm_connector.sql_engine import LocalSqlEngine

pytestmark = pytest.mark.unit


class SessionTracker:
    """A session factory recording every engine it created and its closure."""

    def __init__(self) -> None:
        self.sessions: list[LocalSqlEngine] = []

    def __call__(self) -> LocalSqlEngine:
        engine = LocalSqlEngine()
        self.sessions.append(engine)
        return engine

    @property
    def all_closed(self) -> bool:
        return all(engine._ctx is None for engine in self.sessions)


class SlowEngine(LocalSqlEngine):
    """An engine whose plan execution blocks until released — cancellation probe."""

    def __init__(self, release: threading.Event) -> None:
        super().__init__()
        self.release = release

    def execute(self, statement: str, *, limit_rows: int, deadline: float | None = None):  # noqa: ANN201
        self.release.wait(timeout=30)
        return super().execute(statement, limit_rows=limit_rows, deadline=deadline)


class SlowTracker(SessionTracker):
    """A tracker that hands out blocking engines, for the cancellation probe."""

    def __init__(self, release: threading.Event) -> None:
        super().__init__()
        self.release = release

    def __call__(self) -> SlowEngine:
        engine = SlowEngine(self.release)
        self.sessions.append(engine)
        return engine


@pytest.mark.asyncio
async def test_sessions_are_request_scoped_and_released() -> None:
    """Each execution gets its own session; sessions close on success and failure."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    tracker = SessionTracker()
    executor = make_executor(server, make_context(server.endpoint))
    executor._session_factory = tracker
    await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert len(tracker.sessions) == 1
    assert tracker.all_closed
    server.close()


@pytest.mark.asyncio
async def test_failed_execution_releases_its_session() -> None:
    """A plan that fails inside the engine still closes the session."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    tracker = SessionTracker()
    executor = make_executor(server, make_context(server.endpoint))
    executor._session_factory = tracker
    with pytest.raises(SdmExecutionFailed):
        await executor.execute(
            "SELECT id / 0 FROM sdm_gz.item_material_requirement",
            namespace=NS,
            data_source_id=SRC,
            max_rows=1000,
            timeout_seconds=30,
        )
    assert len(tracker.sessions) == 1
    assert tracker.all_closed
    server.close()


@pytest.mark.asyncio
async def test_concurrent_requests_are_isolated() -> None:
    """Concurrent executors get separate grants; one revocation spares the rest."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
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
async def test_cancellation_releases_the_session_and_aborts_delivery() -> None:
    """Cancelling mid-execution closes the session and returns no rows."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    release = threading.Event()
    tracker = SlowTracker(release)
    executor = make_executor(server, make_context(server.endpoint))
    executor._session_factory = tracker
    task = asyncio.create_task(
        executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    )
    while not tracker.sessions:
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
    server.httpd.rows = build_rowset(501)
    context = make_context(server.endpoint)
    executor = make_executor(server, context)
    messages: list[str] = []

    server.httpd.mode = "duplicate_page"
    server.httpd.fault_from_page = 2
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    messages.append(str(failed.value))

    server.httpd.mode = "type_anomaly"
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    messages.append(str(failed.value))

    server.httpd.mode = "normal"
    server.httpd.fault_from_page = 100
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute("SELECT remark FROM sdm_gz.item_material_requirement", namespace=NS, data_source_id=SRC)
    messages.append(str(refused.value))

    for message in messages:
        assert QUERY_VALUE not in message
        assert METADATA_VALUE not in message
        assert server.endpoint not in message
        assert "材料" not in message  # no row values in diagnostics
    server.close()


@pytest.mark.asyncio
async def test_revocation_after_last_page_blocks_delivery() -> None:
    """A grant withdrawn after the final page still blocks detail and aggregate."""
    for sql, label in ((DETAIL_SQL, "detail"), (AGGREGATE_SQL, "aggregate")):
        server = QueryFixtureServer()
        server.httpd.rows = build_rowset(501)

        class DeliveryProbe:
            """Authorized until reads complete; revoked at the delivery gate."""

            def __init__(self) -> None:
                self.calls = 0

            def __call__(self) -> None:
                self.calls += 1
                # 501 rows read in two pages: probes 1..3 pass (first read, both
                # between-pages), probe 4 is the before-delivery gate.
                if self.calls >= 4:
                    raise PermissionError("grant withdrawn")

        probe = DeliveryProbe()
        context = make_context(server.endpoint, probe=probe)  # type: ignore[arg-type]
        executor = make_executor(server, context)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(sql, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
        assert failed.value.reason == "revoked", label
        assert "before-delivery" in failed.value.message, label
        assert probe.calls == 4, label
        server.close()


@pytest.mark.asyncio
async def test_closed_assembly_blocks_only_its_own_executor() -> None:
    """Closing the assembly blocks its executor; a fresh one serves normally."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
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
async def test_resource_ceiling_stops_the_read_and_releases() -> None:
    """A rowset over the executor ceiling stops reading and keeps no data."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    tracker = SessionTracker()
    executor = make_executor(server, make_context(server.endpoint), max_full_rows=500)
    executor._session_factory = tracker
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "resource-limit"
    assert len(tracker.sessions) == 0  # the read failed before any session existed
    server.close()


@pytest.mark.asyncio
async def test_each_request_gets_its_own_query_credential_header() -> None:
    """Concurrent requests each carry their own bearer on every page request."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)

    def make(subject: str, bearer: str) -> SdmQueryExecutor:
        context = TrustedQueryContext(
            subject=subject,
            namespace_id=NS,
            source_id=SRC,
            authorized_columns=frozenset({"id", "materials_id", "materials_name"}),
            credential_scope_columns=frozenset({"id", "materials_id", "materials_name"}),
            query_bearer=bearer,
            snapshot_basis="batch-2026-12-26",
            authorization_probe=lambda: None,
            budget=RequestBudget(wall_clock_seconds=60.0),
        )
        return SdmQueryExecutor(
            context=context,
            policy=SingleModelPolicy(
                binding=build_binding(server.endpoint),
                manifest_entry=build_manifest_entry(server.endpoint),
                protocol_reader=make_protocol_reader(server),
                binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
                activation_reader=lambda: ACTIVE_RELEASE,
            ),
            page_reader_factory=lambda value: SdmQueryClient(server.endpoint, bearer=value, timeout=10.0),
            session_factory=LocalSqlEngine,
        )

    first = make("user-a", QUERY_BEARER)
    second = make("user-b", "Bearer query-credential-second")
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
    by_bearer = {request["authorization"] for request in server.business_requests()}
    assert by_bearer == {QUERY_BEARER, "Bearer query-credential-second"}
    server.close()
