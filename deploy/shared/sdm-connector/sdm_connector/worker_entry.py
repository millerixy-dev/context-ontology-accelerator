# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dedicated SDM scan worker entry for the self-hosted assembly (VS-SDM-02, EP2).

Runs the existing :class:`deploy.vs-onto-engine-local.scan_worker.ScanWorker`
against the DEDICATED scan-task table, with the factory slot for
``CUSTOM_CONNECTOR`` swapped to :class:`LocalCustomConnector` exactly once at
startup. Producer and consumer share the dedicated table by deployment: the
SDM sources entry (VS-SDM-01) writes SDM scan jobs there, the generic worker
and its producer never point at it, and this process refuses to start
consumption unless that separation is demonstrable — the deployer must name
the generic assembly's table (``GENERIC_SOURCE_SCAN_JOBS_TABLE``) and it must
differ from the dedicated one. If isolation cannot be assured, consumption
stays off.

Startup fails fast, mirroring ``sdm_connector.entry``: every SDK client this
process reaches (DynamoDB, Lambda tags, DataZone assets) must resolve to the
assembly's compatibility endpoints, never to AWS. Stopping the process
(SIGTERM) drains the in-flight task first — ``poll_and_dispatch`` runs one job
to completion — and jobs not yet consumed simply stay in the dedicated table,
where a restarted worker picks them up and the generic worker never looks.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

_ENGINE_LOCAL_DIR = Path(__file__).resolve().parents[3] / "macos" / "vs-onto-engine-local"
if str(_ENGINE_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_LOCAL_DIR))

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("sdm_connector.worker_entry")

# The worker's own fail-fast set: table isolation needs BOTH table names, the
# discovery handler needs the sources/scan-jobs/namespaces tables plus the
# backup bucket, and the endpoint envs keep every SDK client inside the
# assembly (no cloud fallback) the way the VS-SDM-01 entry does.
REQUIRED_ENV = (
    "SOURCES_TABLE",
    "SOURCE_SCAN_JOBS_TABLE",
    "GENERIC_SOURCE_SCAN_JOBS_TABLE",
    "NAMESPACES_TABLE",
    "SMUS_DOMAIN_ID",
    "SDM_CONNECTOR_REGISTRY",
    "SDM_VERSION_MANIFEST",
    "BUCKET_NAME",
    "AWS_ENDPOINT_URL_DYNAMODB",
    "AWS_ENDPOINT_URL_LAMBDA",
    "AWS_ENDPOINT_URL_DATAZONE",
)


class TaskTableIsolationError(RuntimeError):
    """Dedicated and generic scan-task tables are not demonstrably separate."""


def ensure_task_table_isolation(
    dedicated: str,
    generic: str,
    *,
    describe_table: Callable[[str], None],
) -> None:
    """Refuse to start consumption unless the task-table split is demonstrable.

    ``describe_table`` must raise when the named table does not exist. The
    dedicated table has to exist (consumption without it cannot run) and the
    two names must differ — the equality case is exactly the shared-table
    race the design forbids: two worker populations competing on one
    unpartitioned task table and splitting by source afterwards.
    """
    if dedicated == generic:
        raise TaskTableIsolationError(
            f"SOURCE_SCAN_JOBS_TABLE ({dedicated!r}) equals GENERIC_SOURCE_SCAN_JOBS_TABLE: dedicated and "
            "generic workers would race on one unpartitioned task table. Point the SDM producer, the SDM "
            "worker and the generic assembly at separate tables, or leave SDM consumption off."
        )
    try:
        describe_table(dedicated)
    except Exception as exc:
        raise TaskTableIsolationError(
            f"dedicated scan-task table {dedicated!r} does not exist or is not describable: {exc}"
        ) from exc


def run_worker(worker: Any, stop_event: threading.Event, poll_interval: float) -> None:
    """Poll until ``stop_event`` is set, draining the task in flight first.

    ``poll_and_dispatch`` runs at most one job, synchronously, so a stop
    request raised mid-job still lets that job finish its native handler
    sequence; jobs never picked up remain in the dedicated table.
    """
    while not stop_event.is_set():
        ran = worker.poll_and_dispatch()
        if not ran:
            stop_event.wait(poll_interval)


def main() -> None:
    """Validate environment and isolation, register the factory slot, poll."""
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"sdm worker: missing required environment: {', '.join(missing)}")

    dedicated = os.environ["SOURCE_SCAN_JOBS_TABLE"]
    generic = os.environ["GENERIC_SOURCE_SCAN_JOBS_TABLE"]
    client = boto3_dynamodb_client()
    ensure_task_table_isolation(
        dedicated,
        generic,
        describe_table=lambda name: client.describe_table(TableName=name),
    )

    from sdm_connector.local_connector import register_local_connector

    # Exactly once, before any consumption: no task ever rewrites the mapping.
    register_local_connector()

    from scan_worker import POLL_INTERVAL_SECONDS, ScanWorker

    worker = ScanWorker(
        sources_table=os.environ["SOURCES_TABLE"],
        scan_jobs_table=dedicated,
    )
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    logger.info(
        "sdm_worker_started dedicated=%s generic=%s sources=%s registry=%s manifest=%s",
        dedicated,
        generic,
        os.environ["SOURCES_TABLE"],
        os.environ["SDM_CONNECTOR_REGISTRY"],
        os.environ["SDM_VERSION_MANIFEST"],
    )
    run_worker(worker, stop_event, POLL_INTERVAL_SECONDS)
    logger.info("sdm_worker_stopped drain_complete dedicated=%s", dedicated)


def boto3_dynamodb_client() -> Any:
    """A plain DynamoDB client for the startup table check (ambient endpoint)."""
    import boto3

    return boto3.client("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))


if __name__ == "__main__":
    main()
