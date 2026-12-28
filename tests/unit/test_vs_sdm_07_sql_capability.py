# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 3.1/3.2 — the SQL capability evidence ledger (EP7.4).

Four call kinds are distinguished by desensitized replay evidence, and each
recorded kind carries only the scope its replay proved — the console trial's
COUNT/GROUP BY/JOIN success and its physical passthrough prove neither a
per-model permission nor a bound published version, and never become the
default submission address. The published rowset kind is replayed through the
real executor over the named-code contract so the evidence cites a read that
actually carried the approved endpoint, credential, version, snapshot, types,
parameters, ceiling and end conditions. A business SQL submission is gated on
formal-SQL-service evidence alone: missing evidence refuses
``sql-capability-unverified`` and a version or digest that no longer matches
the recorded evidence refuses ``sql-capability-drift`` before anything reads.
"""

from __future__ import annotations

import json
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
    make_context,
    sql_envelope,
)
from vs_sdm_05_harness import DETAIL_TYPES, canned_detail
from vs_sdm_07_harness import (
    API_KEY_VALUE,
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    QUERY_REF,
    ContractRecordingServer,
    build_named_entry,
    make_named_executor,
)
from sdm_connector.api_client import SdmApiClient
from sdm_connector.query_executor import RequestBudget, SdmExecutionRefused
from sdm_connector.runtime_contract import RuntimeContractResolver
from sdm_connector.sql_capability import (
    CONSOLE_SQL_TRIAL,
    FORMAL_SQL_SERVICE,
    MODEL_EXECUTE,
    PUBLISHED_ROWSET,
    SqlCapabilityLedger,
)
from sdm_connector.version_manifest import VersionManifest

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
MODEL_EXECUTE_PATH = f"/v1/console/views/{NAMED_VIEW_ID}/execute"
CONSOLE_TRIAL_PATH = "/v1/console/views/execute-sql"
FORMAL_SERVICE_PATH = "/v1/formal/sql/query"
REAL_ROW_COUNT_OBSERVATION = 350279


def make_ledger(endpoint: str) -> SqlCapabilityLedger:
    """A ledger bound to the named-code sample's approved identity."""
    entry = build_named_entry(endpoint)
    return SqlCapabilityLedger(
        namespace_id=entry["namespaceId"],
        source_id=entry["sourceId"],
        view_id=entry["viewId"],
        code=entry["code"],
        published_version=entry["publishedVersion"],
        contract_digest=entry["contractDigest"],
        query_credential_ref=QUERY_REF,
        endpoint=endpoint,
    )


def record_console_kinds(ledger: SqlCapabilityLedger) -> None:
    """The two console replays with the boundaries each one proved."""
    ledger.record_replay(
        MODEL_EXECUTE,
        endpoint_path=MODEL_EXECUTE_PATH,
        scope="executes the saved view definition; the appended sql field still returns the original columns",
        limits=("does not execute arbitrary SQL", "proves no per-model SQL permission"),
    )
    ledger.record_replay(
        CONSOLE_SQL_TRIAL,
        endpoint_path=CONSOLE_TRIAL_PATH,
        scope="COUNT, GROUP BY and the two-model C/G JOIN are executable over model codes",
        limits=(
            "physical passthrough proves neither per-model permission nor a bound published version",
            "must never become the default SQL submission address",
        ),
    )


def make_executor(server: ContractRecordingServer, tmp_path: Path) -> Any:
    """The real executor over the named-code contract and this server's pages."""
    context = make_context(
        server.endpoint,
        authorized=DETAIL_GRANT,
        scope=DETAIL_GRANT,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(build_named_entry(server.endpoint))
    return make_named_executor(server, context, versions=versions)


class TestFourCallKinds:
    """Each recorded kind carries exactly the scope its replay proved."""

    def test_the_replay_separates_the_three_verified_kinds(self) -> None:
        ledger = make_ledger("http://127.0.0.1:1")
        ledger.record_replay(
            PUBLISHED_ROWSET,
            endpoint_path=NAMED_QUERY_PATH,
            scope="reads one approved model's paged rows under the runtime contract",
            limits=(
                "declares no SQL surface",
                f"the desensitized replay reads 501 rows; the observed real row count is {REAL_ROW_COUNT_OBSERVATION}",
            ),
            rows=501,
        )
        record_console_kinds(ledger)
        contract = ledger.contract()
        assert {entry.kind for entry in contract.evidence} == {MODEL_EXECUTE, CONSOLE_SQL_TRIAL, PUBLISHED_ROWSET}
        rowset = next(entry for entry in contract.evidence if entry.kind == PUBLISHED_ROWSET)
        assert rowset.endpoint_path == NAMED_QUERY_PATH
        assert rowset.rows == 501
        assert "350279" in " ".join(rowset.limits)
        assert "declares no SQL surface" in rowset.limits
        trial = next(entry for entry in contract.evidence if entry.kind == CONSOLE_SQL_TRIAL)
        assert trial.endpoint_path == CONSOLE_TRIAL_PATH
        assert any("physical passthrough" in limit for limit in trial.limits)
        assert any("default" in limit for limit in trial.limits)
        model_execute = next(entry for entry in contract.evidence if entry.kind == MODEL_EXECUTE)
        assert "saved" in model_execute.scope
        assert any("arbitrary SQL" in limit for limit in model_execute.limits)

    def test_an_unknown_kind_is_a_programming_error(self) -> None:
        ledger = make_ledger("http://127.0.0.1:1")
        with pytest.raises(ValueError, match="unknown SQL call kind"):
            ledger.record_replay("arbitrary-sql", endpoint_path=CONSOLE_TRIAL_PATH, scope="everything is executable")

    def test_a_non_path_address_is_a_programming_error(self) -> None:
        ledger = make_ledger("http://127.0.0.1:1")
        with pytest.raises(ValueError, match="must be a request path"):
            ledger.record_replay(
                CONSOLE_SQL_TRIAL,
                endpoint_path="http://trial.example.com/execute-sql",
                scope="a guessed absolute address is never recorded",
            )


class TestPublishedRowsetReplay:
    """The rowset evidence cites a read that really followed the runtime contract."""

    async def test_the_rowset_evidence_comes_from_one_whole_plan_submission(self, tmp_path: Path) -> None:
        server = ContractRecordingServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                DETAIL_COLUMNS,
                canned_detail(501),
                types=DETAIL_TYPES,
                participants=[{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}],
            ),
        )
        server.attach_sql_service(service.handle)
        executor = make_executor(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        ledger = make_ledger(server.endpoint)
        ledger.record_replay(
            PUBLISHED_ROWSET,
            endpoint_path=NAMED_QUERY_PATH,
            scope="reads one approved model's paged rows under the runtime contract",
            limits=(
                "declares no SQL surface",
                f"the desensitized replay reads {result.row_count} rows; the observed real row count is "
                f"{REAL_ROW_COUNT_OBSERVATION}",
            ),
            rows=result.row_count,
        )
        rowset = next(entry for entry in ledger.contract().evidence if entry.kind == PUBLISHED_ROWSET)
        assert rowset.rows == 501
        assert str(REAL_ROW_COUNT_OBSERVATION) in " ".join(rowset.limits)
        # VS-SDM-014 — the replayed read was one SQL submission on the formal
        # path over the approved binding; the rowset path itself was never read
        submissions = server.sql_requests()
        assert len(submissions) == 1 and submissions[0]["path"] == SQL_PATH
        assert submissions[0]["body"]["participants"] == [
            {"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}
        ]
        assert submissions[0]["body"]["maxRows"] == 1001
        assert server.business_requests() == []
        assert len(server.console_requests()) == 1
        assert len(service.requests) == 1
        server.close()


class TestSqlSubmissionGate:
    """A business SQL submission is gated on formal evidence and the cited identity."""

    def test_sql_submission_refuses_without_formal_evidence(self) -> None:
        entry = build_named_entry("http://127.0.0.1:1")
        ledger = make_ledger("http://127.0.0.1:1")
        ledger.record_replay(
            PUBLISHED_ROWSET,
            endpoint_path=NAMED_QUERY_PATH,
            scope="reads one approved model's paged rows under the runtime contract",
        )
        record_console_kinds(ledger)
        assert ledger.contract().sql_submittable is False
        with pytest.raises(SdmExecutionRefused) as refused:
            ledger.require_sql_submission(
                published_version=entry["publishedVersion"], contract_digest=entry["contractDigest"]
            )
        assert refused.value.reason == "sql-capability-unverified"

    def test_the_console_trial_never_becomes_the_submission_address(self) -> None:
        entry = build_named_entry("http://127.0.0.1:1")
        ledger = make_ledger("http://trusted-origin")
        record_console_kinds(ledger)
        contract = ledger.contract()
        assert contract.endpoint == "http://trusted-origin"  # the trusted binding origin, nothing derived
        assert {entry.kind for entry in contract.evidence} == {MODEL_EXECUTE, CONSOLE_SQL_TRIAL}
        with pytest.raises(SdmExecutionRefused) as refused:
            ledger.require_sql_submission(
                published_version=entry["publishedVersion"], contract_digest=entry["contractDigest"]
            )
        assert refused.value.reason == "sql-capability-unverified"

    def test_drift_stops_the_old_evidence(self) -> None:
        entry = build_named_entry("http://127.0.0.1:1")
        ledger = make_ledger("http://127.0.0.1:1")
        ledger.record_replay(
            FORMAL_SQL_SERVICE,
            endpoint_path=FORMAL_SERVICE_PATH,
            scope="the formal SQL service verified for this identity by replay",
            limits=("endpoint and governance contract verified by replay",),
        )
        allowed = ledger.require_sql_submission(
            published_version=entry["publishedVersion"], contract_digest=entry["contractDigest"]
        )
        assert allowed.sql_submittable is True
        with pytest.raises(SdmExecutionRefused) as version_drift:
            ledger.require_sql_submission(
                published_version=f"{entry['publishedVersion']}-drifted", contract_digest=entry["contractDigest"]
            )
        assert version_drift.value.reason == "sql-capability-drift"
        with pytest.raises(SdmExecutionRefused) as digest_drift:
            ledger.require_sql_submission(
                published_version=entry["publishedVersion"], contract_digest=f"{entry['contractDigest']}-drifted"
            )
        assert digest_drift.value.reason == "sql-capability-drift"

    def test_drift_is_checked_before_the_unverified_gate(self) -> None:
        entry = build_named_entry("http://127.0.0.1:1")
        ledger = make_ledger("http://127.0.0.1:1")  # no evidence at all
        with pytest.raises(SdmExecutionRefused) as refused:
            ledger.require_sql_submission(
                published_version=f"{entry['publishedVersion']}-drifted", contract_digest=entry["contractDigest"]
            )
        assert refused.value.reason == "sql-capability-drift"


class TestExclusionsAndIdentity:
    """Recorded boundaries narrow every kind; the identity carries references only."""

    def test_the_s00017h_function_boundary_is_recorded(self) -> None:
        ledger = make_ledger("http://127.0.0.1:1")
        record_console_kinds(ledger)
        ledger.record_exclusion(
            "jsonb_array_elements is not available to the S00017H SQL trial; "
            "the formal service must verify this function separately"
        )
        contract = ledger.contract()
        assert len(contract.exclusions) == 1
        assert "jsonb_array_elements" in contract.exclusions[0]
        assert "jsonb_array_elements" in json.dumps(contract.to_dict())

    def test_the_contract_freezes_the_runtime_contract_identity(self, tmp_path: Path) -> None:
        entry = build_named_entry("http://unused")
        versions = VersionManifest(tmp_path / "version-manifest.json")
        versions.record(entry)
        client = SdmApiClient("http://unused", bearer=f"Bearer {METADATA_VALUE}")
        resolver = RuntimeContractResolver(
            version_manifest=versions, metadata_client=client, namespace_id=NS, source_id=SRC
        )
        runtime_contract = resolver.contract(NAMED_CODE)
        ledger = SqlCapabilityLedger.from_runtime_contract(
            runtime_contract, query_credential_ref=QUERY_REF, endpoint="http://trusted-origin"
        )
        record_console_kinds(ledger)
        contract = ledger.contract()
        assert contract.view_id == NAMED_VIEW_ID
        assert contract.code == NAMED_CODE
        assert contract.published_version == entry["publishedVersion"]
        assert contract.contract_digest == entry["contractDigest"]
        assert contract.namespace_id == NS and contract.source_id == SRC
        assert contract.query_credential_ref == QUERY_REF

    def test_the_contract_carries_the_reference_never_a_value(self) -> None:
        ledger = make_ledger("http://127.0.0.1:1")
        record_console_kinds(ledger)
        serialized = json.dumps(ledger.contract().to_dict())
        assert QUERY_VALUE not in serialized
        assert API_KEY_VALUE not in serialized
        assert QUERY_REF in serialized
