# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 2.2 — the whole-plan read over one approved snapshot contract.

VS-SDM-014 — every approved plan is ONE whole-plan SQL submission to the formal
SQL path on the approved origin: no session, no page reader, zero GET rowset
reads. The submission carries the approved facts the service must echo back —
the participant code, published version and snapshot basis — and the final
row ceiling (``max_rows + 1``) as the N+1 evidence. The response envelope
(``columns``, ``columnTypes``, ``rows``, ``hasMore``, ``participants``) is
verified whole: a row boundary that disagrees with ``hasMore``, a row shape
that does not match the declared columns, a type map that does not cover the
columns, a participant echo that names another version or snapshot, or a
service fault fails the whole query — no partial result is ever delivered.

The historical paging scenarios (same Hub value across the 500/501 boundary,
a repeated full order key on page 2, a page echo naming another page, a
mistyped page-2 value, a page-2 502) are rewritten to their 014 counterparts:
the service computes over the complete authorized input and the executor
verifies the one envelope it gets back. The 0/1/500/501/1000 row boundary
matrix runs here as one submission each with ``hasMore`` consistent with the
ceiling.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector on sys.path before sdm_connector imports.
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
from vs_sdm_05_harness import DETAIL_TYPES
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
SNAPSHOT = "batch-2026-12-26"


def make_versions(tmp_path: Path, endpoint: str) -> VersionManifest:
    """A version manifest recording the named-code entry."""
    from vs_sdm_07_harness import build_named_entry

    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(build_named_entry(endpoint))
    return versions


def named_participants() -> list[dict[str, str]]:
    """The participant echo the named-code sample's envelope must carry back."""
    return [{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": SNAPSHOT}]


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


def respond_detail(service: SqlFixtureService, rows: list[dict[str, Any]], *, has_more: bool = False) -> None:
    """Answer the detail submission with ``rows`` and the named-code participant echo."""
    service.respond_default(
        200,
        sql_envelope(DETAIL_COLUMNS, rows, types=DETAIL_TYPES, has_more=has_more, participants=named_participants()),
    )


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
        assert submissions[0]["body"]["participants"] == named_participants()
        assert server.business_requests() == []  # the rowset path is never read
        assert service.requests[0]["maxRows"] == 1001  # the ceiling is max_rows + 1
        server.close()


class TestResultBoundary:
    """The 0/1/500/501/1000 row matrix: one submission each, hasMore consistent with the ceiling."""

    @pytest.mark.parametrize("row_count", (0, 1, 500, 501, 1000))
    async def test_each_boundary_is_one_submission_with_a_consistent_end_flag(
        self, tmp_path: Path, row_count: int
    ) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(row_count)), has_more=False)
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == row_count
        assert result.truncated is False
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    @pytest.mark.parametrize("row_count", (1001, 1500))
    async def test_more_rows_than_the_ceiling_arrive_as_exactly_max_rows_and_truncate(
        self, tmp_path: Path, row_count: int
    ) -> None:
        """hasMore True is only trusted when exactly the ceiling's rows came back."""
        server = ContractRecordingServer()
        service = attach_service(server)
        rows = canned_detail(build_rowset(row_count))
        respond_detail(service, rows[:1001], has_more=True)
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 1000  # the final row limit lands on the delivered result
        assert result.truncated is True
        assert len(server.sql_requests()) == 1  # no second submission for the rest
        assert server.business_requests() == []
        server.close()

    async def test_an_open_ended_flag_with_the_wrong_row_count_fails_the_whole_query(self, tmp_path: Path) -> None:
        """hasMore True with fewer than the ceiling's rows cannot prove truncation."""
        server = ContractRecordingServer()
        service = attach_service(server)
        respond_detail(service, canned_detail(build_rowset(1)), has_more=True)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-end"
        assert len(server.sql_requests()) == 1  # no retry, no replay on another path
        assert server.business_requests() == []
        server.close()

    async def test_a_closed_flag_with_more_rows_than_the_ceiling_fails_the_whole_query(self, tmp_path: Path) -> None:
        """hasMore False with more than the ceiling's rows is a service cap the executor cannot trust."""
        server = ContractRecordingServer()
        service = attach_service(server)
        # 1001 rows with hasMore False is the valid N+1 shape; 1002 exceeds the ceiling
        respond_detail(service, canned_detail(build_rowset(1002)), has_more=False)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-end"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    async def test_a_missing_end_flag_fails_the_whole_query(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        payload = sql_envelope(DETAIL_COLUMNS, canned_detail(build_rowset(1)), types=DETAIL_TYPES)
        payload.pop("hasMore")
        service.respond_default(200, payload)
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-end"
        assert server.business_requests() == []
        server.close()


class TestRowShapeAnomaly:
    """A result row that does not match the declared columns fails whole (014: 真实响应与声明不一致)."""

    @pytest.mark.parametrize(
        "rows",
        [
            [{"materials_name": "x", "copy_cnt": 2}],  # a missing column
            [{"materials_name": "x", "copy_cnt": 2, "material_necessity": True, "extra": 1}],  # an extra column
            ["not-a-row"],  # not an object
        ],
    )
    async def test_a_row_shape_mismatch_fails_the_whole_query(self, tmp_path: Path, rows: list[dict[str, Any]]) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        service.respond_default(
            200, sql_envelope(DETAIL_COLUMNS, rows, types=DETAIL_TYPES, participants=named_participants())
        )
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-rows"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()

    async def test_a_type_map_not_covering_the_columns_fails_the_whole_query(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        service.respond_default(
            200,
            sql_envelope(
                DETAIL_COLUMNS,
                canned_detail(build_rowset(1)),
                types={"materials_name": "Utf8", "copy_cnt": "Int64"},  # material_necessity undeclared
                participants=named_participants(),
            ),
        )
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-types"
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
        rows = [{column: "x" for column in columns if column}]
        service.respond_default(
            200,
            {
                "columns": list(columns),
                "columnTypes": {column: "Utf8" for column in columns if column},
                "rows": rows,
                "hasMore": False,
                "participants": named_participants(),
            },
        )
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-columns"
        assert len(server.sql_requests()) == 1
        assert server.business_requests() == []
        server.close()


class TestParticipantEchoDrift:
    """A result computed over another participant contract is discarded whole."""

    @pytest.mark.parametrize(
        "echo",
        [
            [{"code": NAMED_CODE, "publishedVersion": "v2", "snapshot": SNAPSHOT}],  # another version
            [{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-other"}],  # another snapshot
            [{"code": "S00017H", "publishedVersion": "v3", "snapshot": SNAPSHOT}],  # the view id, not the code
            [],  # no echo at all
        ],
    )
    async def test_a_drifted_echo_fails_the_whole_query(self, tmp_path: Path, echo: list[dict[str, str]]) -> None:
        server = ContractRecordingServer()
        service = attach_service(server)
        service.respond_default(
            200, sql_envelope(DETAIL_COLUMNS, canned_detail(build_rowset(1)), types=DETAIL_TYPES, participants=echo)
        )
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "version-drift"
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
        assert set(DETAIL_COLUMNS) == set(result.column_types)
        assert result.engine == "sdm"
        submissions = server.sql_requests()
        assert len(submissions) == 1
        submission = submissions[0]
        assert submission["path"] == SQL_PATH
        assert submission["authorization"] == f"Bearer {QUERY_VALUE}" and submission["api_key"] == ""
        body = submission["body"]
        assert body["participants"] == named_participants()
        assert body["maxRows"] == 1001
        # the submitted statement addresses the model by its published code
        # (the catalog-qualified logical table is stripped), in the PG dialect
        statement = body["statement"]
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
        statement = server.sql_requests()[0]["body"]["statement"]
        assert "ORDER BY copy_cnt DESC NULLS LAST" in statement
        assert "sdm_gz" not in statement
        server.close()
