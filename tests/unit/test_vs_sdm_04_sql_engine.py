# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 2.1 — Arrow conversion and the isolated DataFusion session.

The authorized rowset converts to Arrow under the manifest's declared types
(strict per-value checks, nulls preserved, the ``page_format`` DATE quirk
parsed from its JSON string and rendered back). The approved plan then runs in
a request-level session over the full rowset — type, null, filter, count,
order and cap semantics must match a reference computation over the same 501
rows, including the three-column detail multiset, A=500/B=1 and the
independent NULL grouping.
"""

from __future__ import annotations

import pytest

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    AGGREGATE_SQL,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    SRC,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
)
from sdm_connector.query_executor import SdmExecutionFailed
from sdm_connector.sql_engine import EngineResult, LocalSqlEngine

pytestmark = pytest.mark.unit

ENGINE_SCHEMA = [
    ("id", "BIGINT"),
    ("materials_name", "VARCHAR"),
    ("materials_type", "VARCHAR"),
    ("material_necessity", "BOOLEAN"),
    ("copy_cnt", "BIGINT"),
    ("warehouse_code", "VARCHAR"),
    ("page_format", "DATE"),
    ("remark", "VARCHAR"),
]


def run_engine(rows: list[dict], statement: str, *, limit_rows: int = 1000) -> EngineResult:
    """Register ``rows`` in a fresh engine and run ``statement``."""
    engine = LocalSqlEngine()
    try:
        engine.register("item_material_requirement", ENGINE_SCHEMA, rows)
        return engine.execute(statement, limit_rows=limit_rows)
    finally:
        engine.close()


@pytest.mark.asyncio
async def test_strict_type_checks_fail_the_query() -> None:
    """Values outside their declared type fail the whole query."""
    rows = build_rowset(3)
    with pytest.raises(SdmExecutionFailed) as failed:
        run_engine([dict(row, copy_cnt="2") for row in rows], "SELECT id FROM item_material_requirement")
    assert failed.value.reason == "query-types"
    with pytest.raises(SdmExecutionFailed) as failed:
        run_engine([dict(row, page_format="not-a-date") for row in rows], "SELECT id FROM item_material_requirement")
    assert failed.value.reason == "query-types"
    with pytest.raises(SdmExecutionFailed) as failed:
        run_engine([dict(row, material_necessity=1) for row in rows], "SELECT id FROM item_material_requirement")
    assert failed.value.reason == "query-types"
    with pytest.raises(SdmExecutionFailed) as failed:
        engine = LocalSqlEngine()
        try:
            engine.register("item_material_requirement", [("id", "FLOAT")], rows)
        finally:
            engine.close()
    assert failed.value.reason == "undeclared-type"


@pytest.mark.asyncio
async def test_rowset_drift_refuses() -> None:
    """A rowset missing a declared schema column refuses registration."""
    rows = [{key: value for key, value in row.items() if key != "copy_cnt"} for row in build_rowset(2)]
    with pytest.raises(SdmExecutionFailed) as failed:
        run_engine(rows, "SELECT id FROM item_material_requirement")
    assert failed.value.reason == "rowset-drift"


@pytest.mark.asyncio
async def test_nulls_and_types_round_trip() -> None:
    """Nulls stay null; each declared type maps to its engine type name."""
    rows = build_rowset(6)  # row 5 carries warehouse_code=None
    result = run_engine(
        rows,
        "SELECT id, materials_name, material_necessity, copy_cnt, warehouse_code, page_format "
        "FROM item_material_requirement ORDER BY id",
    )
    assert result.column_types == {
        "id": "bigint",
        "materials_name": "varchar",
        "material_necessity": "boolean",
        "copy_cnt": "bigint",
        "warehouse_code": "varchar",
        "page_format": "date",
    }
    assert result.rows[4]["warehouse_code"] is None
    assert result.rows[0]["material_necessity"] is True
    # page_format: declared DATE, delivered as a JSON string, rendered back as ISO
    assert result.rows[0]["page_format"] == "2026-01-15"
    assert result.rows[0]["id"] == 1


@pytest.mark.asyncio
async def test_filters_counts_and_orders_match_reference() -> None:
    """Filter, count and order semantics match a direct reference over the rows."""
    rows = build_rowset(501)
    filtered = run_engine(rows, "SELECT id FROM item_material_requirement WHERE copy_cnt = 2 ORDER BY id")
    assert len(filtered.rows) == 501
    type_b = run_engine(rows, "SELECT id FROM item_material_requirement WHERE materials_type = 'B'")
    assert type_b.rows == [{"id": 501}]
    counted = run_engine(rows, "SELECT COUNT(*) AS total, SUM(copy_cnt) AS copies FROM item_material_requirement")
    assert counted.rows == [{"total": 501, "copies": 1002}]
    ordered = run_engine(
        rows,
        "SELECT materials_type, COUNT(*) AS material_count FROM item_material_requirement "
        "GROUP BY materials_type ORDER BY material_count DESC, materials_type",
    )
    assert ordered.rows == [
        {GROUP_COLUMN: "A", "material_count": 500},
        {GROUP_COLUMN: "B", "material_count": 1},
    ]


@pytest.mark.asyncio
async def test_null_group_is_independent() -> None:
    """NULL values form their own group instead of being merged or dropped."""
    rows = build_rowset(501)
    result = run_engine(
        rows,
        "SELECT warehouse_code, COUNT(*) AS warehouses FROM item_material_requirement "
        "GROUP BY warehouse_code ORDER BY warehouses DESC",
    )
    assert result.rows == [
        {"warehouse_code": "WH01", "warehouses": 401},
        {"warehouse_code": None, "warehouses": 100},
    ]


@pytest.mark.asyncio
async def test_detail_multiset_matches_reference_exactly() -> None:
    """The 501-row three-column detail is a multiset, not a deduped set."""
    rows = build_rowset(501)
    result = run_engine(
        rows, "SELECT materials_name, copy_cnt, material_necessity FROM item_material_requirement ORDER BY id"
    )
    expected = sorted((row["materials_name"], row["copy_cnt"], row["material_necessity"]) for row in rows)
    actual = sorted((row["materials_name"], row["copy_cnt"], row["material_necessity"]) for row in result.rows)
    assert actual == expected
    assert len(result.rows) == 501
    assert sum(1 for row in result.rows if row["materials_name"] == "材料-0010") == 2


@pytest.mark.asyncio
async def test_row_cap_does_not_reduce_aggregate_input() -> None:
    """The row cap applies to statement output only, so aggregates stay full."""
    rows = build_rowset(501)
    result = run_engine(
        rows,
        "SELECT materials_type, COUNT(*) AS material_count FROM item_material_requirement "
        "GROUP BY materials_type ORDER BY material_count DESC, materials_type",
        limit_rows=2,
    )
    assert result.rows[0]["material_count"] == 500
    assert result.rows[1]["material_count"] == 1


@pytest.mark.asyncio
async def test_page_format_and_json_payload_through_the_executor() -> None:
    """DATE and JSON-string payload columns survive the full execution path."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    context = make_context(server.endpoint, authorized=("id", "materials_id", "page_format", "remark"))
    executor = make_executor(server, context)
    result = await executor.execute(
        "SELECT id, page_format, remark FROM sdm_gz.item_material_requirement WHERE id = 99",
        namespace=NS,
        data_source_id=SRC,
        max_rows=1000,
        timeout_seconds=30,
    )
    assert result.rows == [{"id": 99, "page_format": "2026-01-15", "remark": '{"note": "payload"}'}]
    assert result.column_types["page_format"] == "date"
    server.close()


@pytest.mark.asyncio
async def test_parameterized_filter_through_the_executor() -> None:
    """Bound parameters filter to exactly one row over the paged rowset."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(
        "SELECT id, materials_name FROM sdm_gz.item_material_requirement WHERE id = :id",
        namespace=NS,
        data_source_id=SRC,
        params={"id": 42},
        max_rows=1000,
        timeout_seconds=30,
    )
    assert result.rows == [{"id": 42, "materials_name": "材料-0042"}]
    server.close()


@pytest.mark.asyncio
async def test_type_anomaly_page_fails_the_whole_query() -> None:
    """A page carrying a mistyped value fails the execution with query-types."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    server.httpd.mode = "type_anomaly"
    server.httpd.fault_from_page = 2
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert failed.value.reason == "query-types"
    server.close()


@pytest.mark.asyncio
async def test_final_truncation_flag_and_cap() -> None:
    """truncated reports the cap overflow; the cap keeps the first rows in order."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    executor = make_executor(server, make_context(server.endpoint))
    capped = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1, timeout_seconds=30)
    assert capped.row_count == 1
    assert capped.truncated is True
    assert capped.rows[0]["materials_name"] == "材料-0001"
    full = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert full.row_count == 501
    assert full.truncated is False
    assert set(DETAIL_COLUMNS) == set(full.column_types)
    assert full.rows[10] == {"materials_name": "材料-0010", "copy_cnt": 2, "material_necessity": True}
    server.close()


@pytest.mark.asyncio
async def test_empty_rowset_still_typed_and_aggregatable() -> None:
    """An empty authorized rowset yields typed empty results and a zero count."""
    server = QueryFixtureServer()
    server.httpd.rows = []
    executor = make_executor(server, make_context(server.endpoint))
    detail = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert detail.row_count == 0
    assert detail.truncated is False
    assert set(detail.columns) == set(DETAIL_COLUMNS)
    counted = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert counted.row_count == 0  # GROUP BY over an empty rowset yields no groups
    server.close()


@pytest.mark.asyncio
async def test_first_page_count_is_not_the_answer() -> None:
    """The aggregate reads past the first page: B=1 lives only on page 2."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    by_type = {row[GROUP_COLUMN]: row["material_count"] for row in result.rows}
    assert by_type == {"A": 500, "B": 1}
    detail = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert detail.row_count == 501  # not the first screen's 500, and not copy-summed 1002
    server.close()
