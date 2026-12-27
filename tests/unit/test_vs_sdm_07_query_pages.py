# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 2.2 — the paged read over one approved snapshot contract.

Every page read carries the approved facts — the approved query path, the
approved snapshot basis, the approved composite sort tuple and the approved
page ceiling — and the reader answers in the published envelope: version,
checksum, batch, page, pageSize and the page's rows. The read walks the same
approved snapshot until a short page proves its end (the published
``page-returned-rows`` semantics); rows that share a Hub value but differ in
the next key column stay in place across the page boundary. Any break — a
repeated full order key, a page echo that names another page, a mistyped
column value, a service fault — cancels the remaining pages and fails the
whole query, so no partial result is ever delivered. The 0/1/500/501/1000-row
page-end matrix and the aggregate path are covered by the 04 pagination
suite; this file pins the named-code contract's behavior at the boundary.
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
    SRC,
    build_rowset,
    make_context,
)
from vs_sdm_07_harness import (
    NAMED_CHECKSUM,
    NAMED_QUERY_PATH,
    NAMED_SORT,
    NAMED_VIEW_ID,
    ContractRecordingServer,
    make_named_executor,
)
from sdm_connector.api_client import SdmApiError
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


def page_spec(rows: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    """The named-code read contract over ``rows``, with fault aids on top."""
    return {
        "rows": rows,
        "sort": NAMED_SORT,
        "batch": "batch-2026-12-26",
        "version": "v3",
        "checksum": NAMED_CHECKSUM,
        "max_page_size": 500,
        **extra,
    }


def make_executor(server: ContractRecordingServer, tmp_path: Path) -> Any:
    """The real executor over the named-code contract and this server's pages."""
    context = make_context(
        server.endpoint,
        authorized=DETAIL_GRANT,
        scope=DETAIL_GRANT,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    return make_named_executor(server, context, versions=make_versions(tmp_path, server.endpoint))


class TestSameHubAcrossPages:
    """A Hub value shared by the boundary rows survives the page boundary."""

    async def test_the_shared_hub_value_keeps_both_rows_in_order(self, tmp_path: Path) -> None:
        rows = build_rowset(501, duplicate_pair=(500, 501))
        server = ContractRecordingServer(query_specs={NAMED_QUERY_PATH: page_spec(rows)})
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        names = [row["materials_name"] for row in result.rows]
        assert names.count("材料-0500") == 2  # rows 500 and 501 share the Hub value
        assert names[499:] == ["材料-0500", "材料-0500"]  # the shared pair straddles the boundary
        requests = server.business_requests()
        assert len(requests) == 2  # page 1 carries 500 rows, page 2 the short page
        for request in requests:
            assert request["params"]["sort"] == NAMED_SORT
            assert request["params"]["batch"] == "batch-2026-12-26"
            assert int(request["params"]["page_size"]) == 500
        server.close()


class TestFullKeyDuplicateAcrossPages:
    """A page 2 row repeating page 1's full order key fails the whole query."""

    async def test_the_repeated_key_cancels_the_remaining_pages(self, tmp_path: Path) -> None:
        rows = build_rowset(501)
        last_of_first_page = rows[499]

        def repeat_last_key(served: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
            return [dict(last_of_first_page)] if page == 2 else served

        server = ContractRecordingServer(query_specs={NAMED_QUERY_PATH: page_spec(rows, row_transform=repeat_last_key)})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "duplicate-page"
        assert len(server.business_requests()) == 2  # page 3 is never requested
        server.close()


class TestPageEchoDrift:
    """A page answered with another page's echo fails before any engine run."""

    async def test_a_wrong_page_echo_fails_the_whole_query(self, tmp_path: Path) -> None:
        server = ContractRecordingServer(query_specs={NAMED_QUERY_PATH: page_spec(build_rowset(501), echo_page=1)})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-page"
        assert len(server.business_requests()) == 2
        server.close()


class TestPageTwoTypeAnomaly:
    """A page carrying a mistyped column value fails with the query-types reason."""

    async def test_the_mistyped_page_fails_the_whole_query(self, tmp_path: Path) -> None:
        def mistype_copy_cnt(served: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
            return [dict(row, copy_cnt="2") for row in served] if page == 2 else served

        spec = page_spec(build_rowset(501), row_transform=mistype_copy_cnt)
        server = ContractRecordingServer(query_specs={NAMED_QUERY_PATH: spec})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-types"
        assert len(server.business_requests()) == 2
        server.close()


class TestPageTwoServiceFault:
    """A 502 on page 2 only surfaces as the transport error; nothing is delivered."""

    async def test_the_page_two_502_fails_without_a_third_page(self, tmp_path: Path) -> None:
        def page_two_502(params: dict[str, str]) -> int | None:
            return 502 if params.get("page") == "2" else None

        server = ContractRecordingServer(fault_statuses={NAMED_QUERY_PATH: page_two_502})
        executor = make_executor(server, tmp_path)
        with pytest.raises(SdmApiError):
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert len(server.business_requests()) == 2
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        server.close()


class TestEnvelopeConventions:
    """A healthy multi-page read pins the whole approved-request envelope."""

    async def test_every_page_read_carries_the_approved_facts(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        assert result.truncated is False
        assert set(DETAIL_COLUMNS) == set(result.column_types)
        requests = server.business_requests()
        assert [request["params"]["page"] for request in requests] == ["1", "2"]
        for request in requests:
            assert request["path"] == NAMED_QUERY_PATH
            assert request["params"]["sort"] == NAMED_SORT
            assert request["params"]["batch"] == "batch-2026-12-26"
            assert int(request["params"]["page_size"]) == 500
            assert request["authorization"] != "" and request["api_key"] == ""
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        server.close()
