# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-ONTOLOGY-012 task 4.1 acceptance drivers: table bootstrap and candidate publication.

The console chain (create → scan → table review → induce → review → accept →
publish → deploy) runs in the browser with real Keycloak identities; this
script assembles the two connector-side steps the native architecture keeps
out of the console:

* ``ensure`` creates the two ISOLATED acceptance tables the dedicated SDM
  entry and its worker consume (task 4.2). The source row and the scan job
  rows are NOT written here: the console creates the source through the
  dispatch + dedicated entry (task 4.3 forbids pre-provisioned sources), so
  the driver only guarantees the tables exist before that flow starts.
* ``bind --source-id <uuid>`` verifies key evidence against one real
  authorized read of the model, stages the composite key and publishes the
  reviewed candidate into the binding manifest the TTL release builder reads
  (``SDM_BINDING_MANIFEST``). It refuses unless the steward has already
  approved the scanned table in the console — the approved-only catalog
  projection is where that decision shows up — and unless the dedicated
  worker recorded a COMPLETED scan job for that source.

The scan itself needs no custom code: ``sdm_connector.worker_entry`` (the
dedicated SDM worker, VS-SDM-02) polls the dedicated table with the local
connector registered, and the Lambda/Athena management compatibility endpoint
(VS-SDM-01) serves the namespace-tag check the discovery pipeline performs.
Both run from the stack script (``sdm-entry`` / ``sdm-worker``); nothing here
re-implements them.

Run from the repository root with the engine stack up (ExtendDB, DataZone,
data catalog, Lambda/Athena management endpoint):

    uv run python scripts/vs_ontology_012_real_scan.py ensure
    uv run python scripts/vs_ontology_012_real_scan.py bind --source-id <uuid>

Evidence lands under /tmp/onto012/evidence/ and stays desensitized: digests,
counts and column names, never business cells.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

STATE_DIR = Path.home() / ".coa-vs-onto-engine-local"
CREDENTIALS = Path.home() / ".config/coa/regression/sdm/credentials.env"
WORK_DIR = Path("/tmp/onto012")
EVIDENCE_DIR = WORK_DIR / "evidence"
VERSION_MANIFEST = WORK_DIR / "manifest.json"
BINDING_MANIFEST = WORK_DIR / "binding-manifest.json"
DEPLOYED_BINDING_MANIFEST = STATE_DIR / "sdm-binding-manifest.json"

# Namespace "Ontology Local A": the acceptance namespace whose ontology prefix
# is confirmed to http://coa.local/pc# (the console induce reuses it, so the
# candidate and the published artifacts share one vocabulary).
NS = "33333333-3333-4333-8333-333333333333"
ONTOLOGY_PREFIX = "http://coa.local/pc#"
DATABASE = "sdm_gz"
G_VIEW, G_CODE = "S00017G", "item_impl_detail"
G_TABLE_ID = f"{DATABASE}.{G_CODE}"

SCAN_JOBS_TABLE = "vs-onto-012-sdm-scan-jobs"
CATALOGS_TABLE = "vs-onto-012-sdm-connector-catalogs"


def assemble_env() -> None:
    """Pin every SDK client to the stack's compatibility endpoints before any
    native or connector module loads — the pipeline bakes table names and the
    prefix at import time."""
    values = {
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_ENDPOINT_URL_DYNAMODB": "http://127.0.0.1:18080",
        "AWS_ENDPOINT_URL_DATAZONE": "http://127.0.0.1:8340",
        "AWS_ENDPOINT_URL_LAMBDA": "http://127.0.0.1:8343",
        "AWS_ENDPOINT_URL_ATHENA": "http://127.0.0.1:8343",
        "RESOURCE_PREFIX": "vs-onto-engine-local-",
        "SOURCES_TABLE": "vs-onto-engine-local-sources",
        "NAMESPACES_TABLE": "vs-onto-engine-local-namespaces",
        "SMUS_DOMAIN_ID": "coa-local-domain",
        "ALLOWED_ORIGIN": "http://127.0.0.1:5173",
        "SDM_VERSION_MANIFEST": str(VERSION_MANIFEST),
        "SDM_CONNECTOR_REGISTRY": str(WORK_DIR / "sdm-registry.json"),
        "SDM_CREDENTIAL_SDM_SERVICE": _read_service_key()[1],
    }
    for name, value in values.items():
        os.environ[name] = value
    for name in ("NO_PROXY", "no_proxy"):
        loopback = "127.0.0.1,localhost"
        os.environ[name] = f"{os.environ[name]},{loopback}" if os.environ.get(name) else loopback
    for path in (
        str(REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"),
        str(REPO_ROOT / "deploy" / "shared" / "sdm-connector"),
        str(REPO_ROOT / "scripts"),
        str(REPO_ROOT / "tests" / "unit"),
    ):
        if path not in sys.path:
            sys.path.insert(0, path)


def _read_endpoint() -> str:
    endpoint = ""
    for line in CREDENTIALS.read_text(encoding="utf-8").splitlines():
        if line.startswith("SDM_ENDPOINT="):
            endpoint = line.split("=", 1)[1].strip().strip('"')
    if not endpoint:
        raise SystemExit(f"credentials file is missing SDM_ENDPOINT: {CREDENTIALS}")
    return endpoint


def _read_service_key() -> tuple[str, str]:
    """The trusted connector's endpoint and sk secret (published external face).

    The 2026-12-29 upstream release serves published metadata and queries on
    the bare ``/v1/views/{code}`` face authenticated by the Studio API key;
    the user JWT in ``credentials.env`` only serves the console face and
    expires hourly, so acceptance runs read through the sk key instead.
    """
    entry = (
        json.loads((Path.home() / ".config/coa/regression/sdm/api-keys.json").read_text(encoding="utf-8")).get(
            "sdm-query"
        )
        or {}
    )
    ak, sk = str(entry.get("ak") or ""), str(entry.get("sk") or "")
    if not ak.startswith("apk_") or not sk.startswith("sk_"):
        raise SystemExit(f"api-keys.json is missing a valid apk_/sk_ pair: {CREDENTIALS.parent / 'api-keys.json'}")
    return ak, sk


def fetch_real_rows_external(code: str) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """One authorized read of the published model's complete result over the
    external query face (``POST /v1/views/{code}/query``, Studio API key).

    Same completeness contract as the SDM-09 runner's console read: the
    declared row count must match the returned rows and the single page must
    not be the limit cap. Values stay in-process: evidence records counts and
    column names, never business cells.
    """
    import urllib.request

    endpoint, sk = _read_endpoint(), _read_service_key()[1]
    request = urllib.request.Request(
        f"{endpoint.rstrip('/')}/v1/views/{code}/query",
        data=json.dumps({"params": {}, "page": 1, "page_size": 500}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {sk}"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=90) as response:
        payload = json.loads(response.read().decode("utf-8"))
    assert isinstance(payload, dict), "query response is not a JSON object"
    raw_columns = payload.get("columns")
    raw_rows = payload.get("rows")
    row_count = payload.get("row_count")
    assert isinstance(raw_columns, list) and all(isinstance(c, str) for c in raw_columns), "columns are not strings"
    assert isinstance(raw_rows, list), "rows are not an array"
    assert isinstance(row_count, int), "row_count is not an integer"
    assert row_count == len(raw_rows), "result read is not the complete row set"
    assert row_count < 500, "limit hit: the read is a capped page, not the complete result"
    rows = [dict(zip(raw_columns, row, strict=True)) for row in raw_rows]
    return rows, {"rowCount": row_count, "columns": raw_columns}


def write_evidence(name: str, payload: dict[str, Any]) -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / name).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[evidence] wrote {name}", flush=True)


def cmd_ensure() -> None:
    """Create the two isolated acceptance tables (dedicated scan jobs, connector catalogs).

    The source row and its scan jobs belong to the console flow: the browser
    create through the dispatch + dedicated entry writes both, so the driver
    only guarantees the tables the dedicated side consumes exist.
    """
    import boto3

    resource = boto3.resource("dynamodb", region_name="us-east-1")
    client = boto3.client("dynamodb", region_name="us-east-1")
    for name, key_schema in (
        (SCAN_JOBS_TABLE, [{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}]),
        (CATALOGS_TABLE, [{"AttributeName": "catalogName", "KeyType": "HASH"}]),
    ):
        try:
            client.describe_table(TableName=name)
        except client.exceptions.ResourceNotFoundException:
            resource.create_table(
                TableName=name,
                KeySchema=key_schema,
                AttributeDefinitions=[
                    {"AttributeName": key_schema[0]["AttributeName"], "AttributeType": "S"},
                    *([{"AttributeName": "SK", "AttributeType": "S"}] if len(key_schema) > 1 else []),
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            print(f"[ensure] created table {name}")
    write_evidence(
        "ensure.json",
        {"scanJobsTable": SCAN_JOBS_TABLE, "catalogsTable": CATALOGS_TABLE, "namespaceId": NS},
    )


class EngineCatalogReader:
    """The approved-only catalog projection over the engine stack's tables.

    The same ``build_catalog`` shape the HTTP catalog endpoint serves, read
    in-process with the stack's DataZone endpoint: the steward's console
    approval is what makes a table appear here.
    """

    def read_approved(self, namespace_id: str, source_id: str) -> dict[str, Any]:
        import boto3
        from coa_common.metadata_store.reader import read_assets_for_datasource
        from data_catalog_endpoint import build_catalog

        resource = boto3.resource("dynamodb", region_name="us-east-1")
        return build_catalog(
            resource.Table(os.environ["SOURCES_TABLE"]),
            resource.Table(os.environ["NAMESPACES_TABLE"]),
            read_assets_for_datasource,
            f"DS#{source_id}",
            os.environ["SMUS_DOMAIN_ID"],
        )


class RecordingDeployer:
    """Cites the reviewed SDM release without deploying connector-side.

    The real deployment is the console's TTL release through the engine's
    deploy route; the candidate's ``release`` field only records which SDM
    model version the steward approved, so the manifest stays honest.
    """

    def __init__(self) -> None:
        self.releases: list[dict[str, str]] = []

    def deploy(self, *, code: str, model_version: str, ontology_turtle: str, r2rml_turtle: str) -> str:
        release = f"{code}-{model_version}"
        self.releases.append({"code": code, "release": release})
        return release


def cmd_bind(source_id: str) -> None:
    """Verify keys over a real read, stage them and publish the reviewed candidate."""
    import boto3
    import vs_sdm_03_harness as harness
    from boto3.dynamodb.conditions import Key
    from sdm_connector.binding_evidence import AUTHORIZED_RESULT_SCAN, verify_keys
    from sdm_connector.binding_manifest import BindingManifest
    from sdm_connector.binding_workflow import BindingWorkflow, NativeSources
    from sdm_connector.version_manifest import VersionManifest

    jobs = (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(SCAN_JOBS_TABLE)
        .query(KeyConditionExpression=Key("PK").eq(f"SRC#{source_id}"))["Items"]
    )
    completed = [job for job in jobs if job.get("status") == "COMPLETED"]
    if not completed:
        raise SystemExit(
            f"scan jobs for SRC#{source_id}: {sorted(str(j.get('status')) for j in jobs)} — no COMPLETED job; "
            "wait for the dedicated worker (or rerun the console rescan)"
        )
    job = max(completed, key=lambda j: str(j.get("SK", "")))
    print(f"[bind] completed scan job {job['SK']} (tables={job.get('discoveredTables', job.get('tables', []))})")

    manifest_path = os.environ["SDM_VERSION_MANIFEST"]
    manifest = VersionManifest(manifest_path)
    entry = manifest.entry(NS, source_id, G_CODE)
    if entry is None:
        raise SystemExit(f"version manifest has no entry for {NS}/{source_id}/{G_CODE}")
    assert entry["hubField"] == "id,item_key", entry["hubField"]
    assert entry["foreignKeys"] == [], entry["foreignKeys"]
    visible_columns = [column["name"] for column in entry["columns"]]

    rows, read_meta = fetch_real_rows_external(G_CODE)
    evidence = verify_keys(
        ("id", "item_key"),
        rows,
        visible_columns=visible_columns,
        hub_field=entry["hubField"],
        model_version=entry["publishedVersion"],
        granularity=str(entry.get("granularity") or ""),
        evidence_source=AUTHORIZED_RESULT_SCAN,
    )
    if not evidence.accepted:
        raise SystemExit(f"key evidence refused: {evidence.reasons}")

    catalog = EngineCatalogReader().read_approved(namespace_id=NS, source_id=source_id)
    # The endpoint mirrors native catalog_reader: tables carry "name".
    codes = [table["name"] for db in catalog["databases"] for table in db["tables"]]
    if G_CODE not in codes:
        raise SystemExit(
            f"table {G_CODE} is not in the approved catalog projection ({codes}); approve it in the console first"
        )

    workflow = BindingWorkflow(NativeSources(harness.native_sources_modules()[0].handler))
    workflow.stage_composite_key(namespace_id=NS, source_id=source_id, table_id=G_TABLE_ID, evidence=evidence)
    snapshot = manifest.snapshot(NS, source_id, G_CODE, str(entry["contractDigest"]))
    deployer = RecordingDeployer()
    workflow.publish_candidate(
        namespace_id=NS,
        source_id=source_id,
        code=G_CODE,
        table_name=G_CODE,
        evidence=evidence,
        rows=rows,
        ontology_prefix=ONTOLOGY_PREFIX,
        catalog_reader=EngineCatalogReader(),
        inducer=harness.InProcessInducer(),
        deployer=deployer,
        manifest=BindingManifest(BINDING_MANIFEST),
        snapshot=snapshot,
    )
    recorded = BindingManifest(BINDING_MANIFEST).candidate(NS, source_id, G_CODE)
    assert recorded is not None
    assert recorded["primaryKey"] == ["id", "item_key"], recorded["primaryKey"]
    assert recorded["foreignKeys"] == [], recorded["foreignKeys"]

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(BINDING_MANIFEST, DEPLOYED_BINDING_MANIFEST)
    write_evidence(
        "bind.json",
        {
            "namespaceId": NS,
            "sourceId": source_id,
            "code": G_CODE,
            "tableId": recorded["tableId"],
            "modelVersion": recorded["modelVersion"],
            "release": recorded["release"],
            "discoveryDigest": recorded["discoveryDigest"],
            "ontologyPrefix": recorded["ontologyPrefix"],
            "subjectTemplate": recorded["subjectTemplate"],
            "approvedColumnCount": len(recorded["approvedColumns"]),
            "rowCount": read_meta["rowCount"],
            "scanJobSK": job["SK"],
            "releases": deployer.releases,
            "deployedManifest": str(DEPLOYED_BINDING_MANIFEST),
        },
    )
    print(f"[bind] candidate {G_CODE} v={recorded['modelVersion']} recorded; manifest at {DEPLOYED_BINDING_MANIFEST}")


def main() -> None:
    assemble_env()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else __doc__)
    parser.add_argument(
        "command", choices=["ensure", "bind"], help="create the isolated tables, or publish the binding"
    )
    parser.add_argument("--source-id", help="the source the console created (bind only)")
    args = parser.parse_args()
    if args.command == "bind" and not args.source_id:
        parser.error("bind requires --source-id (the console-created source)")
    {"ensure": cmd_ensure, "bind": lambda: cmd_bind(args.source_id)}[args.command]()


if __name__ == "__main__":
    main()
