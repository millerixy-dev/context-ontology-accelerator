# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Native discovery flow over the SDM connector (VS-SDM-02 task 2.2).

The REAL native ``discovery_handler`` runs end-to-end: secret binding (no-op —
an SDM source carries no credential secret), the native ARN tag re-check
against a moto Lambda function, the factory-dispatched ``LocalCustomConnector``
over the loopback SDM metadata API, the REAL ``write_to_datazone`` and
``read_assets_for_datasource`` against one in-process store (their client
factories are pointed at :class:`vs_sdm_02_harness.FakeDataZone`), moto
DynamoDB/S3, and the local ``ScanWorker`` driving the native status order.

The module-level environment must exist BEFORE ``discovery_handler`` is
imported — the handler bakes its table names at import time. What is pinned:
a first scan stays unqueryable, a duplicate run revises instead of
duplicating, re-scan diffs are visible with the approved baseline backed up,
steward edits and approved versions survive the merge, concurrent claims run
the scan once, and revocation / interface failures fail the scan with
client-safe errors.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from coa_common.domain_models import DiscoveredMetadata
from moto import mock_aws

pytestmark = pytest.mark.unit

os.environ["MOTO_ACCOUNT_ID"] = "000000000000"
os.environ["AWS_REGION"] = "us-east-1"
os.environ["RESOURCE_PREFIX"] = "vs"
os.environ["SOURCES_TABLE"] = "vs-sdm02-sources"
os.environ["SOURCE_SCAN_JOBS_TABLE"] = "vs-sdm02-scan-jobs"
os.environ["NAMESPACES_TABLE"] = "vs-sdm02-namespaces"
os.environ["SMUS_DOMAIN_ID"] = "dz-sdm02"
os.environ["BUCKET_NAME"] = "vs-sdm02-backup"

# isort: off

from coa_common.metadata_store import reader as metadata_reader  # noqa: E402
from coa_common.metadata_store.reader import read_assets_for_datasource  # noqa: E402
from coa_sources.database import metadata_writer  # noqa: E402
from coa_sources.database.connectors.athena_catalog import derive_catalog_name  # noqa: E402
from coa_sources.database.metadata_writer import write_to_datazone  # noqa: E402
from coa_sources.database.pipeline import discovery_handler  # noqa: E402
from coa_sources.database.rescan_backup import backup_s3_key  # noqa: E402
from vs_sdm_02_harness import (  # noqa: E402
    ARN,
    CODE,
    DATABASE,
    METADATA_VALUE,
    NS,
    SRC,
    FakeDataZone,
    FixtureServer,
    load_scan_worker,
)

# isort: on

SK = "2026-12-26T00:00:00.000000Z"
SK2 = "2026-12-26T01:00:00.000000Z"
PROJECT_ID = "proj-sdm02"
OTHER_NS = "22222222-2222-4222-8222-222222222222"
TAG_KEY = "coa:namespace"


def _drifted_outputs() -> dict[str, Any]:
    """The v3 outputs with a renamed column and a changed type."""
    outputs = FixtureServer.fixture("outputs")
    for field in outputs["fields"]:
        if field["name"] == "materials_name":
            field["name"] = "materials_name_cn"
        if field["name"] == "copy_cnt":
            field["dataType"] = "INT"
    return outputs


class _NoopEnrichment:
    """Records the enrichment env the worker assembled; does nothing else."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def __call__(self) -> None:
        tracked = ("DATASOURCE_ID", "IS_RESCAN", "RESCAN_REVIEW_NEEDED")
        self.calls.append({name: os.environ.get(name, "") for name in tracked})


@pytest.fixture()
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Moto backend, loopback SDM API, fake DataZone store and a registered connector.

    One store per test: the first scan's writes are exactly what a re-scan
    reads, through the real writer and reader code.
    """
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("PROJECT_ACCESS_ROLE_ARN", raising=False)
    monkeypatch.setenv("SDM_VERSION_MANIFEST", str(tmp_path / "manifest.json"))
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)

    server = FixtureServer()
    server.serve_canonical()

    registry_path = tmp_path / "sdm-registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-gz": {
                        "type": "sdm",
                        "arn": ARN,
                        "endpoint": server.endpoint,
                        "database": DATABASE,
                        "namespaces": [NS],
                        "metadataCredentialRef": "sdm-metadata",
                        "models": [CODE],
                        "tables": ["item_material_requirement"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(registry_path))

    from coa_sources.database.connectors import CONNECTOR_REGISTRY
    from sdm_connector.local_connector import register_local_connector

    factory_snapshot = dict(CONNECTOR_REGISTRY)
    handler_singletons = (discovery_handler._ds_dao, discovery_handler._scan_dao, discovery_handler._ns_dao)
    enrichment = _NoopEnrichment()

    with mock_aws():
        register_local_connector()
        fake = FakeDataZone()
        monkeypatch.setattr(metadata_writer, "SMUSClient", lambda **_kwargs: fake)
        monkeypatch.setattr(metadata_reader, "_client", lambda domain_id, session_name: fake)

        resource = boto3.resource("dynamodb", region_name="us-east-1")
        key_schema = [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ]
        for table_name in ("vs-sdm02-sources", "vs-sdm02-scan-jobs", "vs-sdm02-namespaces"):
            resource.create_table(
                TableName=table_name,
                KeySchema=key_schema,
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        resource.Table("vs-sdm02-namespaces").put_item(
            Item={"PK": f"NS#{NS}", "SK": "METADATA", "dataZoneProjectId": PROJECT_ID}
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=os.environ["BUCKET_NAME"])

        lam = boto3.client("lambda", region_name="us-east-1")
        boto3.client("iam", region_name="us-east-1").create_role(
            RoleName="scan",
            AssumeRolePolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"Service": "lambda.amazonaws.com"},
                            "Action": "sts:AssumeRole",
                        }
                    ],
                }
            ),
        )
        lam.create_function(
            FunctionName="sdm-gz",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/scan",
            Handler="index.handler",
            Code={"ZipFile": b"def handler(event, context):\n    return {}\n"},
            Tags={TAG_KEY: NS},
        )

        scan_worker_mod = load_scan_worker()
        worker = scan_worker_mod.ScanWorker(
            sources_table="vs-sdm02-sources",
            scan_jobs_table="vs-sdm02-scan-jobs",
            discovery=discovery_handler.handler,
            enrichment=enrichment,
        )

        bundle = SimpleNamespace(
            resource=resource,
            server=server,
            fake=fake,
            worker=worker,
            enrichment=enrichment,
            registry_path=registry_path,
        )
        try:
            yield bundle
        finally:
            CONNECTOR_REGISTRY.clear()
            CONNECTOR_REGISTRY.update(factory_snapshot)
            discovery_handler._ds_dao, discovery_handler._scan_dao, discovery_handler._ns_dao = handler_singletons
    server.close()


def _seed_source(resource: Any, *, status: str = "SCANNING", tables_approved: int = 0, **extra: Any) -> None:
    item: dict[str, Any] = {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "sourceId": SRC,
        "namespaceId": NS,
        "sourceType": "DATABASE",
        "sourceSubType": "CUSTOM_CONNECTOR",
        "status": status,
        "metadataEnrichmentEnabled": False,
        "tablesApproved": tables_approved,
        "athenaDataCatalogName": derive_catalog_name(SRC),
        "configuration": {
            "connectorFunctionArn": ARN,
            "databaseName": DATABASE,
            "tableFilter": "item_material_requirement",
        },
    }
    item.update(extra)
    resource.Table("vs-sdm02-sources").put_item(Item=item)


def _seed_scan_job(resource: Any, sk: str = SK, *, trigger: str = "INITIAL") -> None:
    resource.Table("vs-sdm02-scan-jobs").put_item(
        Item={
            "PK": f"SRC#{SRC}",
            "SK": sk,
            "sourceId": SRC,
            "namespaceId": NS,
            "namespaceLanguage": "zh",
            "status": "IN_PROGRESS",
            "scanType": "full",
            "triggerType": trigger,
            "createdAt": sk,
        }
    )


def _source_row(resource: Any) -> dict[str, Any]:
    return resource.Table("vs-sdm02-sources").get_item(Key={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"})["Item"]


def _scan_job_row(resource: Any, sk: str = SK) -> dict[str, Any]:
    return resource.Table("vs-sdm02-scan-jobs").get_item(Key={"PK": f"SRC#{SRC}", "SK": sk})["Item"]


def _live_tables(fake: FakeDataZone) -> list[Any]:
    return read_assets_for_datasource(os.environ["SMUS_DOMAIN_ID"], PROJECT_ID, f"DS#{SRC}")


def _approve_as_steward(fake: FakeDataZone, *, note: str | None = "steward note on materials") -> None:
    """Simulate the steward approving the discovered table, optionally editing
    the description.

    The edit goes through the real writer (search → revise) so the merge below
    reads exactly what a real review flow would have left behind. The adapter
    stamps descriptions DETERMINISTIC (source-derived), so a steward note that
    differs from the source text is real drift to the native diff — a no-drift
    re-scan approves with the discovered description kept (``note=None``).
    """
    (table,) = _live_tables(fake)
    if note is not None:
        table.business_metadata.description = note
        table.business_metadata.enrichment_source = "STEWARD_EDITED"
    table.business_metadata.review_status = "APPROVED"
    result = write_to_datazone(
        domain_id=os.environ["SMUS_DOMAIN_ID"],
        project_id=PROJECT_ID,
        metadata=DiscoveredMetadata(tables=[table]),
        data_source_id=f"DS#{SRC}",
    )
    assert result == {"assets_created": 0, "assets_revised": 1}


def _run_worker(bundle: Any) -> None:
    """One worker poll: claim one job and drive it to completion."""
    assert bundle.worker.poll_and_dispatch() is True


def _approve_source(resource: Any) -> None:
    """What the enrichment container does after a clean first scan: APPROVED."""
    resource.Table("vs-sdm02-sources").update_item(
        Key={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"},
        UpdateExpression="SET #st = :approved",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":approved": "APPROVED"},
    )


def test_first_scan_discovers_the_model_and_stays_unqueryable(stack: Any) -> None:
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)

    _run_worker(stack)

    scan_job = _scan_job_row(stack.resource)
    assert scan_job["status"] == "COMPLETED"
    assert scan_job["tablesDiscovered"] == 1
    assert scan_job["columnsDiscovered"] == 40
    assert scan_job["claimedBy"] == stack.worker._worker_id
    source = _source_row(stack.resource)
    assert source["tablesDiscovered"] == 1
    assert source["discoveredSchemas"] == [DATABASE]
    # A custom-connector source is never queryable: only GLUE_DATABASE sources
    # get the flag at discovery, and nothing here writes it.
    assert "queryable" not in source
    (table,) = _live_tables(stack.fake)
    assert table.name == "item_material_requirement"
    assert len(table.columns) == 40
    # The asset identity the writer deduplicates on; the round-tripped hash is
    # empty by design (re-scan recomputes it from the persisted columns).
    assert next(iter(stack.fake.assets.values()))["name"] == f"DS#{SRC}:{DATABASE}.item_material_requirement"
    assert table.business_metadata.review_status == "PENDING_REVIEW"
    assert stack.enrichment.calls[0]["DATASOURCE_ID"] == f"DS#{SRC}"


def test_duplicate_scan_run_revises_instead_of_duplicating(stack: Any) -> None:
    """A re-delivered scan of an already-scanned source must not create a
    second asset: the real writer's create-vs-revise decision deduplicates."""
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)
    event = stack.worker.build_discovery_event(_scan_job_row(stack.resource), _source_row(stack.resource))

    first = discovery_handler.handler(event, None)
    assert first["assetsCreated"] == 1
    second = discovery_handler.handler(event, None)
    assert second["assetsCreated"] == 0
    assert second["tablesDiscovered"] == 1
    assert len(stack.fake.assets) == 1


def test_rescan_diffs_are_visible_and_backed_up(stack: Any) -> None:
    """A column rename and a type change show as one modified table, the
    approved pre-image is backed up to S3, and the merged write carries the
    steward's text while resetting only what changed."""
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)
    _run_worker(stack)
    _approve_as_steward(stack.fake)
    _approve_source(stack.resource)
    _seed_scan_job(stack.resource, SK2, trigger="MANUAL")
    stack.server.serve("outputs", _drifted_outputs())

    event = stack.worker.build_discovery_event(_scan_job_row(stack.resource, SK2), _source_row(stack.resource))
    assert event["isRescan"] == "true"
    assert event["hadOpenRescan"] == "false"
    result = discovery_handler.handler(event, None)

    assert result["tablesDiscovered"] == 1
    assert result["columnsDiscovered"] == 40
    assert result["reviewNeeded"] == "true"
    source = _source_row(stack.resource)
    # The one approved table is modified, so nothing stays approved.
    assert source["tablesApproved"] == 0
    assert source["rescanBackupScanJob"] == SK2
    assert "queryable" not in source

    s3 = boto3.client("s3", region_name="us-east-1")
    blob = json.loads(
        s3.get_object(Bucket=os.environ["BUCKET_NAME"], Key=backup_s3_key(SRC))["Body"].read().decode("utf-8")
    )
    assert blob["scan_job_sk"] == SK2
    assert blob["modified_backup"] and set(blob["modified_backup"]) == {f"{DATABASE}.item_material_requirement"}
    assert blob["added_tables"] == [] and blob["removed_tables"] == []

    (merged,) = _live_tables(stack.fake)
    names = {c.name for c in merged.columns}
    assert "materials_name_cn" in names  # renamed column discovered
    assert "materials_name" in names  # removed-from-source columns are carried, never deleted
    assert next(c for c in merged.columns if c.name == "copy_cnt").data_type == "INT"
    # The steward's approved table note survives the merge; approval resets for
    # re-review, and provenance stays steward-owned.
    assert merged.business_metadata.description == "steward note on materials"
    assert merged.business_metadata.review_status == "PENDING_REVIEW"
    assert merged.business_metadata.enrichment_source == "STEWARD_EDITED"


def test_no_drift_rescan_needs_no_review(stack: Any) -> None:
    """An unchanged re-scan of an approved source carries nothing to review:
    unchanged assets are not rewritten and no backup is written."""
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)
    _run_worker(stack)
    _approve_as_steward(stack.fake, note=None)
    _approve_source(stack.resource)
    _seed_scan_job(stack.resource, SK2, trigger="MANUAL")

    event = stack.worker.build_discovery_event(_scan_job_row(stack.resource, SK2), _source_row(stack.resource))
    assert event["isRescan"] == "true"
    result = discovery_handler.handler(event, None)
    assert result["reviewNeeded"] == "false"
    assert result["assetsCreated"] == 0
    assert _source_row(stack.resource)["tablesApproved"] == 1
    # Unchanged assets are not rewritten: the steward's approval survives intact
    # and the source-derived description stays exactly as discovered.
    (live,) = _live_tables(stack.fake)
    assert live.business_metadata.review_status == "APPROVED"
    assert live.business_metadata.enrichment_source == "DETERMINISTIC"

    s3 = boto3.client("s3", region_name="us-east-1")
    assert s3.list_objects_v2(Bucket=os.environ["BUCKET_NAME"]).get("KeyCount", 0) == 0


def test_open_review_rescan_diffs_against_the_backup_baseline(stack: Any) -> None:
    """While a prior re-scan sits un-approved, the next one reconstructs the
    approved baseline from the S3 blob, not from the interim merge."""
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)
    _run_worker(stack)
    _approve_as_steward(stack.fake)
    _approve_source(stack.resource)
    stack.server.serve("outputs", _drifted_outputs())
    _seed_scan_job(stack.resource, SK2, trigger="MANUAL")
    event = stack.worker.build_discovery_event(_scan_job_row(stack.resource, SK2), _source_row(stack.resource))
    discovery_handler.handler(event, None)

    # Enrichment would park the source in RESCAN_REVIEW; do that, then re-scan
    # again with the same drift still open.
    stack.resource.Table("vs-sdm02-sources").update_item(
        Key={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"},
        UpdateExpression="SET #st = :review",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":review": "RESCAN_REVIEW"},
    )
    sk3 = "2026-12-26T02:00:00.000000Z"
    _seed_scan_job(stack.resource, sk3, trigger="MANUAL")
    event3 = stack.worker.build_discovery_event(_scan_job_row(stack.resource, sk3), _source_row(stack.resource))
    assert event3["hadOpenRescan"] == "true"
    result3 = discovery_handler.handler(event3, None)

    assert result3["reviewNeeded"] == "true"
    s3 = boto3.client("s3", region_name="us-east-1")
    blob = json.loads(
        s3.get_object(Bucket=os.environ["BUCKET_NAME"], Key=backup_s3_key(SRC))["Body"].read().decode("utf-8")
    )
    # The new backup carries the summary saved BEFORE the still-open run changed
    # anything (the first scan's), so a reject restores the pre-rescan state —
    # not the open run's own counts.
    assert blob["scan_job_sk"] == sk3
    assert blob["source_summary"]["lastScanJobId"] == SK
    assert blob["source_summary"]["tablesApproved"] == "0"  # DDB number round-trips as a string


def test_concurrent_rescan_is_claimed_once(stack: Any) -> None:
    """Two workers polling the same dedicated table: one claim, one scan, no
    duplicated asset writes."""
    calls: list[dict[str, Any]] = []
    real_handler = discovery_handler.handler

    def counting(event: dict[str, Any], context: Any) -> dict[str, Any]:
        calls.append(event)
        return real_handler(event, context)

    stack.worker._discovery = counting
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)

    rival = load_scan_worker().ScanWorker(
        sources_table="vs-sdm02-sources",
        scan_jobs_table="vs-sdm02-scan-jobs",
        discovery=counting,
        enrichment=_NoopEnrichment(),
    )
    assert stack.worker.poll_and_dispatch() is True
    assert rival.poll_and_dispatch() is False
    assert len(calls) == 1
    assert _scan_job_row(stack.resource)["claimedBy"] == stack.worker._worker_id
    assert len(stack.fake.assets) == 1


def test_revocation_fails_the_scan_and_clears_queryable(stack: Any) -> None:
    """Unbinding the connector's namespace tag takes effect at the next scan:
    the native re-check refuses, the scan fails with the steward-facing
    command, and the source stops being routable."""
    lam = boto3.client("lambda", region_name="us-east-1")
    lam.tag_resource(
        Resource=ARN,
        Tags={TAG_KEY: OTHER_NS},
    )
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)

    _run_worker(stack)

    scan_job = _scan_job_row(stack.resource)
    assert scan_job["status"] == "FAILED"
    assert scan_job["errorMessageClientSafe"] is True
    message = scan_job["errorMessage"]
    assert NS in message and TAG_KEY in message
    assert "000000000000" not in message and "arn:aws" not in message
    source = _source_row(stack.resource)
    assert source["status"] == "SCAN_FAILED"
    assert source["queryable"] is False
    assert stack.fake.assets == {}


def test_interface_failure_reports_its_stage_and_stays_client_safe(stack: Any) -> None:
    """An SDM contract failure fails the scan; the stored message names the
    failing stage and carries no endpoint, account or credential."""
    stack.server.serve("outputs", {"message": "internal error"}, status=500)
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)

    _run_worker(stack)

    scan_job = _scan_job_row(stack.resource)
    assert scan_job["status"] == "FAILED"
    message = scan_job["errorMessage"]
    assert "stage 'outputs'" in message
    assert "HTTP 500" in message
    assert "127.0.0.1" not in message
    assert "000000000000" not in message
    assert METADATA_VALUE not in message
    assert _source_row(stack.resource)["status"] == "SCAN_FAILED"


def test_required_input_refusal_names_its_stage(stack: Any) -> None:
    """A model whose required input is unbound fails the scan at the inputs
    stage; the version manifest is untouched."""
    inputs = FixtureServer.fixture("inputs")
    inputs["inputs"] = [{"name": "materials_id", "required": True}]
    stack.server.serve("inputs", inputs)
    _seed_source(stack.resource)
    _seed_scan_job(stack.resource)

    _run_worker(stack)

    scan_job = _scan_job_row(stack.resource)
    assert scan_job["status"] == "FAILED"
    assert "stage 'inputs'" in scan_job["errorMessage"]
    manifest_path = os.environ["SDM_VERSION_MANIFEST"]
    assert not Path(manifest_path).exists()
