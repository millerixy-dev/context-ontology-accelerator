# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local scan worker (vs-jdbc-source-local 4.1).

The worker replaces SQS + Step Functions: it rebuilds the native
state-machine discovery event from the persisted scan-job and source rows
(including the trigger-time ``isRescan`` / ``hadOpenRescan`` derivation, which
lives only in the trigger's SQS message) and drives the native handlers in the
state machine's status order. Tests run real moto-backed DynamoDB tables with
fakes substituted for the native handlers, so event fidelity, task filtering,
the status sequence and the enrichment refusal are all pinned without any AWS
or Bedrock call.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "scan_worker.py"

if not _SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vs_onto_scan_worker", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vs_onto_scan_worker"] = module
    spec.loader.exec_module(module)
    return module


_mod = _load()

SRC = "0f1e2d3c-1111-4222-8333-444455556666"
NS = "33333333-3333-4333-8333-333333333333"
SK = "2026-12-25T00:00:00.000000Z"
SCAN_JOB_KEY = {"PK": f"SRC#{SRC}", "SK": SK}
SOURCE_KEY = {"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"}


@pytest.fixture()
def tables(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """One moto backend with the sources and scan-jobs tables; clean endpoint env."""
    # A stale endpoint override would route the worker to a dead URL.
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        key_schema = [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ]
        resource.create_table(
            TableName="test-sources",
            KeySchema=key_schema,
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        resource.create_table(
            TableName="test-scan-jobs",
            KeySchema=key_schema,
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield resource


class Recorder:
    """Substitute handlers that record calls and the env they ran under."""

    def __init__(self, result: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result if result is not None else {"reviewNeeded": "false", "tablesDiscovered": 3}
        self.error = error

    def discovery(self, event: dict[str, Any], context: Any = None) -> dict[str, Any]:
        self.calls.append({"event": dict(event)})
        if self.error:
            raise self.error
        return self.result

    def enrichment(self) -> None:
        env = {
            name: os.environ.get(name)
            for name in (
                "DATASOURCE_ID",
                "SCAN_JOB_ID",
                "SCAN_JOB_SK",
                "NAMESPACE_ID",
                "NAMESPACE_LANGUAGE",
                "SCAN_TYPE",
                "IS_RESCAN",
                "RESCAN_REVIEW_NEEDED",
            )
        }
        self.calls.append({"env": env})


def _seed_scan_job(resource: Any, *, status: str = "IN_PROGRESS", trigger: str = "INITIAL", sk: str = SK) -> None:
    resource.Table("test-scan-jobs").put_item(
        Item={
            "PK": f"SRC#{SRC}",
            "SK": sk,
            "sourceId": SRC,
            "namespaceId": NS,
            "namespaceLanguage": "en",
            "status": status,
            "scanType": "full",
            "triggerType": trigger,
            "startedAt": sk,
            "createdAt": sk,
        }
    )


def _seed_source(resource: Any, *, status: str = "SCANNING", **extra: Any) -> None:
    item: dict[str, Any] = {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "sourceId": SRC,
        "namespaceId": NS,
        "sourceType": "DATABASE",
        "sourceSubType": "POSTGRESQL",
        "status": status,
        "metadataEnrichmentEnabled": False,
        "tablesApproved": 0,
    }
    item.update(extra)
    resource.Table("test-sources").put_item(Item=item)


def _scan_job_row(resource: Any, sk: str = SK) -> dict[str, Any]:
    return resource.Table("test-scan-jobs").get_item(Key=SCAN_JOB_KEY)["Item"]


def _make_worker(resource: Any, discovery: Any, enrichment: Any) -> Any:
    return _mod.ScanWorker(
        sources_table="test-sources",
        scan_jobs_table="test-scan-jobs",
        discovery=discovery,
        enrichment=enrichment,
    )


def test_first_scan_event_construction(tables: Any) -> None:
    _seed_scan_job(tables)
    _seed_source(tables)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    scan_job = _scan_job_row(tables)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]

    event = worker.build_discovery_event(scan_job, source_item)
    assert event["datasourceId"] == f"DS#{SRC}"
    assert event["sourceId"] == SRC
    assert event["scanJobPK"] == f"SRC#{SRC}"
    assert event["scanJobSK"] == SK
    assert event["namespaceId"] == NS
    assert event["namespaceLanguage"] == "en"
    assert event["scanType"] == "full"
    assert event["isRescan"] == "false"  # INITIAL is false even from an APPROVED source
    assert event["hadOpenRescan"] == "false"
    assert event["scanJobId"].startswith("SCAN#")


def test_rescan_event_from_approved_source(tables: Any) -> None:
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="APPROVED", tablesApproved=5)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "false"


def test_rescan_event_with_open_review(tables: Any) -> None:
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="RESCAN_REVIEW")
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "true"  # live assets are an unreviewed merge


def test_rescan_event_from_failed_rescan(tables: Any) -> None:
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="SCAN_FAILED", preScanStatus="APPROVED", rescanBackupScanJob=SK)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "true"

    # Without the backup marker a failed APPROVED-source re-scan retries against
    # the live approved assets: the baseline, not a stale blob.
    _seed_source(tables, status="SCAN_FAILED", preScanStatus="APPROVED")
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "false"


def test_rescan_event_failed_first_scan_stays_first_scan(tables: Any) -> None:
    """A failed row with no recorded origin and no approvals is not a re-scan."""
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="SCAN_FAILED")
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "false"
    assert event["hadOpenRescan"] == "false"


def test_rescan_event_claim_row_from_approved_source(tables: Any) -> None:
    """The row a worker claims is already mid-scan: the trigger wrote SCANNING
    and the trigger-time origin together. Reading the live status instead of
    the recorded origin would classify every console re-scan as a first scan
    and land the enrichment terminal in PENDING_REVIEW."""
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="SCANNING", preScanStatus="APPROVED", tablesApproved=5)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "false"

    # The enrichment stage moved the row on before a crashed job was taken over.
    _seed_source(tables, status="ENRICHING", preScanStatus="APPROVED", tablesApproved=5)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "false"


def test_rescan_event_claim_row_with_open_review(tables: Any) -> None:
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(
        tables, status="SCANNING", preScanStatus="RESCAN_REVIEW", rescanBackupScanJob="2026-01-01T00:00:00.000000Z"
    )
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "true"


def test_rescan_event_claim_row_from_failed_rescan(tables: Any) -> None:
    """The trigger keeps the backup marker on a retry started from SCAN_FAILED,
    so the mid-scan claim row still reports the unreviewed-merge window."""
    _seed_scan_job(tables, trigger="MANUAL")
    _seed_source(tables, status="SCANNING", preScanStatus="APPROVED", rescanBackupScanJob=SK)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    source_item = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    event = worker.build_discovery_event(_scan_job_row(tables), source_item)
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "true"


def test_poll_filters_terminal_and_in_flight_jobs(tables: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMUS_DOMAIN_ID", "domain-1")
    monkeypatch.setenv("NAMESPACES_TABLE", "test-namespaces")
    _seed_source(tables)
    _seed_scan_job(tables, status="COMPLETED", sk="2026-12-25T00:00:01.000000Z")
    _seed_scan_job(tables, status="FAILED", sk="2026-12-25T00:00:02.000000Z")
    _seed_scan_job(tables, status="IN_PROGRESS", sk="2026-12-25T00:00:03.000000Z")
    discovery, enrichment = Recorder(), Recorder()
    worker = _make_worker(tables, discovery.discovery, enrichment.enrichment)

    assert worker.poll_and_dispatch() is True
    assert len(discovery.calls) == 1
    assert len(enrichment.calls) == 1
    assert worker.poll_and_dispatch() is False  # terminal rows never re-run

    # A row already recorded as in flight (same process) is not re-picked.
    _seed_scan_job(tables, status="IN_PROGRESS", sk="2026-12-25T00:00:04.000000Z")
    worker._in_flight[f"SRC#{SRC}#2026-12-25T00:00:04.000000Z"] = 0.0
    try:
        assert worker.poll_and_dispatch() is False
    finally:
        worker._in_flight.clear()


def test_happy_path_status_sequence_and_enrichment_env(tables: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMUS_DOMAIN_ID", "domain-1")
    monkeypatch.setenv("NAMESPACES_TABLE", "test-namespaces")
    _seed_scan_job(tables)
    _seed_source(tables)
    discovery, enrichment = Recorder(), Recorder()
    worker = _make_worker(tables, discovery.discovery, enrichment.enrichment)

    assert worker.poll_and_dispatch() is True

    row = _scan_job_row(tables)
    assert row["status"] == "COMPLETED"
    assert row["updatedAt"]
    assert [call["event"]["scanJobSK"] for call in discovery.calls] == [SK]
    env = enrichment.calls[0]["env"]
    assert env["DATASOURCE_ID"] == f"DS#{SRC}"
    assert env["SCAN_JOB_SK"] == SK
    assert env["NAMESPACE_ID"] == NS
    assert env["NAMESPACE_LANGUAGE"] == "en"
    assert env["SCAN_TYPE"] == "full"
    assert env["IS_RESCAN"] == "false"
    assert env["RESCAN_REVIEW_NEEDED"] == "false"  # discovery's reviewNeeded rides the env
    # The worker's own env vars are restored after the call.
    assert "DATASOURCE_ID" not in os.environ


def test_refuses_enrichment_enabled_sources(tables: Any) -> None:
    _seed_scan_job(tables)
    _seed_source(tables, metadataEnrichmentEnabled=True)
    discovery, enrichment = Recorder(), Recorder()
    worker = _make_worker(tables, discovery.discovery, enrichment.enrichment)

    assert worker.poll_and_dispatch() is True

    row = _scan_job_row(tables)
    assert row["status"] == "FAILED"
    assert "metadataEnrichmentEnabled=false" in row["errorMessage"]
    source = tables.Table("test-sources").get_item(Key=SOURCE_KEY)["Item"]
    assert source["status"] == "SCAN_FAILED"
    assert source["lastScanJobId"] == SK
    assert not enrichment.calls  # no enrichment call, no Bedrock import path


def test_discovery_failure_marks_scan_job_failed(tables: Any) -> None:
    _seed_scan_job(tables)
    _seed_source(tables)
    discovery = Recorder(error=RuntimeError("connection refused"))
    enrichment = Recorder()
    worker = _make_worker(tables, discovery.discovery, enrichment.enrichment)

    assert worker.poll_and_dispatch() is True

    row = _scan_job_row(tables)
    assert row["status"] == "FAILED"
    # The handler's failure path owns the client-safe errorMessage; the worker
    # must not clobber it with a generic one.
    assert "errorMessage" not in row
    assert not enrichment.calls


def test_missing_source_fails_the_job(tables: Any) -> None:
    _seed_scan_job(tables)
    worker = _make_worker(tables, Recorder().discovery, Recorder().enrichment)

    assert worker.poll_and_dispatch() is True

    assert _scan_job_row(tables)["status"] == "FAILED"


def test_second_worker_cannot_claim_a_fresh_job(tables: Any) -> None:
    """Polling is not claiming: two workers see one unfinished job, one wins."""
    _seed_scan_job(tables)
    _seed_source(tables)
    first = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    second = _make_worker(tables, Recorder().discovery, Recorder().enrichment)

    assert first._claim(_scan_job_row(tables)) is True
    assert second._claim(_scan_job_row(tables)) is False
    row = _scan_job_row(tables)
    assert row["claimedBy"] == first._worker_id
    assert row["claimedAt"]

    # The loser's poll skips the claimed job instead of running it again.
    assert second.poll_and_dispatch() is False


def test_stale_claim_is_taken_over(tables: Any) -> None:
    """A claim older than CLAIM_STALE_SECONDS is a worker that died mid-scan."""
    _seed_scan_job(tables)
    _seed_source(tables)
    dead = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    assert dead._claim(_scan_job_row(tables)) is True
    stale_at = (datetime.now(UTC) - timedelta(seconds=_mod.CLAIM_STALE_SECONDS + 60)).isoformat()
    tables.Table("test-scan-jobs").update_item(
        Key=SCAN_JOB_KEY,
        UpdateExpression="SET claimedAt = :old",
        ExpressionAttributeValues={":old": stale_at},
    )

    takeover = _make_worker(tables, Recorder().discovery, Recorder().enrichment)
    assert takeover._claim(_scan_job_row(tables)) is True
    assert _scan_job_row(tables)["claimedBy"] == takeover._worker_id
