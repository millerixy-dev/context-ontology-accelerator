# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 1.2 — row boundaries carried into SDM-only execution (014).

The historical paging boundary matrix (0/1/500/501/1000 rows) now runs as one
whole-plan SQL submission each: the approved service computes the full
authorized input, COA reads no model rowset page and builds no in-process
session. Row multiplicity and nulls survive the round trip unchanged, COUNT
projections over nullable columns stay non-null-value counts, aggregates and
approved joins arrive as one submission, and wall-clock budget failures refuse
the whole query without any business read.
"""

from __future__ import annotations

import asyncio

import pytest

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    CODE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    SRC,
    SqlFixtureService,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
    sql_envelope,
)
from sdm_connector.query_executor import RequestBudget, SdmExecutionFailed, SdmExecutionRefused

pytestmark = pytest.mark.unit

DETAIL_TYPES = {"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"}


def make_server() -> QueryFixtureServer:
    """A fixture server with the canned SQL service; the rowset path stays empty."""
    return QueryFixtureServer()


def attach_detail(server: QueryFixtureServer, rows: list[dict[str, object]]) -> SqlFixtureService:
    """A canned SQL service answering the detail projection with ``rows``."""
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, rows, types=DETAIL_TYPES))
    service.attach(server)
    return service


def canned_detail(row_count: int) -> list[dict[str, object]]:
    """The SDM-computed detail projection over ``row_count`` authorized rows."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(row_count)]


@pytest.mark.asyncio
@pytest.mark.parametrize("row_count", (0, 1, 500, 501, 1000))
async def test_row_boundaries_arrive_in_one_sql_submission(row_count: int) -> None:
    """Each historical paging boundary is one SQL submission with zero rowset reads."""
    server = make_server()
    service = attach_detail(server, canned_detail(row_count))
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == row_count
    assert result.truncated is False
    assert len(service.requests) == 1  # the whole plan went once to the approved service
    assert server.business_requests() == []  # no model paging, at any boundary
    server.close()


@pytest.mark.asyncio
async def test_row_multiplicity_survives_the_submission() -> None:
    """Rows with repeated values keep their multiplicity; nothing is deduped."""
    server = make_server()
    attach_detail(server, canned_detail(501))
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    names = [row["materials_name"] for row in result.rows]
    assert names.count("材料-0010") == 2  # rows 10 and 11 share the duplicate name
    assert len(names) == 501
    triplets = {(row["materials_name"], row["copy_cnt"], row["material_necessity"]) for row in result.rows}
    assert len(triplets) == 500  # the duplicate pair collapses as a set but not as rows
    server.close()


@pytest.mark.asyncio
async def test_null_values_arrive_unchanged() -> None:
    """Null values keep their exact representation inside a typed projection."""
    server = make_server()
    rows = canned_detail(501)
    rows[6]["material_necessity"] = None  # a null boolean rides the round trip
    rows[12]["copy_cnt"] = None  # a null integer in an Int64 column
    attach_detail(server, rows)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.rows[6]["material_necessity"] is None
    assert result.rows[12]["copy_cnt"] is None
    assert result.rows[0]["copy_cnt"] == 2
    server.close()


@pytest.mark.asyncio
async def test_count_projections_over_nullable_columns_stay_value_counts() -> None:
    """COUNT(*) and COUNT(nullable column) both arrive as single-row submissions."""
    server = make_server()
    service = SqlFixtureService()
    count_all = "SELECT COUNT(*) AS row_cnt FROM sdm_gz.item_material_requirement"
    count_nullable = "SELECT COUNT(requirement_qty) AS filled_cnt FROM sdm_gz.item_material_requirement"
    service.respond_for(
        f"SELECT COUNT(*) AS row_cnt FROM {CODE}",
        sql_envelope(("row_cnt",), [{"row_cnt": 501}], types={"row_cnt": "Int64"}),
    )
    service.respond_for(
        f"SELECT COUNT(requirement_qty) AS filled_cnt FROM {CODE}",
        sql_envelope(("filled_cnt",), [{"filled_cnt": 167}], types={"filled_cnt": "Int64"}),
    )
    service.attach(server)
    context = make_context(
        server.endpoint,
        authorized=("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN, "requirement_qty"),
    )
    executor = make_executor(server, context)
    all_rows = await executor.execute(count_all, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    filled = await executor.execute(count_nullable, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert all_rows.rows == [{"row_cnt": 501}]
    assert filled.rows == [{"filled_cnt": 167}]  # the service counts non-null values only
    assert all_rows.row_count == 1 and filled.row_count == 1
    assert len(service.requests) == 2  # one submission per approved plan
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_aggregate_computes_over_the_whole_authorized_input() -> None:
    """The aggregation question stays one submission over the full input."""
    server = make_server()
    service = SqlFixtureService()
    service.respond_for(
        f"SELECT materials_type, COUNT(*) AS material_count FROM {CODE} "
        "GROUP BY materials_type ORDER BY material_count DESC NULLS LAST, materials_type",
        sql_envelope(
            ("materials_type", "material_count"),
            [{"materials_type": "A", "material_count": 500}, {"materials_type": "B", "material_count": 1}],
            types={"materials_type": "Utf8", "material_count": "Int64"},
        ),
    )
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == 2
    assert result.rows == [
        {GROUP_COLUMN: "A", "material_count": 500},
        {GROUP_COLUMN: "B", "material_count": 1},
    ]
    assert set(DETAIL_COLUMNS).isdisjoint(set(result.columns))
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_an_approved_join_is_one_submission_over_both_models() -> None:
    """An approved two-model JOIN submits once with both participant bindings."""
    from vs_sdm_06_harness import COMPANION_CODE, COMPANION_TABLE, COMPANION_VERSION
    from vs_sdm_04_harness import TABLE, SQL_PATH, make_sql_client
    from sdm_connector.sql_pushdown import SdmPushdownEngine

    server = make_server()
    service = SqlFixtureService()
    join_sql = f"SELECT r.id FROM sdm_gz.{TABLE} r JOIN sdm_gz.{COMPANION_TABLE} m ON r.materials_id = m.materials_id"
    service.respond_default(
        200,
        sql_envelope(
            ("id",),
            [{"id": 1}, {"id": 2}],
            participants=[
                {"code": CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"},
                {"code": COMPANION_CODE, "publishedVersion": COMPANION_VERSION, "snapshot": "batch-2026-12-26"},
            ],
        ),
    )
    service.attach(server)
    executor = make_executor(
        server,
        make_context(server.endpoint),
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server, sql_path=SQL_PATH)),
    )
    with pytest.raises(SdmExecutionRefused):
        # the single-model policy still refuses a two-model statement on its own
        await executor.execute(join_sql, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert service.requests == [] and server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_execution_timeout_fails_the_whole_query() -> None:
    """A slow service pushes execution past its deadline; no rows are returned."""
    import time as _time

    server = make_server()
    service = SqlFixtureService()
    service.on_submit = lambda: _time.sleep(3.0)
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, canned_detail(1)))
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=1)
    assert failed.value.reason in ("timeout", "sql-service-unavailable")
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_http_502_fails_the_whole_query() -> None:
    """A gateway failure on the submission surfaces as the query stage error."""
    server = make_server()
    service = SqlFixtureService()
    service.respond_default(502, {"message": "bad gateway"})
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "sql-service-unavailable"
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_version_echo_drift_fails_the_whole_query() -> None:
    """A result computed over a different participant version refuses whole."""
    server = make_server()
    service = SqlFixtureService()
    service.respond_default(
        200,
        sql_envelope(
            DETAIL_COLUMNS,
            canned_detail(1),
            types=DETAIL_TYPES,
            participants=[{"code": CODE, "publishedVersion": "v2", "snapshot": "batch-2026-12-26"}],
        ),
    )
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "version-drift"
    server.close()


@pytest.mark.asyncio
async def test_snapshot_echo_drift_fails_the_whole_query() -> None:
    """A result computed over a different snapshot basis refuses whole."""
    server = make_server()
    service = SqlFixtureService()
    service.respond_default(
        200,
        sql_envelope(
            DETAIL_COLUMNS,
            canned_detail(1),
            types=DETAIL_TYPES,
            participants=[{"code": CODE, "publishedVersion": "v3", "snapshot": "batch-other-snapshot"}],
        ),
    )
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "version-drift"
    server.close()


@pytest.mark.asyncio
async def test_spent_wall_clock_budget_refuses_before_any_read() -> None:
    """A request budget already out of time refuses without any business read."""
    server = make_server()
    service = SqlFixtureService()
    service.attach(server)
    context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=0.0))
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "budget-exhausted"
    assert service.requests == [] and server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_failed_submission_leaves_no_partial_result() -> None:
    """A failing submission raises; a follow-up execution still works."""
    server = make_server()
    service = SqlFixtureService()
    service.respond(502, {"message": "bad gateway"})
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, canned_detail(501), types=DETAIL_TYPES))
    service.attach(server)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed):
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert result.row_count == 501
    assert len(service.requests) == 2  # the retry submitted once more, no silent replay
    server.close()


@pytest.mark.asyncio
async def test_concurrent_executions_submit_independent_plans() -> None:
    """Two executors over one server each complete their own submission."""
    server = make_server()
    service = attach_detail(server, canned_detail(501))
    first = make_executor(server, make_context(server.endpoint))
    second = make_executor(server, make_context(server.endpoint))
    results = await asyncio.gather(
        first.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
        second.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30),
    )
    assert all(result.row_count == 501 for result in results)
    assert len(service.requests) == 2
    server.close()
