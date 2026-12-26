# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 1.2 — paged rowset reads under version, snapshot and order.

Every execution reads the full authorized rowset page by page with the
approved version echo, batch echo and strictly ascending order key. The page
end follows the published ``page-returned-rows`` semantics: the first short
page terminates the read. Row multiplicity is preserved across pages, and any
break — timeout, repeated page, revocation, 502, version or snapshot drift,
budget overrun — fails the whole query instead of returning a partial result.
"""

from __future__ import annotations

import asyncio

import pytest

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    EXPECTED_SORT,
    GROUP_COLUMN,
    NS,
    SRC,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
)
from sdm_connector.api_client import SdmApiError
from sdm_connector.query_executor import RequestBudget, SdmExecutionFailed

pytestmark = pytest.mark.unit

PAGE_SIZE = 500


def make_server(rows: int = 501) -> QueryFixtureServer:
    """A fixture server carrying the requested rowset size."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(rows)
    return server


@pytest.mark.asyncio
@pytest.mark.parametrize("row_count,expected_requests", [(0, 1), (1, 1), (500, 2), (501, 2), (1000, 3)])
async def test_page_end_follows_returned_rows(row_count: int, expected_requests: int) -> None:
    """The read stops at the first short page; empty rowsets still execute."""
    server = make_server(row_count)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == row_count
    assert result.truncated is False
    query_requests = server.business_requests()
    assert len(query_requests) == expected_requests
    for request in query_requests:
        assert request["params"]["sort"] == EXPECTED_SORT
        assert request["params"]["batch"] == "batch-2026-12-26"
    server.close()


@pytest.mark.asyncio
async def test_row_multiplicity_survives_paging() -> None:
    """Rows with repeated values keep their multiplicity; nothing is deduped."""
    server = make_server(501)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    names = [row["materials_name"] for row in result.rows]
    assert names.count("材料-0010") == 2  # rows 10 and 11 share the duplicate name
    assert len(names) == 501
    triplets = {(row["materials_name"], row["copy_cnt"], row["material_necessity"]) for row in result.rows}
    assert len(triplets) == 500  # the duplicate pair collapses as a set but not as rows
    server.close()


@pytest.mark.asyncio
async def test_execution_timeout_fails_the_whole_query() -> None:
    """A slow page pushes execution past its deadline; no rows are returned."""
    server = make_server(501)
    server.httpd.mode = "slow"
    server.httpd.slow_seconds = 3.0
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=1)
    assert failed.value.reason == "timeout"
    server.close()


@pytest.mark.asyncio
async def test_repeated_page_fails_the_whole_query() -> None:
    """A page that repeats the previous order key is rejected unread-into-engine."""
    server = make_server(501)
    server.httpd.mode = "duplicate_page"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "duplicate-page"
    server.close()


@pytest.mark.asyncio
async def test_reordered_page_fails_the_whole_query() -> None:
    """A page out of the approved order fails with the duplicate-page reason."""
    server = make_server(1000)
    server.httpd.mode = "reorder"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "duplicate-page"
    server.close()


@pytest.mark.asyncio
async def test_mid_read_revocation_fails_the_whole_query() -> None:
    """A grant withdrawn between pages stops the read; nothing is delivered."""
    server = make_server(501)
    probe_calls: list[int] = []

    class Probe:
        def __init__(self) -> None:
            self.revoked = False

        def __call__(self) -> None:
            probe_calls.append(1)
            if self.revoked:
                raise PermissionError("grant withdrawn")

    probe = Probe()
    context = make_context(server.endpoint, probe=probe)  # type: ignore[arg-type]

    def after_first_page(page: int) -> None:
        if page == 1:
            probe.revoked = True

    server.httpd.on_page_served = after_first_page
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "revoked"
    assert "between-pages-1" in failed.value.message
    server.close()


@pytest.mark.asyncio
async def test_http_502_fails_the_whole_query() -> None:
    """A gateway failure mid-read surfaces as the query stage error."""
    server = make_server(501)
    server.httpd.mode = "http_502"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmApiError) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.stage == "query"
    assert "502" in str(failed.value)
    server.close()


@pytest.mark.asyncio
async def test_version_drift_fails_the_whole_query() -> None:
    """A page reporting a different version than the approved one is rejected."""
    server = make_server(501)
    server.httpd.mode = "version_drift"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "version-drift"
    server.close()


@pytest.mark.asyncio
async def test_snapshot_drift_fails_the_whole_query() -> None:
    """A page that does not echo the approved batch is rejected."""
    server = make_server(501)
    server.httpd.mode = "snapshot_drift"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "snapshot-basis-changed"
    server.close()


@pytest.mark.asyncio
async def test_row_budget_exhaustion_fails_the_whole_query() -> None:
    """Reading past the request's cumulative row budget refuses further reads."""
    server = make_server(501)
    context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=60.0, max_total_rows=5))
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "budget-exhausted"
    server.close()


@pytest.mark.asyncio
async def test_executor_row_ceiling_fails_the_whole_query() -> None:
    """A rowset larger than the executor's full-rowset ceiling fails the query."""
    server = make_server(501)
    executor = make_executor(server, make_context(server.endpoint), max_full_rows=500)
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "resource-limit"
    server.close()


@pytest.mark.asyncio
async def test_spent_wall_clock_budget_refuses_before_any_read() -> None:
    """A request budget already out of time refuses without any business read."""
    server = make_server(501)
    context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=0.0))
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "budget-exhausted"
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_executions_share_the_request_budget() -> None:
    """Two executions of one request spend one cumulative row budget."""
    server = make_server(501)
    context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=60.0, max_total_rows=600))
    executor = make_executor(server, context)
    first = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert first.row_count == 501
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "budget-exhausted"
    assert context.budget.rows_read == 1001
    server.close()


@pytest.mark.asyncio
async def test_failed_read_leaves_no_partial_result() -> None:
    """A mid-read failure raises; a follow-up execution still works within budget."""
    server = make_server(501)
    server.httpd.mode = "duplicate_page"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed):
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    server.httpd.mode = "normal"
    server.httpd.fault_from_page = 100
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == 501
    server.close()


@pytest.mark.asyncio
async def test_aggregate_reads_the_same_paged_rowset() -> None:
    """The aggregation question reads the identical pages as the detail read."""
    server = make_server(501)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == 2
    assert result.rows == [
        {GROUP_COLUMN: "A", "material_count": 500},
        {GROUP_COLUMN: "B", "material_count": 1},
    ]
    assert set(DETAIL_COLUMNS).isdisjoint(set(result.columns))
    server.close()


@pytest.mark.asyncio
async def test_concurrent_executions_read_independent_pages() -> None:
    """Two executors over one server each complete their own paged read."""
    server = make_server(501)
    first = make_executor(server, make_context(server.endpoint))
    second = make_executor(server, make_context(server.endpoint))
    results = await asyncio.gather(
        first.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
        second.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
    )
    assert all(result.row_count == 501 for result in results)
    server.close()
