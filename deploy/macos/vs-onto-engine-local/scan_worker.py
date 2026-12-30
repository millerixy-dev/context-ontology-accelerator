# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Local scan worker for vs-jdbc-source-local (design.md Decision 3, EP-3).

Replaces SQS + Step Functions for the self-hosted assembly: polls the
source-scan-jobs table for unfinished jobs (IN_PROGRESS / DISCOVERING /
ENRICHING), rebuilds the native state-machine discovery event from the
scan-job and source rows, and calls the UNMODIFIED native handlers in the
native status order — writing the scan-job statuses the state machine would
have written (``sources-stack.ts`` ``makeDbStatusUpdate``), since the handlers
themselves never write scan-job status:

    mark DISCOVERING → discovery_handler.handler(event)
    mark ENRICHING   → enrichment_handler.handler()   (env-assembled)
    mark COMPLETED

On a handler failure the native error chain already wrote source SCAN_FAILED
and the client-safe scan-job ``errorMessage``; the worker adds only the scan
job's ``FAILED`` status. The federation step is intentionally not executed
(Non-Goal): ``queryable`` stays ``false`` for JDBC sources, as natively before
federation. Sources with ``metadataEnrichmentEnabled=true`` are refused on the
native failure chain — no Bedrock call, no enrichment import.

DynamoDB access goes through the ambient endpoint chain
(``AWS_ENDPOINT_URL_DYNAMODB``), exactly like the native handlers'
``DynamoDBDAO``. Binds nothing; this is a polling loop, logs carry ids only.

SQS delivers each scan job once; this polling loop has no such delivery
guarantee, so a job is claimed with a conditional write before processing
(``claimedBy``/``claimedAt`` on the scan-job row): with several worker
processes polling the same table, exactly one wins the claim and the others
skip to the next job. A claim older than ``CLAIM_STALE_SECONDS`` belongs to
a worker that died mid-scan and is taken over, mirroring SQS's visibility
timeout.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

POLL_INTERVAL_SECONDS = float(os.getenv("SCAN_WORKER_POLL_INTERVAL", "3"))
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
CLAIM_STALE_SECONDS = int(os.getenv("SCAN_WORKER_CLAIM_STALE_SECONDS", "180"))

# Native schema field names (coa_sources.database.rescan_backup and
# sources_handler._PRE_SCAN_STATUS_FIELD); kept as literals so importing this
# module never imports native code.
PRE_SCAN_STATUS_FIELD = "preScanStatus"
BACKUP_SCAN_JOB_FIELD = "rescanBackupScanJob"

# Source-row statuses a database scan passes through before terminal: the
# re-scan trigger writes SCANNING when it takes the lock and the enrichment
# handler moves the row to ENRICHING.
_MID_SCAN_STATUSES = ("SCANNING", "ENRICHING")

REFUSAL_MESSAGE = (
    "Metadata enrichment is not supported in this self-hosted assembly: the source has "
    "metadataEnrichmentEnabled=true. Re-create or update the source with metadataEnrichmentEnabled=false."
)

logger = logging.getLogger("scan_worker")

DiscoveryHandler = Callable[[dict[str, Any], Any], dict[str, Any]]  # Lambda convention: (event, context)
EnrichmentHandler = Callable[[], None]


class ScanWorker:
    """Claim, run and advance one scan job at a time, in native status order."""

    def __init__(
        self,
        *,
        sources_table: str,
        scan_jobs_table: str,
        discovery: DiscoveryHandler | None = None,
        enrichment: EnrichmentHandler | None = None,
    ) -> None:
        """Bind the two ExtendDB tables; handlers default to the native modules."""
        self._sources = boto3.resource("dynamodb", region_name=AWS_REGION).Table(sources_table)
        self._scan_jobs = boto3.resource("dynamodb", region_name=AWS_REGION).Table(scan_jobs_table)
        self._discovery = discovery
        self._enrichment = enrichment
        self._in_flight: dict[str, float] = {}
        self._lock = threading.Lock()
        self._worker_id = f"worker-{uuid.uuid4()}"

    def poll_and_dispatch(self) -> bool:
        """Scan once for claimable jobs and process at most one; True when one ran."""
        rows = self._unfinished_scan_jobs()
        with self._lock:
            in_flight = set(self._in_flight)
        for item in rows:
            key_str = f"{item['PK']}#{item['SK']}"
            if key_str in in_flight:
                continue
            if not self._claim(item):
                continue
            self._process(item)
            return True
        return False

    def _claim(self, scan_job: dict[str, Any]) -> bool:
        """Atomically take one unfinished job, or report that another worker has it.

        The claimable read is not a claim: several worker processes poll the
        same table, so only the conditional write below — one winner per
        job — keeps a scan from running once per process and writing
        duplicated table assets. A claim past ``CLAIM_STALE_SECONDS`` is a
        worker that died mid-scan and is taken over.
        """
        now = datetime.now(UTC)
        try:
            self._scan_jobs.update_item(
                Key={"PK": str(scan_job["PK"]), "SK": str(scan_job["SK"])},
                UpdateExpression="SET claimedBy = :me, claimedAt = :now",
                ConditionExpression="attribute_not_exists(claimedBy) OR claimedAt <= :stale",
                ExpressionAttributeValues={
                    ":me": self._worker_id,
                    ":now": now.isoformat(),
                    ":stale": (now - timedelta(seconds=CLAIM_STALE_SECONDS)).isoformat(),
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def run_forever(self) -> None:
        """Poll until interrupted; the assembly's scan-worker process entry."""
        logger.info(
            "scan_worker_started sources=%s scan_jobs=%s poll_interval=%s",
            self._sources.table_name,
            self._scan_jobs.table_name,
            POLL_INTERVAL_SECONDS,
        )
        with suppress(KeyboardInterrupt):
            while True:
                ran = self.poll_and_dispatch()
                if not ran:
                    time.sleep(POLL_INTERVAL_SECONDS)

    def build_discovery_event(self, scan_job: dict[str, Any], source_item: dict[str, Any]) -> dict[str, Any]:
        """Rebuild the native state-machine discovery event from the persisted rows.

        ``isRescan`` / ``hadOpenRescan`` live only in the trigger-time message,
        never on the scan-job row, so a re-scan trigger's derivation
        (``sources_handler`` ``_rescan_origin``) is replicated from the source
        row — which at claim time is already mid-scan: the trigger wrote
        SCANNING and recorded the trigger-time origin in ``preScanStatus``, so
        the origin is read from there (see ``_rescan_origin``); a first scan
        (``triggerType=INITIAL``) is always false/false.
        """
        source_id = str(scan_job.get("sourceId", ""))
        namespace_id = str(scan_job.get("namespaceId", ""))
        scan_job_sk = str(scan_job.get("SK", ""))
        status = str(source_item.get("status", ""))
        is_rescan, had_open_rescan = False, False
        if str(scan_job.get("triggerType", "INITIAL")) != "INITIAL":
            origin = self._rescan_origin(source_item)
            is_rescan = origin in ("APPROVED", "RESCAN_REVIEW")
            # The trigger drops the backup marker only when it starts from
            # APPROVED, so a mid-scan row that still carries it began from a
            # failed re-scan of an approved source.
            had_open_rescan = origin == "RESCAN_REVIEW" or (
                status in ("SCAN_FAILED", *_MID_SCAN_STATUSES)
                and origin == "APPROVED"
                and bool(source_item.get(BACKUP_SCAN_JOB_FIELD))
            )
        return {
            "datasourceId": f"DS#{source_id}",
            "sourceId": source_id,
            "scanJobId": f"SCAN#{uuid.uuid4()}",
            "scanJobPK": str(scan_job.get("PK", f"SRC#{source_id}")),
            "scanJobSK": scan_job_sk,
            "namespaceId": namespace_id,
            "namespaceLanguage": str(scan_job.get("namespaceLanguage", "") or ""),
            "scanType": str(scan_job.get("scanType", "full")),
            "isRescan": "true" if is_rescan else "false",
            "hadOpenRescan": "true" if had_open_rescan else "false",
        }

    def mark_scan_job(self, scan_job_key: dict[str, str], status: str, extra: dict[str, Any] | None = None) -> None:
        """Write the state machine's scan-job status ({status, updatedAt})."""
        fields: dict[str, Any] = {"status": status, "updatedAt": datetime.now(UTC).isoformat()}
        if extra:
            fields.update(extra)
        self._scan_jobs.update_item(
            Key=dict(scan_job_key),
            UpdateExpression=self._set_expression(fields),
            ExpressionAttributeNames={f"#{name}": name for name in fields},
            ExpressionAttributeValues={f":{name}": value for name, value in fields.items()},
        )

    @staticmethod
    def _set_expression(fields: dict[str, Any]) -> str:
        return "SET " + ", ".join(f"#{name} = :{name}" for name in fields)

    def _unfinished_scan_jobs(self) -> list[dict[str, Any]]:
        """All scan jobs not yet terminal, newest first."""
        rows: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "FilterExpression": "#st IN (:in_progress, :discovering, :enriching)",
            "ExpressionAttributeNames": {"#st": "status"},
            "ExpressionAttributeValues": {
                ":in_progress": "IN_PROGRESS",
                ":discovering": "DISCOVERING",
                ":enriching": "ENRICHING",
            },
        }
        while True:
            page = self._scan_jobs.scan(**kwargs)
            rows.extend(page.get("Items", []))
            start_key = page.get("LastEvaluatedKey")
            if not start_key:
                break
            kwargs["ExclusiveStartKey"] = start_key
        rows.sort(key=lambda item: str(item.get("SK", "")), reverse=True)
        return rows

    @staticmethod
    def _rescan_origin(source_item: dict[str, Any]) -> str:
        """Status the source was in before the scans now being retried began.

        For any terminal status but SCAN_FAILED that is the current status. A
        claimed re-scan row is mid-scan: the trigger moved the row to SCANNING
        and recorded the trigger-time origin in ``preScanStatus`` in the same
        write, so mid-scan rows answer from there — reading the live status
        would classify every re-scan as a first scan. A SCAN_FAILED source
        answers with the origin the failed run recorded, because a failed
        re-scan of an approved source leaves its curated assets live and must
        not be retried as a first scan. A row that failed before the origin was
        recorded falls back to ``tablesApproved``: above zero means an approved
        source's re-scan failed, so it is treated as APPROVED.
        """
        status = str(source_item.get("status", ""))
        if status not in ("SCAN_FAILED", *_MID_SCAN_STATUSES):
            return status
        recorded = source_item.get(PRE_SCAN_STATUS_FIELD)
        if recorded:
            return str(recorded)
        if status in _MID_SCAN_STATUSES:
            return status
        try:
            tables_approved = int(source_item.get("tablesApproved") or 0)
        except (TypeError, ValueError):
            tables_approved = 0
        return "APPROVED" if tables_approved > 0 else status

    def _process(self, scan_job: dict[str, Any]) -> None:
        """Run one scan job through the native handler order, or fail it."""
        scan_job_key = {"PK": str(scan_job["PK"]), "SK": str(scan_job["SK"])}
        key_str = f"{scan_job_key['PK']}#{scan_job_key['SK']}"
        with self._lock:
            self._in_flight[key_str] = time.monotonic()
        try:
            namespace_id = str(scan_job.get("namespaceId", ""))
            source_id = str(scan_job.get("sourceId", ""))
            source_key = {"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"}
            source_item = self._sources.get_item(Key=source_key).get("Item")
            if not source_item:
                raise ValueError(f"Data source not found: DS#{source_id}")

            event = self.build_discovery_event(scan_job, source_item)
            self.mark_scan_job(scan_job_key, "DISCOVERING")

            discovery_result = self._discovery_handler()(event, None)

            self.mark_scan_job(scan_job_key, "ENRICHING")
            self._advance_enrichment(source_key, event, discovery_result)
            self.mark_scan_job(scan_job_key, "COMPLETED")
            logger.info(
                "scan_job_completed datasource=%s scan_job_sk=%s tables=%s",
                event["datasourceId"],
                event["scanJobSK"],
                discovery_result.get("tablesDiscovered"),
            )
        except _EnrichmentRefused as exc:
            logger.warning("scan_job_refused %s", exc)
            self.mark_scan_job(scan_job_key, "FAILED", {"errorMessage": REFUSAL_MESSAGE})
        except Exception:
            # The native handlers' failure paths already wrote source SCAN_FAILED
            # and the client-safe scan-job errorMessage; add only the status.
            logger.exception("scan_job_failed pk=%s sk=%s", scan_job_key["PK"], scan_job_key["SK"])
            self.mark_scan_job(scan_job_key, "FAILED")
        finally:
            with self._lock:
                self._in_flight.pop(key_str, None)

    def _discovery_handler(self) -> DiscoveryHandler:
        """The injected handler, or the unmodified native discovery module's."""
        if self._discovery is None:
            from coa_sources.database.pipeline.discovery_handler import handler

            self._discovery = handler
        return self._discovery

    def _enrichment_handler(self) -> EnrichmentHandler:
        """The injected handler, or the unmodified native enrichment module's."""
        if self._enrichment is None:
            from coa_sources.database.pipeline.enrichment_handler import handler

            self._enrichment = handler
        return self._enrichment

    def _advance_enrichment(
        self, source_key: dict[str, str], event: dict[str, Any], discovery_result: dict[str, Any]
    ) -> None:
        """The enrichment step: refuse enabled sources, else run the native branch."""
        source_item = self._sources.get_item(Key=source_key).get("Item")
        if not source_item:
            raise ValueError(f"Source record not found: {source_key}")
        if bool(source_item.get("metadataEnrichmentEnabled", True)):
            # Assembly constraint (design Decision 3): refuse on the native
            # failure chain instead of importing or calling anything Bedrock.
            self._mark_source_scan_failed(source_key, str(event["scanJobSK"]))
            raise _EnrichmentRefused(f"{event['datasourceId']}: {REFUSAL_MESSAGE}")

        scan_job_id = str(event["scanJobId"])
        env = {
            "DATASOURCE_ID": str(event["datasourceId"]),
            "SCAN_JOB_ID": scan_job_id,
            "SCAN_JOB_SK": str(event["scanJobSK"]),
            "NAMESPACE_ID": str(event["namespaceId"]),
            "NAMESPACE_LANGUAGE": str(event["namespaceLanguage"]),
            "SCAN_TYPE": str(event["scanType"]),
            "IS_RESCAN": str(event["isRescan"]),
            "RESCAN_REVIEW_NEEDED": str(discovery_result.get("reviewNeeded", "true")),
        }
        missing = [name for name in ("SMUS_DOMAIN_ID", "NAMESPACES_TABLE") if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"Missing worker environment: {', '.join(missing)}")

        saved = {name: os.environ.get(name) for name in env}
        os.environ.update(env)
        try:
            self._enrichment_handler()()
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def _mark_source_scan_failed(self, source_key: dict[str, str], scan_job_sk: str) -> None:
        """The native enrichment failure-path write (unfenced, conditional)."""
        self._sources.update_item(
            Key=source_key,
            UpdateExpression="SET #st = :failed, #lsj = :sk, #lsa = :now",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#st": "status", "#lsj": "lastScanJobId", "#lsa": "lastScanAt"},
            ExpressionAttributeValues={
                ":failed": "SCAN_FAILED",
                ":sk": scan_job_sk,
                ":now": datetime.now(UTC).isoformat(),
            },
        )


class _EnrichmentRefused(Exception):
    """A source the assembly must not enrich; ``str()`` is the client-safe text."""


REQUIRED_ENV = ("SOURCES_TABLE", "SOURCE_SCAN_JOBS_TABLE", "NAMESPACES_TABLE", "SMUS_DOMAIN_ID")


def main() -> None:
    """Fail fast on missing assembly env, then poll forever."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(message)s")
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"scan_worker missing required environment: {', '.join(missing)}")
    worker = ScanWorker(
        sources_table=os.environ["SOURCES_TABLE"],
        scan_jobs_table=os.environ["SOURCE_SCAN_JOBS_TABLE"],
    )
    worker.run_forever()


if __name__ == "__main__":
    main()
