# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 2.2 — the whole-plan read over one approved snapshot contract.

VS-SDM-014 — every approved plan is ONE whole-plan SQL submission to the formal
SQL path on the approved origin: no session, no page reader, zero GET rowset
reads. The submission body is the single ``sql`` key carrying the approved
statement addressed by the published code. The real response envelope
(``columns``, array ``rows``, ``row_count``, ``sql``, ``semantic_sql``,
``mode``) has no ``columnTypes``, no ``hasMore`` and no participant echo:
types are cited from the approval-frozen manifest where declared, derived
columns deliver no claimed type, and a stale echo-shaped field is inert. The
boundary is fail-closed — a ``row_count`` landing exactly on the service's
hard cap (500), the plan's delivery ceiling or the statement's own LIMIT
cannot prove completeness and refuses the whole query; more rows than the
ceiling pass through and the executor caps them, marking the result truncated.

The historical paging scenarios (same Hub value across the 500/501 boundary,
a repeated full order key on page 2, a page echo naming another page, a
mistyped page-2 value, a page-2 502) are rewritten to their 014 counterparts:
the service computes over the complete authorized input and the executor
verifies the one envelope it gets back. The row boundary matrix runs here as
one submission each — decidable counts complete, undecidable counts refuse.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/shared/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    QUERY_VALUE,
    SRC,
    SQL_PATH,
    SqlFixtureService,
    build_rowset,
    make_context,
    sql_envelope,
)
from vs_sdm_07_harness import (
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    ContractRecordingServer,
    make_named_executor,
)
from sdm_connector.query_executor import RequestBudget, SdmExecutionFailed
from sdm_connector.version_manifest import VersionManifest

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
CONSOLE_PROTOCOL_PATH = f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"


def make_versions(tmp_path: Path, endpoint: str) -> VersionManifest:
    """A version manifest recording the named-code entry."""
    from vs_sdm_07_harness import build_named_entry

    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(build_named_entry(endpoint))
    return versions


def canned_detail(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SDM-computed detail projection over the authorized input."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in rows]


def make_executor(server: ContractRecordingServer, tmp_path: Path) -> Any:
    """The real executor over the named-code contract and this server's SQL service."""
    context = make_context(
        server.endpoint,
        authorized=DETAIL_GRANT,
        scope=DETAIL_GRANT,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    return make_named_executor(server, context, versions=make_versions(tmp_path, server.endpoint))


def attach_service(server: ContractRecordingServer) -> SqlFixtureService:
    """A canned SQL service on the formal path; the rowset GET path stays unanswered."""
    service = SqlFixtureService()
    server.attach_sql_service(service.handle)
    return service


def respond_detail(service: SqlFixtureService, rows: list[dict[str, Any]]) -> None:
    """Answer the detail submission with ``rows`` in the real envelope shape."""
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, rows))


class TestSameHubAcrossTheBoundary:
    """The 500/501 boundary pair keeps both rows and their order in one submission."""

    async def test_the_shared_hub_value_keeps_both_rows_in_order(self, tmp_path: Path) -> None:
        rows = build_rowset(501, duplicate_pair=(500, 501))
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(rows))
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        names = [row["materials_name"] for row in result.rows]
        assert names.count("材料-0500") == 2  # rows 500 and 501 share the Hub value
        assert names[499:] == ["材料-0500", "材料-0500"]  # the shared pair survives whole-plan computing
        submissions = server.sql_requests()
        assert len(submissions) == 1  # one whole-plan submission, no page walk
        assert submissions[0]["path"] == SQL_PATH
        assert set(submissions[0]["body"]) == {"sql"}  # the real contract carries the statement alone
        assert server.business_requests() == []  # the rowset path is never read
        server.close()


class TestResultBoundary:
    """The row matrix: one submission each — decidable counts complete, undecidable refuse."""

    @pytest.mark.parametrize("row_count", (0, 1, 501, 999))
    async def test_each_decidable_boundary_is_one_complete_submission(self, tmp_path: Path, row_count: int) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(row_count)))
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == row_count
        assert result.truncated is False
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    @pytest.mark.parametrize("row_count", (500, 1000))
    async def test_undecidable_row_boundaries_refuse_instead_of_guessing(self, tmp_path: Path, row_count: int) -> None:
        """A count landing exactly on the service cap (500) or the plan ceiling (1000)
        cannot prove completeness without an end flag — the whole result refuses."""
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(row_count)))
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-end"
        assert len(server.sql_requests()) == 1  # no retry, no replay on another path
        assert server.business_requests() == []
        server.close()

    @pytest.mark.parametrize("row_count", (1001, 1500))
    async def test_more_rows_than_the_ceiling_arrive_as_exactly_max_rows_and_truncate(
        self, tmp_path: Path, row_count: int
    ) -> None:
        """More rows than the plan ceiling prove truncation: the executor caps and marks it."""
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(row_count)))
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 1000  # the final row limit lands on the delivered result
        assert result.truncated is True
        assert len(server.sql_requests()) == 1  # no second submission for the rest
        assert server.business_requests() == []
        server.close()


class TestRowShapeAnomaly:
    """A result row that does not match the declared columns fails whole (014: 真实响应与声明不一致)."""

    @pytest.mark.parametrize(
        "rows",
        [
            [["材料-0001", 2]],  # a short row
            [["材料-0001", 2, True, 1]],  # a wide row
            ["not-a-row"],  # not an array
        ],
    )
    async def test_a_row_shape_mismatch_fails_the_whole_query(self, tmp_path: Path, rows: list[Any]) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        payload = sql_envelope(DETAIL_COLUMNS, [])
        payload["rows"] = rows
        payload["row_count"] = len(rows)
        service.respond_default(200, payload)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-rows"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    async def test_a_row_count_disagreeing_with_the_rows_fails_the_whole_query(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        payload = sql_envelope(DETAIL_COLUMNS, canned_detail(build_rowset(1)))
        payload["row_count"] = 5
        service.respond_default(200, payload)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-rows"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    @pytest.mark.parametrize(
        "columns",
        [
            (),  # no columns at all
            ("materials_name", "materials_name"),  # a duplicate column name
            ("materials_name", ""),  # a blank column name
        ],
    )
    async def test_an_unusable_column_list_fails_the_whole_query(
        self, tmp_path: Path, columns: tuple[str, ...]
    ) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        payload = sql_envelope(DETAIL_COLUMNS, [])
        payload["columns"] = list(columns)
        service.respond_default(200, payload)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-columns"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()


class TestUnknownEchoFields:
    """The real contract has no participant echo: a stale echo-shaped field is inert."""

    async def test_a_stale_echo_field_carries_no_verification_weight(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        payload = sql_envelope(DETAIL_COLUMNS, canned_detail(build_rowset(1)))
        payload["participants"] = [{"code": NAMED_CODE, "publishedVersion": "v2", "snapshot": "batch-other"}]
        service.respond_default(200, payload)
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 1
        assert result.truncated is False
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()


class TestServiceFault:
    """A service fault on the one submission surfaces as the controlled failure; nothing is delivered."""

    async def test_a_502_on_the_submission_fails_without_a_retry(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        service.respond_default(502, {"message": "injected fault"})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-service-unavailable"
        assert len(server.sql_requests()) == 1  # no third page, no replay
        assert server.business_requests() == []
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        server.close()

    async def test_a_401_on_the_submission_is_a_refusal_not_a_retry(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        service.respond_default(401, {"message": "injected fault"})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-service-refused"
        assert QUERY_VALUE not in str(failed.value)
        assert len(server.sql_requests()) == 1  # the same identity is never re-tried
        assert server.business_requests() == []
        server.close()

    async def test_a_rowset_fault_never_reaches_the_execution(self, tmp_path: Path) -> None:
        """The legacy rowset path is faulted; the SQL-only execution never touches it."""
        server = ContractRecordingServer(fault_statuses={NAMED_QUERY_PATH: 502})
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(501)))
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        assert server.business_requests() == []
        assert len(server.sql_requests()) == 1
        server.close()


class TestEnvelopeConventions:
    """A healthy submission pins the whole approved-request envelope."""

    async def test_the_submission_carries_the_approved_facts(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(501)))
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        assert result.truncated is False
        assert set(DETAIL_COLUMNS) == set(result.column_types)  # declared columns cite the manifest types
        assert result.engine == "sdm"
        submissions = server.sql_requests()
        assert len(submissions) == 1
        submission = submissions[0]
        assert submission["path"] == SQL_PATH
        assert submission["authorization"] == f"Bearer {QUERY_VALUE}" and submission["api_key"] == ""
        body = submission["body"]
        assert set(body) == {"sql"}  # the real contract carries the statement alone
        # the submitted statement addresses the model by its published code
        # (the catalog-qualified logical table is stripped), in the PG dialect
        statement = body["sql"]
        assert f"FROM {NAMED_CODE}" in statement and "sdm_gz" not in statement
        assert statement.rstrip().endswith("ORDER BY id")
        assert all(column in statement for column in DETAIL_COLUMNS)
        assert server.business_requests() == []
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        assert len(service.requests) == 1
        server.close()

    async def test_the_statement_ordering_renders_in_the_pg_dialect(self, tmp_path: Path) -> None:
        """A DESC ordering acquires the explicit NULLS LAST the service contract expects."""
        from vs_sdm_04_harness import TABLE

        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(1)))
        executor = make_executor(server, tmp_path)
        sql = f"SELECT materials_name, copy_cnt, material_necessity FROM sdm_gz.{TABLE} ORDER BY copy_cnt DESC"
        await executor.execute(sql, namespace=NS, data_source_id=SRC, max_rows=1000)
        statement = server.sql_requests()[0]["body"]["sql"]
        assert "ORDER BY copy_cnt DESC NULLS LAST" in statement
        assert "sdm_gz" not in statement
        server.close()
