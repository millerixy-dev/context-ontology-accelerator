# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dedicated SDM worker entry tests (VS-SDM-02 task 2.3).

The entry (:mod:`sdm_connector.worker_entry`) is the assembly's EP2 startup:
validate environment, prove the dedicated/generic task-table split before any
consumption, swap the ``CUSTOM_CONNECTOR`` factory slot exactly once, then poll
until SIGTERM. What is pinned here: the isolation check's three outcomes
(equal names refuse, undescribable dedicated table refuses, distinct existing
tables pass), fail-fast on missing environment, the register-BEFORE-consume
ordering (no task can observe a half-swapped factory), the drain semantics of
``run_worker`` (a stop request mid-job still finishes that job, an idle loop
exits without polling), the claim isolation between the dedicated and generic
workers over real moto DynamoDB (each claims only its own table's jobs, a
stopped worker leaves unconsumed jobs in place for its own table and never
touches the other), and the native factory regression — importing the entry
swaps nothing, and even a fresh interpreter keeps every native slot.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ["AWS_REGION"] = "us-east-1"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"

if not (_SDM_DIR / "sdm_connector").exists():
    pytest.skip("deploy/shared/sdm-connector/ is absent from this checkout", allow_module_level=True)

# isort: off

from vs_sdm_02_harness import ARN, DATABASE, METADATA_REF, NS, SRC, load_scan_worker  # noqa: E402

from sdm_connector import worker_entry  # noqa: E402
from sdm_connector.worker_entry import (  # noqa: E402
    REQUIRED_ENV,
    TaskTableIsolationError,
    ensure_task_table_isolation,
    run_worker,
)

# isort: on

DEDICATED_JOBS = "vs-entry-dedicated-jobs"
GENERIC_JOBS = "vs-entry-generic-jobs"
DEDICATED_SK = "2026-12-26T09:00:00.000000Z"
GENERIC_SK = "2026-12-26T09:00:01.000000Z"


@pytest.fixture(autouse=True)
def factory_slot() -> Iterator[None]:
    """Preserve the native connector factory mapping around every test."""
    from coa_sources.database.connectors import CONNECTOR_REGISTRY

    snapshot = dict(CONNECTOR_REGISTRY)
    try:
        yield
    finally:
        CONNECTOR_REGISTRY.clear()
        CONNECTOR_REGISTRY.update(snapshot)


@pytest.fixture()
def entry_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The full REQUIRED_ENV set the entry refuses to start without."""
    registry = tmp_path / "sdm-registry.json"
    registry.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-gz": {
                        "type": "sdm",
                        "arn": ARN,
                        "endpoint": "https://sdm.example.invalid",
                        "database": DATABASE,
                        "namespaces": [NS],
                        "metadataCredentialRef": METADATA_REF,
                        "models": ["S00017H"],
                        "tables": ["item_material_requirement"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    values = {
        "SOURCES_TABLE": "vs-entry-sources",
        "SOURCE_SCAN_JOBS_TABLE": DEDICATED_JOBS,
        "GENERIC_SOURCE_SCAN_JOBS_TABLE": GENERIC_JOBS,
        "NAMESPACES_TABLE": "vs-entry-namespaces",
        "SMUS_DOMAIN_ID": "dz-entry",
        "SDM_CONNECTOR_REGISTRY": str(registry),
        "SDM_VERSION_MANIFEST": str(tmp_path / "manifest.json"),
        "BUCKET_NAME": "vs-entry-backup",
        "AWS_ENDPOINT_URL_DYNAMODB": "http://127.0.0.1:9",
        "AWS_ENDPOINT_URL_LAMBDA": "http://127.0.0.1:9",
        "AWS_ENDPOINT_URL_DATAZONE": "http://127.0.0.1:9",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def _stub_scan_worker(monkeypatch: pytest.MonkeyPatch, created: list[dict[str, Any]], events: list[str]) -> ModuleType:
    """A scan_worker stand-in that records construction instead of polling moto."""
    stub = ModuleType("scan_worker")

    class _StubWorker:
        def __init__(self, **kwargs: Any) -> None:
            created.append(kwargs)
            events.append("worker")

    stub.ScanWorker = _StubWorker  # type: ignore[attr-defined]
    stub.POLL_INTERVAL_SECONDS = 0.01  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "scan_worker", stub)
    return stub


def test_isolation_refuses_equal_table_names() -> None:
    """One shared task table is exactly the race the design forbids."""
    with pytest.raises(TaskTableIsolationError, match="equals"):
        ensure_task_table_isolation(DEDICATED_JOBS, DEDICATED_JOBS, describe_table=lambda name: None)


def test_isolation_refuses_an_undescribable_dedicated_table() -> None:
    """Consumption without its dedicated table cannot run, so start refuses."""

    def describe(name: str) -> None:
        raise RuntimeError(f"table {name} missing")

    with pytest.raises(TaskTableIsolationError, match="does not exist"):
        ensure_task_table_isolation(DEDICATED_JOBS, GENERIC_JOBS, describe_table=describe)


def test_isolation_passes_for_distinct_existing_tables() -> None:
    ensure_task_table_isolation(DEDICATED_JOBS, GENERIC_JOBS, describe_table=lambda name: None)


def test_main_refuses_to_start_without_its_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail fast, naming every missing variable, before any client is built."""
    for name in REQUIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as excinfo:
        worker_entry.main()
    message = str(excinfo.value)
    for name in ("SOURCE_SCAN_JOBS_TABLE", "GENERIC_SOURCE_SCAN_JOBS_TABLE", "SDM_CONNECTOR_REGISTRY"):
        assert name in message


def test_main_registers_before_any_consumption(monkeypatch: pytest.MonkeyPatch, entry_env: None) -> None:
    """The factory slot is swapped exactly once before the worker is built and
    before the first poll — no task can observe a half-swapped factory."""
    from coa_control_plane_server.models.source_sub_type import SourceSubType
    from coa_sources.database.connectors import CONNECTOR_REGISTRY, CustomConnector

    events: list[str] = []
    created: list[dict[str, Any]] = []
    _stub_scan_worker(monkeypatch, created, events)
    monkeypatch.setattr(
        worker_entry,
        "boto3_dynamodb_client",
        lambda: SimpleNamespace(describe_table=lambda TableName: None),
    )
    monkeypatch.setattr(worker_entry, "run_worker", lambda worker, stop, interval: events.append("poll"))

    import sdm_connector.local_connector as local_connector_module

    real_register = local_connector_module.register_local_connector

    def register() -> None:
        events.append("register")
        real_register()

    monkeypatch.setattr(local_connector_module, "register_local_connector", register)

    worker_entry.main()

    assert events == ["register", "worker", "poll"]
    # The real registration ran: the native slot is swapped and stays swapped
    # for consumption, restored afterwards by the factory_slot fixture.
    assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is not CustomConnector
    assert created[0]["scan_jobs_table"] == DEDICATED_JOBS
    assert created[0]["sources_table"] == "vs-entry-sources"


def test_run_worker_drains_the_job_in_flight() -> None:
    """A stop request raised mid-job does not abandon it: the job runs to
    completion and the loop exits without another poll."""
    stop = threading.Event()
    polls: list[int] = []

    class _Worker:
        def poll_and_dispatch(self) -> bool:
            polls.append(1)
            stop.set()  # SIGTERM arrives after the claim, mid-scan
            return True  # ... and the scan completes anyway

    run_worker(_Worker(), stop, poll_interval=0.01)
    assert len(polls) == 1


def test_run_worker_stops_without_polling_when_already_asked() -> None:
    stop = threading.Event()
    stop.set()

    class _Worker:
        polls = 0

        def poll_and_dispatch(self) -> bool:
            self.polls += 1
            return False

    worker = _Worker()
    run_worker(worker, stop, poll_interval=0.01)
    assert worker.polls == 0


@pytest.fixture()
def split_tables(entry_env: None) -> Iterator[Any]:
    """One moto backend: the shared sources table plus BOTH task tables."""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL_LAMBDA", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL_DATAZONE", raising=False)
    try:
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            key_schema = [
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ]
            attribute_definitions = [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ]
            for name in ("vs-entry-sources", DEDICATED_JOBS, GENERIC_JOBS):
                resource.create_table(
                    TableName=name,
                    KeySchema=key_schema,
                    AttributeDefinitions=attribute_definitions,
                    BillingMode="PAY_PER_REQUEST",
                )
            resource.Table("vs-entry-sources").put_item(
                Item={
                    "PK": f"NS#{NS}",
                    "SK": f"SRC#{SRC}",
                    "sourceId": SRC,
                    "namespaceId": NS,
                    "sourceType": "DATABASE",
                    "sourceSubType": "CUSTOM_CONNECTOR",
                    "status": "SCANNING",
                    "metadataEnrichmentEnabled": False,
                    "configuration": {"connectorFunctionArn": ARN, "databaseName": DATABASE},
                }
            )
            yield resource
    finally:
        monkeypatch.undo()


def _seed_job(resource: Any, table: str, sk: str) -> None:
    resource.Table(table).put_item(
        Item={
            "PK": f"SRC#{SRC}",
            "SK": sk,
            "sourceId": SRC,
            "namespaceId": NS,
            "namespaceLanguage": "zh",
            "status": "IN_PROGRESS",
            "scanType": "full",
            "triggerType": "INITIAL",
            "createdAt": sk,
        }
    )


def _job(resource: Any, table: str, sk: str) -> dict[str, Any]:
    return resource.Table(table).get_item(Key={"PK": f"SRC#{SRC}", "SK": sk})["Item"]


def test_dedicated_and_generic_workers_never_cross_claim(split_tables: Any) -> None:
    """Two worker populations on two task tables: each claims only its own
    table's jobs, and a stopped worker leaves unconsumed jobs in place."""
    module = load_scan_worker()
    discovered: list[str] = []

    def discovery(event: dict[str, Any], context: Any) -> dict[str, Any]:
        discovered.append(str(event["scanJobSK"]))
        return {"tablesDiscovered": 1, "columnsDiscovered": 0, "reviewNeeded": "false"}

    _seed_job(split_tables, DEDICATED_JOBS, DEDICATED_SK)
    _seed_job(split_tables, GENERIC_JOBS, GENERIC_SK)
    dedicated = module.ScanWorker(
        sources_table="vs-entry-sources",
        scan_jobs_table=DEDICATED_JOBS,
        discovery=discovery,
        enrichment=lambda: None,
    )
    generic = module.ScanWorker(
        sources_table="vs-entry-sources",
        scan_jobs_table=GENERIC_JOBS,
        discovery=discovery,
        enrichment=lambda: None,
    )

    # The dedicated worker takes the dedicated job and never the generic one.
    assert dedicated.poll_and_dispatch() is True
    assert discovered == [DEDICATED_SK]
    unclaimed = _job(split_tables, GENERIC_JOBS, GENERIC_SK)
    assert unclaimed["status"] == "IN_PROGRESS"
    assert "claimedBy" not in unclaimed

    # The generic worker takes the generic job and leaves the dedicated one.
    assert generic.poll_and_dispatch() is True
    assert discovered == [DEDICATED_SK, GENERIC_SK]
    assert _job(split_tables, DEDICATED_JOBS, DEDICATED_SK)["status"] == "COMPLETED"

    # A stop request before polling consumes nothing: the new dedicated job
    # stays in the dedicated table for the restarted worker, the finished
    # generic job is untouched.
    queued = "2026-12-26T09:00:02.000000Z"
    _seed_job(split_tables, DEDICATED_JOBS, queued)
    stop = threading.Event()
    stop.set()
    run_worker(dedicated, stop, poll_interval=0.01)
    assert _job(split_tables, DEDICATED_JOBS, queued)["status"] == "IN_PROGRESS"
    assert "claimedBy" not in _job(split_tables, DEDICATED_JOBS, queued)
    assert _job(split_tables, GENERIC_JOBS, GENERIC_SK)["status"] == "COMPLETED"
    assert discovered == [DEDICATED_SK, GENERIC_SK]


def test_importing_the_entry_never_touches_the_native_factory() -> None:
    """Mere import (no startup) leaves every native connector slot in place."""
    from coa_control_plane_server.models.source_sub_type import SourceSubType
    from coa_sources.database.connectors import CONNECTOR_REGISTRY, CustomConnector, get_connector

    assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is CustomConnector
    assert isinstance(get_connector(SourceSubType.CUSTOM_CONNECTOR), CustomConnector)
    for sub_type in (SourceSubType.GLUE_DATABASE, SourceSubType.JDBC_DATABASE):
        assert CONNECTOR_REGISTRY[sub_type] is not None


def test_fresh_process_keeps_the_native_factory() -> None:
    """A clean interpreter that imports the entry still dispatches
    CUSTOM_CONNECTOR to the native connector — no import-time registration."""
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(_SDM_DIR)!r});"
        "import sdm_connector.worker_entry;"
        "from coa_sources.database.connectors import CONNECTOR_REGISTRY, CustomConnector;"
        "from coa_control_plane_server.models.source_sub_type import SourceSubType;"
        "assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is CustomConnector;"
        "print('native-ok')"
    )
    env = {k: v for k, v in os.environ.items() if k != "SDM_CONNECTOR_REGISTRY"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=_REPO_ROOT,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "native-ok" in result.stdout
