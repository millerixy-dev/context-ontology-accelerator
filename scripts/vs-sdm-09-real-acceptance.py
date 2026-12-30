# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""EP9.1 real-environment acceptance runner (VS-SDM-09 tasks 2.1/2.2/3.2/4.1/4.2 + the envelope adaptation's 3.2).

Drives the REAL SDM service (bjdev2) through the real metadata adapter, the
dedicated scan worker and the connector's own contract gates — with moto
providing only the local AWS-compatible backing stores (DynamoDB, S3, DataZone,
Lambda tags). Produces desensitized evidence JSON under /tmp/sdm-accept/evidence/.

State after the envelope adaptation (vs-sdm-envelope-adaptation): the live
console metadata API speaks snake_case with asset-nested documents, and the
read-boundary adapter normalizes those documents to the canonical contract
shape, so the real discovery passes the identity gate, the scan completes and
the assets reach the catalog for steward review. The raw wire shape stays
reproducible here via ``fetch_raw`` for the drift-comparison evidence.

State after the SQL API adaptation (vs-sdm-sql-api-adaptation): the connector's
pushdown path speaks the real ``POST /v1/sql/query`` contract, so the
closed-loop Serve delivery (task 2.2), the aggregation comparisons (3.2/4.1)
and the boundary/auth refusals (4.2) run against the real service in
``TestRealServeDelivery`` / ``TestRealSqlApiContract``.

Use the G-only entry points from the repository root:
    .venv/bin/python -m pytest scripts/vs-sdm-09-real-acceptance.py::TestSingleModelReplay
    .venv/bin/python -m pytest scripts/vs-sdm-09-real-acceptance.py::TestRealServeDelivery
Only the second command reads the live SDM. Both pin the SQL writer and test identity.
Running the whole historic suite also touches H.
(with valid credentials in ~/.config/coa/regression/sdm/credentials.env; every
evidence file it writes stays desensitized)
"""

from __future__ import annotations

import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# The discovery pipeline bakes table names from the environment at import
# time, so these must exist before any coa_sources module loads.
os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "vs")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")
os.environ.setdefault("BUCKET_NAME", "vs-sdm09-real-backup")
os.environ.setdefault("SOURCES_TABLE", "vs-sdm03-sources")
os.environ.setdefault("SOURCE_SCAN_JOBS_TABLE", "vs-sdm09-scan-jobs")
os.environ.setdefault("NAMESPACES_TABLE", "vs-sdm03-namespaces")
os.environ.setdefault("SMUS_DOMAIN_ID", "dz-sdm03")

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests/unit"
for path in (str(TESTS),):
    if path not in sys.path:
        sys.path.insert(0, str(path))

# isort: off

import pytest  # noqa: E402

import vs_sdm_02_harness as harness_02  # noqa: E402
import vs_sdm_03_harness as harness  # noqa: E402
from vs_sdm_03_harness import PROJECT_ID  # noqa: E402

pytestmark = pytest.mark.unit

EVIDENCE_DIR = Path("/tmp/sdm-accept/evidence")
CREDENTIALS = Path.home() / ".config/coa/regression/sdm/credentials.env"
FIXTURE_DIR = REPO / "deploy/shared/sdm-connector/fixtures/s00017h_v3"

NS = "55555555-5555-4555-8555-555555555555"
SRC = "sdm-real-gz"
# The binding chain's catalog endpoint requires the UUID source-id form, so the
# publish-chain replay scans under its own local row id (same real service,
# same namespace, same connector registration — only the local key differs).
BINDING_SRC = "44444444-4444-4444-8444-444444444444"
ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz-real"
DATABASE = "sdm_gz"
G_VIEW, G_CODE = "S00017G", "item_impl_detail"
H_VIEW, H_CODE = "S00017H", "item_material_requirement"
MODELS = (G_VIEW, H_VIEW)
TABLES = (G_CODE, H_CODE)
G_TABLE_ID = f"{DATABASE}.{G_CODE}"
H_TABLE_ID = f"{DATABASE}.{H_CODE}"

SOURCES_TABLE_NAME = os.environ["SOURCES_TABLE"]
NAMESPACE_TABLE_NAME = os.environ["NAMESPACES_TABLE"]

# The seed baseline the acceptance domain starts from: the published candidate
# must be the ONLY model vocabulary the activation exposes beyond it.
SEED_TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://coa.local/sdm/> a owl:Ontology ; rdfs:label "sdm seed baseline" .
<http://coa.local/sdm/SeedPlaceHolder> a owl:Class ; rdfs:label "SeedPlaceHolder" .
"""


def load_credentials() -> tuple[str, str]:
    endpoint = ""
    bearer = ""
    for line in CREDENTIALS.read_text(encoding="utf-8").splitlines():
        if line.startswith("SDM_ENDPOINT="):
            endpoint = line.split("=", 1)[1].strip().strip('"')
        if line.startswith("SDM_METADATA_BEARER="):
            bearer = line.split("=", 1)[1].strip().strip('"')
    if not endpoint or not bearer:
        raise AssertionError("credentials file is missing SDM_ENDPOINT or SDM_METADATA_BEARER")
    return endpoint, bearer


def fetch_raw(view_id: str, stage: str) -> dict[str, Any]:
    """One raw live metadata document, bypassing the read-boundary adapter.

    The drift-comparison evidence (task 2.1) must observe the wire shape the
    service actually publishes; the adapter turns that shape into the
    canonical contract for the discovery path, and this helper keeps the
    before/after contrast reproducible.
    """
    import urllib.request

    endpoint, bearer = load_credentials()
    suffix = "outputs?exposed_only=true" if stage == "outputs" else stage
    request = urllib.request.Request(
        f"{endpoint.rstrip('/')}/v1/console/views/{view_id}/{suffix}",
        headers={"Accept": "application/json", "Authorization": bearer},
    )
    with urllib.request.build_opener().open(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    assert isinstance(payload, dict)
    return payload


def write_evidence(name: str, payload: dict[str, Any]) -> None:
    def plain(value: Any) -> Any:
        # moto DynamoDB numerics deserialize as Decimal; evidence only ever
        # carries counts, so integral Decimals are safe to record as ints.
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / name).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=plain) + "\n", encoding="utf-8"
    )
    print(f"[evidence] wrote {name}", flush=True)


def load_query_credentials() -> tuple[str, str]:
    endpoint = ""
    bearer = ""
    for line in CREDENTIALS.read_text(encoding="utf-8").splitlines():
        if line.startswith("SDM_ENDPOINT="):
            endpoint = line.split("=", 1)[1].strip().strip('"')
        if line.startswith("SDM_QUERY_BEARER="):
            bearer = line.split("=", 1)[1].strip().strip('"')
    if not endpoint or not bearer:
        raise AssertionError("credentials file is missing SDM_ENDPOINT or SDM_QUERY_BEARER")
    return endpoint, bearer


def fetch_real_rows(view_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One authorized read of the model's complete result, straight from the
    real execute endpoint (the independent row evidence EP9.1 requires).

    The connector's own page client refuses the drifted success envelope, so
    the acceptance runner reads the result independently — the read is complete
    only when the declared row count matches the returned rows and the limit
    was not hit. Values stay in-process: the evidence records counts and
    column names, never business cells.
    """
    import urllib.request

    endpoint, bearer = load_query_credentials()
    request = urllib.request.Request(
        f"{endpoint.rstrip('/')}/v1/console/views/{view_id}/execute",
        data=json.dumps({"params": {}, "limit": 200}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": bearer},
    )
    with urllib.request.build_opener().open(request, timeout=60) as response:
        payload = json.loads(response.read().decode("utf-8"))
    assert isinstance(payload, dict)
    raw_rows = payload.get("rows") or []
    raw_columns = payload.get("columns") or []
    columns: list[str] = []
    for column in raw_columns:
        name = column.get("name") if isinstance(column, dict) else column
        assert isinstance(name, str)
        columns.append(name)
    row_count = payload.get("row_count")
    assert row_count == len(raw_rows), "result read is not the complete row set"
    assert len(raw_rows) < 200, "limit hit: the read is a truncated page, not the complete result"
    rows = [dict(zip(columns, row, strict=True)) for row in raw_rows]
    return rows, {"rowCount": row_count, "columnCount": len(columns), "complete": True}


def contract_facts(view_id: str, code: str) -> dict[str, Any]:
    """Desensitized contract facts read live from the real metadata API (raw wire shape)."""
    protocol: dict[str, Any] = fetch_raw(view_id, "api-protocol")["item"]
    detail: dict[str, Any] = fetch_raw(view_id, "detail")["item"]
    outputs_doc: dict[str, Any] = fetch_raw(view_id, "outputs")
    inputs: dict[str, Any] = fetch_raw(view_id, "inputs")["item"]
    relations: dict[str, Any] = fetch_raw(view_id, "relations")["item"]
    meta = protocol["protocol_meta"]
    asset = detail["asset"]
    roles: dict[str, int] = {}
    for field in protocol["outputs"]:
        roles[field["role"]] = roles.get(field["role"], 0) + 1
    endpoint_doc = protocol["endpoint"]
    return {
        "viewId": view_id,
        "code": code,
        "displayName": protocol.get("display_name"),
        "publishedVersion": str(protocol["published_version"]),
        "protocolAction": meta["action"],
        "snapshotSource": meta["snapshot_source"],
        "snapshotUnavailable": meta["snapshot_unavailable"],
        "effectiveAt": meta["effective_at"],
        "published": meta["published"],
        "isCurrent": meta["is_current"],
        "outputCount": len(protocol["outputs"]),
        "outputRoles": roles,
        "inputsDeclared": len(inputs["inputs"]),
        "builtins": inputs["builtins"],
        "queryPath": endpoint_doc["path"],
        "queryMethod": endpoint_doc["method"],
        "queryAuth": endpoint_doc["auth"],
        "requiredAction": endpoint_doc["required_action"],
        "paginationStyle": endpoint_doc["pagination"]["style"],
        "paginationMax": endpoint_doc["pagination"]["params"][1].get("maximum"),
        "foreignKeysDeclared": len(relations["foreign_keys"]),
        "referencedByDeclared": len(relations["referenced_by"]),
        "isHub": relations["model"]["is_hub"],
        "hubIdentityFields": relations["model"]["hub_identity_fields"],
        "detailVersion": asset["version"],
        "detailChecksum": asset["checksum"],
        "lifecycle": asset["lifecycle_status"],
        "outputsDocKeys": sorted(outputs_doc.keys()),
        "outputsDocTotal": outputs_doc.get("total"),
    }


def connector_path_read(code: str) -> dict[str, Any]:
    """The connector's own page reader against the real service.

    Records which stage refuses (transport, HTTP status, or envelope shape) so
    the drift finding names the exact contract break on the connector path.
    """
    from sdm_connector.api_client import SdmApiError
    from sdm_connector.query_client import SdmQueryClient

    endpoint, bearer = load_credentials()
    client = SdmQueryClient(endpoint, bearer=bearer)
    try:
        client.read_page(f"/api/v1/semantic/{code}/query", page=1, page_size=500, sort="id", batch="real-01")
    except SdmApiError as exc:
        return {"code": code, "outcome": "SdmApiError", "stage": exc.stage, "status": exc.status}
    except Exception as exc:  # noqa: BLE001 — the refusal taxonomy is the evidence
        return {"code": code, "outcome": type(exc).__name__, "stage": getattr(exc, "stage", ""), "detail": str(exc)}
    return {"code": code, "outcome": "delivered"}


def approve_real_table(stack: Any, table_id: str) -> dict[str, Any]:
    """The steward's native review decision through the real review route."""
    path = f"/namespaces/{NS}/sources/{SRC}/tables/{table_id}/review"
    response = stack.sources_handler.handler(
        harness._proxy_event(
            path, {"namespaceId": NS, "sourceId": SRC, "tableId": table_id}, "PUT", {"decision": "APPROVED"}
        ),
        None,
    )
    assert response["statusCode"] == 200, response.get("body")
    return json.loads(response["body"])


class TestRealMetadataContract:
    """任务 2.1 — the live contract facts, the drift findings, and the retest."""

    def test_s00017h_contract_matches_the_historical_observation(self) -> None:
        facts = contract_facts(H_VIEW, H_CODE)
        assert facts["code"] == H_CODE
        assert facts["publishedVersion"] == "3"
        assert facts["published"] and facts["isCurrent"]
        assert facts["protocolAction"] == "publish"
        assert facts["snapshotSource"] == "publish"
        assert facts["snapshotUnavailable"] is False
        # 历史：40 列、39 属性、一个度量、零输入、空关系
        assert facts["outputCount"] == 40
        assert facts["outputRoles"] == {"attribute": 39, "measure": 1}
        assert facts["inputsDeclared"] == 0
        assert facts["foreignKeysDeclared"] == 0
        assert facts["referencedByDeclared"] == 0
        assert facts["isHub"] is True
        assert facts["hubIdentityFields"] == ["id"]
        assert facts["detailVersion"] == 3
        # 分页与排序语义（协议声明）
        assert facts["paginationStyle"] == "page"
        assert facts["paginationMax"] == 500
        assert facts["builtins"]["sort"]["enabled"] is True
        assert facts["builtins"]["limit"]["max"] == 500
        write_evidence("s00017h-contract.json", facts)

    def test_s00017g_contract_is_hub_with_composite_identity(self) -> None:
        facts = contract_facts(G_VIEW, G_CODE)
        assert facts["code"] == G_CODE
        assert facts["publishedVersion"] == "4"
        assert facts["outputCount"] == 59
        assert facts["outputRoles"] == {"attribute": 55, "dimension": 3, "measure": 1}
        assert facts["inputsDeclared"] == 0
        assert facts["foreignKeysDeclared"] == 0
        assert facts["isHub"] is True
        assert facts["hubIdentityFields"] == ["id", "item_key"]
        write_evidence("s00017g-contract.json", facts)

    def test_s00017h_query_paths_return_the_documented_function_error(self) -> None:
        """The retest evidence for the upstream planning failure (task 4.2)."""
        endpoint, bearer = load_credentials()
        import urllib.error
        import urllib.request

        findings: dict[str, Any] = {"viewId": H_VIEW, "code": H_CODE}
        request = urllib.request.Request(
            f"{endpoint}/api/v1/semantic/{H_CODE}/query?page=1&page_size=5&sort=id",
            headers={"Accept": "application/json", "Authorization": bearer},
        )
        try:
            with urllib.request.build_opener().open(request, timeout=30) as response:
                findings["publishedGet"] = {"status": response.status}
        except urllib.error.HTTPError as exc:
            findings["publishedGet"] = {"status": exc.code, "body": json.loads(exc.read().decode("utf-8"))}
        assert findings["publishedGet"]["status"] == 502
        assert "jsonb_array_elements" in findings["publishedGet"]["body"]["error"]["message"]

        legacy = urllib.request.Request(
            f"{endpoint}/v1/views/{H_CODE}/query",
            data=json.dumps({"sort": "id", "filter": "", "params": {}, "page_size": 5}).encode("utf-8"),
            headers={"Accept": "application/json", "Content-Type": "application/json", "Authorization": bearer},
            method="POST",
        )
        try:
            with urllib.request.build_opener().open(legacy, timeout=30) as response:
                findings["legacyPost"] = {"status": response.status}
        except urllib.error.HTTPError as exc:
            findings["legacyPost"] = {"status": exc.code, "body": json.loads(exc.read().decode("utf-8"))}
        assert findings["legacyPost"]["status"] == 502
        write_evidence("s00017h-query-refusal.json", findings)

    def test_the_real_query_interface_drifts_from_the_page_protocol(self) -> None:
        """G reads rows, but the envelope is not the connector's page protocol."""
        connector = connector_path_read(G_CODE)
        endpoint, bearer = load_credentials()
        import urllib.parse
        import urllib.request

        params = urllib.parse.urlencode({"page": 1, "page_size": 500, "sort": "id"})
        request = urllib.request.Request(
            f"{endpoint}/api/v1/semantic/{G_CODE}/query?{params}",
            headers={"Accept": "application/json", "Authorization": bearer},
        )
        with urllib.request.build_opener().open(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
        findings = {
            "code": G_CODE,
            "connectorPathOutcome": connector,
            "columnCount": len(payload["columns"]),
            "rowCount": len(payload["rows"]),
            "rowCountField": payload.get("row_count"),
            "pagination": payload.get("pagination"),
            "hasQueryId": "query_id" in payload,
            "missingPageEnvelopeKeys": [
                key for key in ("version", "checksum", "batch", "page", "pageSize") if key not in payload
            ],
            "rowsAreObjectForm": bool(payload["rows"]) and isinstance(payload["rows"][0], dict),
            "keyColumnsPresent": {"id": "id" in payload["columns"], "item_key": "item_key" in payload["columns"]},
        }
        assert connector["outcome"] == "SdmQueryError", connector
        assert connector["stage"] == "query-shape"
        assert findings["missingPageEnvelopeKeys"] == ["version", "checksum", "batch", "page", "pageSize"]
        assert findings["rowsAreObjectForm"] is False
        assert findings["keyColumnsPresent"] == {"id": True, "item_key": True}
        write_evidence("query-envelope-drift.json", findings)

    def test_the_metadata_envelope_drifts_from_the_locked_fixture(self) -> None:
        """The live console documents no longer speak the connector's fixture contract.

        The fixture (the desensitized SDM-02-era capture) carries flat camelCase
        identity keys; the live api-protocol nests run metadata under
        ``protocol_meta`` with ``published_version`` snake_case, and the live
        detail nests everything under ``asset``. The connector's own identity
        gate refuses the live pair — recorded, not worked around.
        """
        from sdm_connector.metadata_connector import _verify_identity

        live_protocol: dict[str, Any] = fetch_raw(H_VIEW, "api-protocol")["item"]
        live_detail: dict[str, Any] = fetch_raw(H_VIEW, "detail")["item"]
        fixture_protocol = json.loads((FIXTURE_DIR / "api_protocol.json").read_text(encoding="utf-8"))
        fixture_protocol = fixture_protocol.get("item", fixture_protocol)
        fixture_detail = json.loads((FIXTURE_DIR / "detail.json").read_text(encoding="utf-8"))
        fixture_detail = fixture_detail.get("item", fixture_detail)

        identity_keys = ("viewId", "code", "publishedVersion", "checksum")
        findings = {
            "fixtureProtocolKeys": sorted(fixture_protocol.keys()),
            "liveProtocolKeys": sorted(live_protocol.keys()),
            "fixtureDetailKeys": sorted(fixture_detail.keys()),
            "liveDetailKeys": sorted(live_detail.keys()),
            "fixtureIdentityAtTopLevel": {key: key in fixture_protocol for key in identity_keys},
            "liveIdentityAtTopLevel": {key: key in live_protocol for key in identity_keys},
            "fixturePublishedVersion": fixture_protocol.get("publishedVersion"),
            "livePublishedVersionField": "published_version" in live_protocol,
            "liveDetailIdentityUnderAsset": {
                key: live_detail["asset"].get(key)
                for key in ("code", "version", "checksum", "is_hub", "hub_identity_fields")
            },
            "alternateRoutesProbed": ["/v1/views/{id}/api-protocol", "/v1/views/{id}/detail", "/v1/views/{id}/outputs"],
            "alternateRoutesStatus": 404,
        }
        assert all(findings["fixtureIdentityAtTopLevel"].values())
        assert not any(findings["liveIdentityAtTopLevel"].values())
        assert findings["liveDetailIdentityUnderAsset"]["code"] == H_CODE
        assert findings["liveDetailIdentityUnderAsset"]["is_hub"] is True

        refused = False
        try:
            _verify_identity(H_CODE, live_protocol, live_detail)
        except Exception as exc:  # noqa: BLE001 — the refusal taxonomy is the evidence
            refused = True
            findings["connectorIdentityGate"] = {
                "outcome": type(exc).__name__,
                "stage": getattr(exc, "stage", ""),
                "detail": str(exc),
            }
        assert refused, "the identity gate must refuse a drifted live contract"

        # The same live pair through the read-boundary adapter (vs-sdm-envelope
        # adaptation): normalized, the gate passes — the before/after contrast.
        from sdm_connector.api_client import SdmApiClient
        from sdm_connector.envelope import assemble_identity

        endpoint, bearer = load_credentials()
        client = SdmApiClient(endpoint, bearer=bearer)
        normalized_protocol: dict[str, Any] = client.api_protocol(H_VIEW)  # type: ignore[assignment]
        normalized_detail: dict[str, Any] = client.detail(H_VIEW)  # type: ignore[assignment]
        findings["normalizedIdentityAtTopLevel"] = {key: key in normalized_protocol for key in identity_keys}
        findings["normalizedProtocol"] = {
            key: normalized_protocol.get(key) for key in ("viewId", "code", "publishedVersion", "status")
        }
        assemble_identity(normalized_protocol, normalized_detail)
        _verify_identity(H_VIEW, normalized_protocol, normalized_detail)
        findings["normalizedGateOutcome"] = "passed"
        write_evidence("metadata-envelope-drift.json", findings)


def _build_real_stack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_id: str,
    *,
    native_enrichment: bool = False,
    single_model: bool = False,
    service_identity: bool = False,
) -> Any:
    """Moto backing stores plus the REAL SDM service over the real adapter."""
    import boto3
    from moto import mock_aws

    endpoint, bearer = load_credentials()
    token = bearer.removeprefix("Bearer ")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("PROJECT_ACCESS_ROLE_ARN", raising=False)
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setenv("SDM_VERSION_MANIFEST", str(tmp_path / "manifest.json"))
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", token)
    if single_model and not service_identity:
        query_endpoint, query_bearer = load_query_credentials()
        assert endpoint.rstrip("/") == query_endpoint.rstrip("/")
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", query_bearer.removeprefix("Bearer "))

    registry_path = tmp_path / "sdm-registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-gz-real": {
                        "type": "sdm",
                        "arn": ARN,
                        "endpoint": endpoint,
                        "database": DATABASE,
                        "namespaces": [NS],
                        "metadataCredentialRef": "sdm-query" if service_identity else "sdm-metadata",
                        "queryCredentialRef": "sdm-query",
                        **({"publishedModelCodes": {G_VIEW: G_CODE}} if service_identity else {}),
                        "models": [G_VIEW] if single_model else list(MODELS),
                        "tables": [G_CODE] if single_model else list(TABLES),
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(registry_path))

    from coa_sources.database.connectors.athena_catalog import derive_catalog_name
    from coa_sources.database.pipeline import discovery_handler
    from coa_sources.database.connectors import CONNECTOR_REGISTRY
    from sdm_connector.local_connector import register_local_connector

    factory_snapshot = dict(CONNECTOR_REGISTRY)
    handler_singletons = (discovery_handler._ds_dao, discovery_handler._scan_dao, discovery_handler._ns_dao)

    from types import SimpleNamespace

    with mock_aws():
        register_local_connector()
        fake = harness.BindingDataZone()
        harness._patch_native_sources(monkeypatch, fake)
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (SOURCES_TABLE_NAME, NAMESPACE_TABLE_NAME, "vs-sdm09-scan-jobs", "vs-sdm09-generic-jobs"):
            resource.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        resource.Table(NAMESPACE_TABLE_NAME).put_item(
            Item={"PK": f"NS#{NS}", "SK": "METADATA", "dataZoneProjectId": PROJECT_ID}
        )
        source_row: dict[str, Any] = {
            "PK": f"NS#{NS}",
            "SK": f"SRC#{source_id}",
            "sourceId": source_id,
            "namespaceId": NS,
            "sourceType": "DATABASE",
            "sourceSubType": "CUSTOM_CONNECTOR",
            "status": "SCANNING",
            "metadataEnrichmentEnabled": False,
            "tablesApproved": 0,
            "discoveredSchemas": [DATABASE],
            "athenaDataCatalogName": derive_catalog_name(source_id),
            "configuration": {
                "connectorFunctionArn": ARN,
                "databaseName": DATABASE,
                "tableFilter": "",
            },
        }
        resource.Table(SOURCES_TABLE_NAME).put_item(Item=source_row)
        resource.Table("vs-sdm09-scan-jobs").put_item(
            Item={
                "PK": f"SRC#{source_id}",
                "SK": "SCANJOB#real-01",
                "sourceId": source_id,
                "namespaceId": NS,
                "namespaceLanguage": "zh",
                "status": "IN_PROGRESS",
                "scanType": "full",
                "triggerType": "INITIAL",
                "createdAt": "SCANJOB#real-01",
            }
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=os.environ["BUCKET_NAME"])
        iam = boto3.client("iam", region_name="us-east-1")
        iam.create_role(
            RoleName="sdm-scan",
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
        boto3.client("lambda", region_name="us-east-1").create_function(
            FunctionName="sdm-gz-real",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/sdm-scan",
            Handler="index.handler",
            Code={"ZipFile": b"def handler(event, context):\n    return {}\n"},
            Tags={"coa:namespace": NS},
        )

        scan_worker_mod = harness_02.load_scan_worker()
        worker = scan_worker_mod.ScanWorker(
            sources_table=SOURCES_TABLE_NAME,
            scan_jobs_table="vs-sdm09-scan-jobs",
            discovery=discovery_handler.handler,
            # The native enrichment branch (enrichment=None imports the real
            # module) is what moves the source to its PENDING_REVIEW terminal
            # state — the state the review routes demand. Sources built for the
            # binding chain need it; the plain scan replay keeps the no-op.
            enrichment=None if native_enrichment else (lambda **_kwargs: None),
        )
        stack = SimpleNamespace(
            resource=resource,
            fake=fake,
            worker=worker,
            sources_handler=harness.native_sources_modules()[0],
            single_model=single_model,
            service_identity=service_identity,
            registry_path=registry_path,
            endpoint=endpoint,
            bearer=bearer,
            source_row=source_row,
        )
        try:
            yield stack
        finally:
            CONNECTOR_REGISTRY.clear()
            CONNECTOR_REGISTRY.update(factory_snapshot)
            discovery_handler._ds_dao, discovery_handler._scan_dao, discovery_handler._ns_dao = handler_singletons


@pytest.fixture()
def real_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    yield from _build_real_stack(tmp_path, monkeypatch, SRC)


@pytest.fixture()
def real_binding_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    yield from _build_real_stack(tmp_path, monkeypatch, BINDING_SRC, native_enrichment=True)


def _discovery_snapshot(manifest_path: str, code: str) -> dict[str, Any]:
    """The immutable discovery snapshot under THIS script's namespace/source —
    the harness helper reads its own fixture constants."""
    from sdm_connector.version_manifest import VersionManifest

    manifest = VersionManifest(manifest_path)
    entry = manifest.entry(NS, BINDING_SRC, code)
    assert entry is not None, code
    snapshot = manifest.snapshot(NS, BINDING_SRC, code, str(entry["contractDigest"]))
    assert snapshot is not None, code
    return snapshot


def _approve_table(stack: Any, source_id: str, table_id: str) -> dict[str, Any]:
    """The steward's native review decision on one scanned table (PUT review
    route), addressed with this script's namespace and source id."""
    response = stack.sources_handler.handler(
        harness._proxy_event(
            harness.REVIEW_RESOURCE,
            {"namespaceId": NS, "sourceId": source_id, "tableId": table_id},
            "PUT",
            {"decision": "APPROVED"},
        ),
        None,
    )
    assert response["statusCode"] == 200, response.get("body")
    return json.loads(response["body"])


def _publish_real_binding_chain(stack: Any, tmp_path: Path) -> SimpleNamespace:
    """Scan → independent key evidence → native review → publish, over the real catalog.

    The shared front half of the real binding chain (VS-SDM-09 task 2.2): both
    the subject-template test and the closed-loop Serve delivery replay these
    steps against the same real scanned catalog. The only real-service reads
    are the scan, the key-evidence read and the review/publish writes; real
    business rows stay in-process.
    """
    from sdm_connector.binding_evidence import AUTHORIZED_RESULT_SCAN, verify_keys
    from sdm_connector.binding_manifest import BindingManifest
    from sdm_connector.binding_workflow import BindingWorkflow, NativeSources
    from sdm_connector.version_manifest import VersionManifest

    assert stack.worker.poll_and_dispatch() is True
    job = stack.resource.Table("vs-sdm09-scan-jobs").get_item(
        Key={"PK": f"SRC#{BINDING_SRC}", "SK": "SCANJOB#real-01"}
    )["Item"]
    assert job["status"] == "COMPLETED", job.get("errorMessage", job.get("error", "scan failed"))

    manifest_path = os.environ["SDM_VERSION_MANIFEST"]
    manifest = VersionManifest(manifest_path)
    entry = manifest.entry(NS, BINDING_SRC, G_CODE)
    assert entry is not None
    assert entry["hubField"] == "id,item_key"
    assert entry["foreignKeys"] == []
    visible_columns = [column["name"] for column in entry["columns"]]

    rows, read_meta = fetch_real_rows(G_VIEW)
    evidence = verify_keys(
        ("id", "item_key"),
        rows,
        visible_columns=visible_columns,
        hub_field=entry["hubField"],
        model_version=entry["publishedVersion"],
        granularity=str(entry.get("granularity") or ""),
        evidence_source=AUTHORIZED_RESULT_SCAN,
    )
    assert evidence.accepted, evidence.reasons

    workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
    workflow.stage_composite_key(namespace_id=NS, source_id=BINDING_SRC, table_id=G_TABLE_ID, evidence=evidence)
    _approve_table(stack, BINDING_SRC, G_TABLE_ID)
    if not stack.single_model:
        _approve_table(stack, BINDING_SRC, H_TABLE_ID)
    source = stack.resource.Table(SOURCES_TABLE_NAME).get_item(Key={"PK": f"NS#{NS}", "SK": f"SRC#{BINDING_SRC}"})[
        "Item"
    ]
    assert source["tablesApproved"] == (1 if stack.single_model else 2)

    domain = harness.AcceptanceDomain(tmp_path / "acceptance")
    domain.seed_active_release("baseline", SEED_TURTLE)
    binding_manifest_path = tmp_path / "binding-manifest.json"
    binding_manifest = BindingManifest(binding_manifest_path)
    candidate = workflow.publish_candidate(
        namespace_id=NS,
        source_id=BINDING_SRC,
        code=G_CODE,
        table_name=G_CODE,
        evidence=evidence,
        rows=rows,
        ontology_prefix=harness.ONTOLOGY_PREFIX,
        catalog_reader=harness.ApprovedCatalogReader(stack),
        inducer=harness.InProcessInducer(),
        deployer=domain,
        manifest=binding_manifest,
        snapshot=_discovery_snapshot(manifest_path, G_CODE),
    )
    recorded = binding_manifest.candidate(NS, BINDING_SRC, G_CODE)
    assert recorded is not None
    assert recorded["foreignKeys"] == []
    assert recorded["primaryKey"] == ["id", "item_key"]
    return SimpleNamespace(
        entry=entry,
        visible_columns=visible_columns,
        evidence=evidence,
        rows=rows,
        read_meta=read_meta,
        candidate=candidate,
        binding_manifest_path=binding_manifest_path,
        domain=domain,
        manifest_path=manifest_path,
        job=job,
        tables_approved=source["tablesApproved"],
    )


class TestRealScanAndBinding:
    """任务 2.2 — the dedicated scan against the real service through the adapter."""

    def test_dedicated_scan_advances_the_normalized_real_contract(self, real_stack: Any) -> None:
        """The real scan runs for real and the normalized documents pass the gates.

        With the envelope adapter at the read boundary, the live documents pass
        the identity gate, the scan completes, both models' assets reach the
        catalog (steward review pending) and the version manifest records the
        assembled trust facts — zero fabricated foreign keys, zero invented
        identity values: every recorded field traces to a live document.
        """
        from coa_common.metadata_store.reader import read_assets_for_datasource
        from sdm_connector.version_manifest import VersionManifest

        stack = real_stack
        assert stack.worker.poll_and_dispatch() is True
        job = stack.resource.Table("vs-sdm09-scan-jobs").get_item(Key={"PK": f"SRC#{SRC}", "SK": "SCANJOB#real-01"})[
            "Item"
        ]
        assert job["status"] == "COMPLETED", job
        assert job["tablesDiscovered"] == len(MODELS)
        assert job["columnsDiscovered"] == 59 + 40
        source = stack.resource.Table(SOURCES_TABLE_NAME).get_item(Key={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"})["Item"]
        assert source["tablesDiscovered"] == len(MODELS)
        assert source["discoveredSchemas"] == [DATABASE]

        assets = read_assets_for_datasource("dz-sdm03", PROJECT_ID, f"DS#{SRC}")
        asset_names = sorted(asset.name for asset in assets)
        assert asset_names == sorted(TABLES)
        assert len(assets) == len(MODELS)

        manifest_path = os.environ["SDM_VERSION_MANIFEST"]
        manifest = VersionManifest(manifest_path)
        entries: dict[str, Any] = {}
        for _view_id, code in ((G_VIEW, G_CODE), (H_VIEW, H_CODE)):
            entry = manifest.entry(NS, SRC, code)
            assert entry is not None, code
            entries[code] = {
                "viewId": entry["viewId"],
                "publishedVersion": entry["publishedVersion"],
                "checksumForm": entry["checksum"].startswith("sha256:"),
                "queryPath": entry["queryProtocol"]["queryPath"],
                "maxPageSize": entry["queryProtocol"]["maxPageSize"],
                "pageEndSemantics": entry["queryProtocol"]["pageEndSemantics"],
                "sortRequired": entry["queryProtocol"]["sortRequired"],
                "primaryKeyEvidence": entry["primaryKeyEvidence"],
                "declaredUnverifiedHub": [key for key in entry["declaredUnverifiedKeys"] if key["kind"] == "hub"],
                "foreignKeys": entry["foreignKeys"],
                "hubField": entry["hubField"],
                "columnCount": len(entry["columns"]),
            }
        assert entries[G_CODE]["publishedVersion"] == "v4"
        assert entries[H_CODE]["publishedVersion"] == "v3"
        assert entries[G_CODE]["hubField"] == "id,item_key"
        assert entries[H_CODE]["hubField"] == "id"
        assert all(entry["primaryKeyEvidence"] == "declared-hub-candidate" for entry in entries.values())
        assert all(entry["foreignKeys"] == [] for entry in entries.values())
        assert all(entry["sortRequired"] is True for entry in entries.values())
        write_evidence(
            "scan-advance.json",
            {
                "sourceId": SRC,
                "models": list(MODELS),
                "scanJobStatus": job["status"],
                "tablesDiscovered": int(job["tablesDiscovered"]),
                "columnsDiscovered": int(job["columnsDiscovered"]),
                "assetsCreated": len(assets),
                "assetNames": asset_names,
                "manifestEntries": entries,
            },
        )

    def test_the_real_binding_chain_publishes_the_composite_hub_and_keeps_the_two_hub_identities_distinct(
        self, real_binding_stack: Any, tmp_path: Path
    ) -> None:
        """任务 2.2 — the native review, key binding, induction and activation
        chain over the real scanned catalog.

        The real scan leaves both hub models pending review. The steward flow
        then runs for real (the shared chain in
        :func:`_publish_real_binding_chain`): the composite hub candidate
        (id, item_key) is verified against an independent authorized read of
        the model's complete result, staged through the native key editor, both
        tables approved through the native review route, and the publish chain
        induces, deploys and ACTIVATES the candidate. The two hub materials
        mint subjects by different identity declarations — the staged composite
        key drives the published template, the second hub (no key evidence of
        its own) keeps the declared single-field template — and zero foreign
        keys are fabricated anywhere. Values of real business rows stay
        in-process; the evidence records counts, column names and template
        shapes only.
        """
        from rdflib import Graph

        from coa_common import sql_ident
        from sdm_connector.binding_candidate import extract_subject_template, mint_subjects

        chain = _publish_real_binding_chain(real_binding_stack, tmp_path)
        evidence, rows, candidate, domain = chain.evidence, chain.rows, chain.candidate, chain.domain

        r2rml_turtle = domain.artifacts.read_revision_file(
            harness.ACCEPTANCE_DOMAIN, G_CODE, "v1", "r2rml-mappings.ttl"
        )
        assert r2rml_turtle is not None
        r2rml = Graph()
        r2rml.parse(data=r2rml_turtle, format="turtle")
        composite_template = extract_subject_template(r2rml, table_name=G_CODE)
        hub_only_template = extract_subject_template(r2rml, table_name=H_CODE)
        expected_composite = f"{harness.ONTOLOGY_PREFIX}{G_CODE}/" + "/".join(
            f"{{{sql_ident(column)}}}" for column in ("id", "item_key")
        )
        assert composite_template == expected_composite
        assert hub_only_template == f'{harness.ONTOLOGY_PREFIX}{H_CODE}/{{"id"}}'
        assert composite_template != hub_only_template
        subjects = mint_subjects(composite_template, rows)
        assert len(set(subjects)) == evidence.distinct_keys
        assert candidate.foreign_keys == ()

        domain.activate(candidate.release, expected_seq=1)
        payload = harness.describe_schema_schema(domain)
        assert payload["ontologyVersion"] == candidate.release
        assert domain.current_release() == candidate.release

        write_evidence(
            "binding-advance.json",
            {
                "sourceId": BINDING_SRC,
                "models": list(MODELS),
                "scanJobStatus": chain.job["status"],
                "approvedTables": [
                    {"tableId": table_id, "decision": "APPROVED"} for table_id in (G_TABLE_ID, H_TABLE_ID)
                ],
                "tablesApproved": chain.tables_approved,
                "keyEvidence": {
                    "candidateColumns": list(evidence.candidate_columns),
                    "evidenceSource": "authorized-result-scan",
                    "rowCount": evidence.row_count,
                    "distinctKeys": evidence.distinct_keys,
                    "hubField": evidence.hub_field,
                    "modelVersion": evidence.model_version,
                    "completeResultRead": chain.read_meta["complete"],
                },
                "subjectTemplates": {
                    "item_impl_detail": composite_template,
                    "item_material_requirement": hub_only_template,
                },
                "distinctSubjects": len(set(subjects)),
                "foreignKeys": [],
                "activation": {
                    "release": candidate.release,
                    "ontologyVersion": payload["ontologyVersion"],
                    "classCount": len(payload["classes"]),
                },
                "artifactRevision": "v1",
                "secondHubNote": "item_material_requirement stays on its declared single-field subject; "
                "its own key evidence still requires a real result read (success-page 502)",
            },
        )


def _normalized_multiset(rows: list[dict[str, Any]]) -> list[str]:
    """One stable key per row so delivered and baseline multisets compare."""
    return sorted(json.dumps(row, sort_keys=True, default=str) for row in rows)


@pytest.fixture()
def single_model_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Exercise G without scanning, approving or querying the deferred H model."""
    yield from _build_real_stack(tmp_path, monkeypatch, BINDING_SRC, native_enrichment=True, single_model=True)


class TestSingleModelReplay:
    """Offline G-only HTTP contract. No external credentials or real release evidence."""

    @pytest.mark.parametrize("service_identity", [False, True])
    async def test_scan_model_serve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service_identity: bool
    ) -> None:
        from vs_sdm_04_harness import sql_envelope
        from vs_sdm_07_harness import ContractRecordingServer

        server = ContractRecordingServer()
        try:
            origin = server.endpoint
            fixture = REPO / "deploy/shared/sdm-connector/fixtures/s00017g_live_envelope"
            prefix = f"/v1/console/views/{G_VIEW}"
            for stage in ("api-protocol", "detail", "outputs", "inputs", "relations"):
                file = fixture / (stage.replace("-", "_") + ".json")
                server.routes[f"{prefix}/{stage}"] = (200, json.loads(file.read_text(encoding="utf-8")))
            if service_identity:
                secret_file = tmp_path / "keys.json"
                secret_file.write_text(json.dumps({"sdm-query": {"ak": "apk_test", "sk": "sk_test"}}))
                monkeypatch.setenv("SDM_API_KEYS_FILE", str(secret_file))

                def exchange(body):
                    assert body == {"accessKey": "sk_test"}
                    return 200, {
                        "code": 200,
                        "data": {"token": "fixture-service", "token_type": "Bearer", "expires_in": 7200},
                    }

                server.attach_sql_service(exchange, path="/v1/auth/token")
                for suffix in ("api-protocol", "detail", "outputs", "inputs", "relations"):
                    status, payload = server.routes[f"{prefix}/{suffix}"]
                    if suffix == "detail":
                        payload = {"item": payload["item"]["asset"]}
                    server.routes[f"/v1/views/{G_CODE}" + ("/" + suffix if suffix != "detail" else "")] = (
                        status,
                        payload,
                    )
            columns = tuple(field["name"] for field in server.routes[f"{prefix}/outputs"][1]["items"])
            rows = [
                dict(zip(columns, values, strict=True))
                for values in (
                    (1, "a", "A", "D", "short", None, 0),
                    (1, "b", "A", "D", "short", None, 0),
                    (2, "c", "B", "E", "long", 2.0, 1),
                )
            ]
            server.attach_sql_service(lambda body: (200, sql_envelope(columns, rows)), path=f"{prefix}/execute")

            def respond(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                sql = body["sql"].lower().replace('"', "")
                if "from item_impl_detail" not in sql:
                    return 400, {}
                if "group by legal_period" in sql:
                    return 200, sql_envelope(
                        ("legal_period", "row_total"),
                        [{"legal_period": "short", "row_total": 2}, {"legal_period": "long", "row_total": 1}],
                    )
                if "count(*)" in sql:
                    return 200, sql_envelope(("row_total",), [{"row_total": 3}])
                if "limit 1" in sql:
                    return 200, sql_envelope(("id",), [{"id": 1}])
                return 200, sql_envelope(columns, rows[::-1])

            server.attach_sql_service(respond, path="/v1/sql/query")
            module = sys.modules[__name__]
            monkeypatch.setattr(module, "load_credentials", lambda: (origin, "Bearer fixture-meta"))
            monkeypatch.setattr(module, "load_query_credentials", lambda: (origin, "Bearer fixture-query"))
            monkeypatch.setattr(module, "write_evidence", lambda *args: None)
            if service_identity:
                # Independent fixture baseline; the connector only uses published metadata and SQL.
                monkeypatch.setattr(module, "fetch_real_rows", lambda view: (rows, {"complete": True}))
                monkeypatch.setattr(module, "fetch_raw", lambda view, stage: server.routes[f"{prefix}/{stage}"][1])
            stack_scope = _build_real_stack(
                tmp_path,
                monkeypatch,
                BINDING_SRC,
                native_enrichment=True,
                single_model=True,
                service_identity=service_identity,
            )
            try:
                await _exercise_single_model(next(stack_scope), tmp_path, monkeypatch)
            finally:
                stack_scope.close()
            calls = server.served_paths()
            assert all(H_VIEW not in req["path"] and "metrics" not in req["path"] for req in calls)
            if service_identity:
                assert all(
                    req["path"] == "/v1/auth/token" or req["authorization"] == "Bearer fixture-service" for req in calls
                )
                assert not any("/console/" in req["path"] for req in calls)
            else:
                assert all(
                    req["authorization"] == ("Bearer fixture-query" if "body" in req else "Bearer fixture-meta")
                    for req in calls
                )
            assert len(server.business_requests("/v1/sql/query")) == 4
        finally:
            server.close()


class TestRealServeDelivery:
    """任务 2.2 剩余 + 3.2/4.2 — the closed-loop real Serve delivery."""

    async def test_the_closed_loop_serve_delivers_the_real_model_and_refuses_the_unprovable_boundary(
        self, single_model_stack: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _exercise_single_model(single_model_stack, tmp_path, monkeypatch)


async def _exercise_single_model(single_model_stack: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise MCP, SQL Serve and boundary refusal with the selected SDM origin.

    The stack binds the selected endpoint, version manifest and candidate. The readiness record is
    published by the real ActivationCoordinator over that chain — the native
    federation branch is stubbed onto the local backing store exactly as
    task 3.1 established — and the release evidence derives from the
    readiness fingerprint with the real evidence source (EP9.3). A pinned
    full-projection statement is delivered through the adapted pushdown and
    must multiset-match the independent authorized baseline read (task 3.2);
    re-pinning the statement to a LIMIT exactly equal to the row count
    refuses before delivery (the fail-closed boundary on the real response).
    """
    import asyncio
    from coa_mcp import backend_dispatch, backend_extension

    from sdm_connector.readiness import (
        READY_FLAG_FIELD,
        ActivationCoordinator,
        BindingManifest,
        ConnectorRegistry,
        ReadinessRecordStore,
        VersionManifest,
    )
    from sdm_connector.release_evidence import REAL_EVIDENCE_SOURCE
    from sdm_connector.sql_pushdown import SdmSqlClient
    from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
    from vs_sdm_05_harness import (
        SCOPE_POLICY_REF,
        SCOPE_VALID_UNTIL,
        SERVE_PORT,
        RecordingContext,
        ServeBackedClient,
        install_sql_route,
        run_query,
        sql_payload,
        TEST_TOKEN_VALUE,
        StubSqlWriter,
    )
    from vs_sdm_07_harness import REPLAY_SUBJECT, stub_replay_admission

    from collections import Counter

    stack = single_model_stack
    chain = _publish_real_binding_chain(stack, tmp_path)
    assert chain.job["tablesDiscovered"] == chain.tables_approved == 1
    baseline_rows, baseline_meta = fetch_real_rows(G_VIEW)

    class _RealSourceStubSqlWriter(StubSqlWriter):
        """The shared stub with the generator result citing the verified source."""

        def _result(self) -> Any:
            result = super()._result()
            result.data_source_id = BINDING_SRC
            return result

    def read_source_row(namespace_id: str, source_id: str) -> dict[str, Any] | None:
        return (
            stack.resource.Table(SOURCES_TABLE_NAME)
            .get_item(Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"})
            .get("Item")
        )

    def run_federation_branch(namespace_id: str, source_id: str, datasource_id: str) -> dict[str, Any]:
        stack.resource.Table(SOURCES_TABLE_NAME).update_item(
            Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"},
            UpdateExpression="SET #flag = :ready",
            ExpressionAttributeNames={"#flag": READY_FLAG_FIELD},
            ExpressionAttributeValues={":ready": True},
        )
        return {READY_FLAG_FIELD: True}

    coordinator = ActivationCoordinator(
        registry=ConnectorRegistry.from_path(stack.registry_path),
        version_manifest=VersionManifest(chain.manifest_path),
        binding_manifest=BindingManifest(chain.binding_manifest_path),
        readiness_store=ReadinessRecordStore(tmp_path / "readiness.json"),
        sources_reader=read_source_row,
        federation_runner=run_federation_branch,
    )
    record = coordinator.activate(NS, BINDING_SRC, G_CODE)
    assert record["publishedVersion"] == chain.entry["publishedVersion"]
    fingerprint = record["fingerprint"]

    subject_store: dict[str, Any] = {
        NS: {
            G_CODE: {
                REPLAY_SUBJECT: {
                    "readableColumns": list(chain.visible_columns),
                    "rowPolicyRef": SCOPE_POLICY_REF,
                    "source": "replay-subject-store",
                    "authorizationVersion": "v1",
                    "validUntil": SCOPE_VALID_UNTIL,
                }
            }
        }
    }
    credential_store: dict[str, Any] = {
        NS: {
            G_CODE: {
                "reachableColumns": list(chain.visible_columns),
                "rowPolicyRef": SCOPE_POLICY_REF,
                "source": "replay-credential-store",
                "credentialVersion": "v1",
                "validUntil": SCOPE_VALID_UNTIL,
            }
        }
    }
    subject_path = tmp_path / "subject-scope-store.json"
    credential_path = tmp_path / "credential-scope-store.json"
    subject_path.write_text(json.dumps(subject_store), encoding="utf-8")
    credential_path.write_text(json.dumps(credential_store), encoding="utf-8")

    release_entry = {
        "publishedVersion": record["publishedVersion"],
        "contractDigest": fingerprint["contractDigest"],
        "release": fingerprint["release"],
        "approvedColumns": list(fingerprint["approvedColumns"]),
        "evidenceSource": REAL_EVIDENCE_SOURCE,
        "recordedAt": record["recordedAt"],
        "expiresAt": "2099-12-31",
    }
    release_evidence_path = tmp_path / "release-evidence.json"
    release_evidence_path.write_text(json.dumps({f"{NS}/{BINDING_SRC}/{G_CODE}": release_entry}), encoding="utf-8")

    config: dict[str, Any] = {
        "namespaceId": NS,
        "sourceId": BINDING_SRC,
        "modelCode": G_CODE,
        "registryPath": str(stack.registry_path),
        "versionManifestPath": str(chain.manifest_path),
        "bindingManifestPath": str(chain.binding_manifest_path),
        "readinessStorePath": str(tmp_path / "readiness.json"),
        "subjectScopePath": str(subject_path),
        "credentialScopePath": str(credential_path),
        "releaseEvidencePath": str(release_evidence_path),
        "snapshotBasis": str(chain.entry["publishedVersion"]),
        "queryAuthMode": "service_token" if stack.service_identity else "bearer",
        "sqlQueryPath": "/v1/sql/query",
        "federationModels": [],
    }
    config_path = tmp_path / "serve-config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    audit_jsonl = tmp_path / "audit.jsonl"

    monkeypatch.setenv("SDM_SQL_LLM_FACTORY", "vs_sdm_07_stubs:sql_llm_client")
    monkeypatch.setenv("SDM_SQL_VECTOR_FACTORY", "vs_sdm_07_stubs:sql_vector_client")
    monkeypatch.setenv("SCL_DISABLE_CEDAR", "true")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)

    args = build_parser().parse_args(
        ["--config", str(config_path), "--port", str(SERVE_PORT), "--audit-jsonl", str(audit_jsonl)]
    )
    stub_replay_admission(monkeypatch, namespace=NS)
    submissions = 0
    submit = SdmSqlClient.submit

    def counted_submit(client: SdmSqlClient, statement: str, *, timeout: float) -> dict[str, Any]:
        nonlocal submissions
        submissions += 1
        return submit(client, statement, timeout=timeout)

    monkeypatch.setattr(SdmSqlClient, "submit", counted_submit)
    app = build_sql_serve_runtime(args)

    monkeypatch.setattr(backend_dispatch, "_SELECTOR", None)
    monkeypatch.setattr(backend_extension, "_STATE", None)
    client = ServeBackedClient(SimpleNamespace(app=app))
    install_sql_route(monkeypatch, tmp_path, client, namespaces=NS)

    async def invoke(
        sql: str, question: str = "按事项实施明细列出全部已核准字段", *, direct: bool = False
    ) -> dict[str, Any]:
        app._deps.orchestrator._structured_query_tier._strategies[0]._sql_generator = _RealSourceStubSqlWriter(sql)
        if direct:
            # Assert the precise Serve error before MCP maps it to a tool error.
            return await client.invoke(sql_payload(question, namespace=NS), TEST_TOKEN_VALUE)
        result = await run_query(RecordingContext(), question=question, namespace=NS, timeoutMs=60000)
        return result.structuredContent["result"]

    projection_sql = "SELECT " + ", ".join(chain.visible_columns) + " FROM " + G_TABLE_ID
    delivery_started = time.monotonic()
    body = await asyncio.wait_for(invoke(projection_sql), timeout=180)
    delivery_elapsed = round(time.monotonic() - delivery_started, 3)
    assert body.get("error") is None, body.get("error")
    delivered = body["result"]["resultRows"]
    assert len(delivered) == len(baseline_rows)
    assert list(delivered[0]) == list(chain.visible_columns)
    multiset_match = _normalized_multiset(delivered) == _normalized_multiset(baseline_rows)
    assert multiset_match, "the delivered rows are not the independent baseline rows"

    total = await invoke(f"SELECT COUNT(*) AS row_total FROM {G_TABLE_ID}", "事项实施明细共有多少条")
    assert total.get("error") is None, total.get("error")
    assert total["result"]["resultRows"] == [{"row_total": len(baseline_rows)}]
    fields = fetch_raw(G_VIEW, "outputs")["items"]
    dimension = next(
        field["name"] for field in fields if field.get("role") == "dimension" and field["name"] in chain.visible_columns
    )
    assert dimension.isidentifier()
    grouped = await invoke(
        f"SELECT {dimension}, COUNT(*) AS row_total FROM {G_TABLE_ID} GROUP BY {dimension}",
        f"按 {dimension} 分组统计事项实施明细条数",
    )
    assert grouped.get("error") is None, grouped.get("error")
    expected = [
        {dimension: key, "row_total": count} for key, count in Counter(row[dimension] for row in baseline_rows).items()
    ]
    groups_match = _normalized_multiset(grouped["result"]["resultRows"]) == _normalized_multiset(expected)
    assert groups_match, "group counts disagree with the independent baseline"

    assert len(client.payloads) == submissions == 3
    boundary_started = time.monotonic()
    boundary_body = await asyncio.wait_for(invoke(f"SELECT id FROM {G_TABLE_ID} LIMIT 1", direct=True), timeout=180)
    boundary_elapsed = round(time.monotonic() - boundary_started, 3)
    assert boundary_body["error"] == "DataSourceUnavailableError"
    assert "result" not in boundary_body
    assert submissions == 4

    # Live withdrawal: rewriting the evidence file closes the gate on the
    # next request — the EP9.2 semantics replayed on the REAL trust chain.
    release_evidence_path.write_text("{}", encoding="utf-8")
    withdrawal_body = await asyncio.wait_for(invoke(projection_sql, direct=True), timeout=180)
    assert withdrawal_body["error"] == "AccessDeniedError"
    assert "result" not in withdrawal_body
    assert submissions == 4

    audit_rows = [json.loads(line) for line in audit_jsonl.read_text(encoding="utf-8").splitlines()]
    outcomes = [record["outcome"] for record in audit_rows]
    assert "admitted" in outcomes
    error_records = [record for record in audit_rows if record.get("outcome") == "error"]
    withdrawal_stage = error_records[-1]["stage"] if error_records else ""
    assert all(record.get("requestId") for record in audit_rows)

    declared_types = {
        column["name"]: column["dataType"]
        for column in chain.entry["columns"]
        if column["name"] in chain.visible_columns
    }

    def null_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
        return {column: sum(1 for row in rows if row.get(column) is None) for column in chain.visible_columns}

    write_evidence(
        "serve-delivery.json",
        {
            "viewId": G_VIEW,
            "model": G_CODE,
            "sourceId": BINDING_SRC,
            "sqlPath": config["sqlQueryPath"],
            "tablesDiscovered": int(chain.job["tablesDiscovered"]),
            "tablesApproved": int(chain.tables_approved),
            "sqlSubmissionsIncludingBoundary": submissions,
            "totalCountMatch": True,
            "groupCount": len(expected),
            "groupCountsMatch": groups_match,
            "deliveredRowCount": len(delivered),
            "baselineRowCount": len(baseline_rows),
            "baselineComplete": baseline_meta["complete"],
            "columnCount": len(chain.visible_columns),
            "multisetMatch": multiset_match,
            "deliveredNullCounts": null_counts(delivered),
            "baselineNullCounts": null_counts(baseline_rows),
            "declaredTypes": declared_types,
            "deliveryElapsedSeconds": delivery_elapsed,
            "boundaryElapsedSeconds": boundary_elapsed,
            "release": release_entry["release"],
            "publishedVersion": release_entry["publishedVersion"],
            "contractDigest": release_entry["contractDigest"],
            "evidenceSource": REAL_EVIDENCE_SOURCE,
            "boundaryRefusal": {
                "statementShape": "SELECT id FROM <model> LIMIT 1",
                "error": boundary_body["error"],
                "note": "statement LIMIT equals the returned row count; completeness cannot be proven, "
                "the whole query refuses before delivery",
            },
            "withdrawalRefusal": {
                "error": withdrawal_body["error"],
                "auditStage": withdrawal_stage,
                "note": "release evidence rewritten to {} closes the gate on the next request; "
                "no new read after withdrawal",
            },
            "auditOutcomes": outcomes,
        },
    )


class TestRealSqlApiContract:
    """任务 4.1/4.2 — the formal SQL API against the independent baseline."""

    def test_aggregations_match_the_baseline_and_refusals_classify(self) -> None:
        """COUNT/GROUP BY 对照独立基准；认证拒绝、绑定回显与 LIMIT 边界逐项核验。

        The direct probes use the connector's own SQL client and envelope
        verifier so the observed semantics are connector-grade. Group counts
        and row totals stay the only numbers recorded; business values stay
        in-process.
        """
        import urllib.request
        from collections import Counter

        from sdm_connector.query_executor import SdmExecutionFailed
        from sdm_connector.sql_pushdown import SdmSqlClient, _verified_envelope

        class _FixedCredential:
            kind = "bearer"

            def __init__(self, value: str) -> None:
                self._value = value

            def resolve(self) -> str:
                return self._value

        endpoint, bearer = load_query_credentials()
        client = SdmSqlClient(endpoint, "/v1/sql/query", credential_provider=_FixedCredential(bearer))
        baseline_rows, baseline_meta = fetch_real_rows(G_VIEW)
        assert baseline_meta["complete"]

        count_payload = client.submit("SELECT COUNT(*) AS row_total FROM item_impl_detail", timeout=60)
        columns, _types, rows = _verified_envelope(
            count_payload, plan_max_rows=5000, approved_types={}, statement_limit=None
        )
        assert columns == ["row_total"]
        assert rows[0]["row_total"] == len(baseline_rows)

        protocol = fetch_raw(G_VIEW, "api-protocol")["item"]
        dimension = next(field["name"] for field in protocol["outputs"] if field.get("role") == "dimension")
        group_payload = client.submit(
            f"SELECT {dimension}, COUNT(*) AS row_total FROM item_impl_detail GROUP BY {dimension}", timeout=60
        )
        group_columns, _types, group_rows = _verified_envelope(
            group_payload, plan_max_rows=5000, approved_types={}, statement_limit=None
        )
        assert group_columns == [dimension, "row_total"]
        baseline_groups = Counter(str(row[dimension]) for row in baseline_rows)
        delivered_groups = Counter({str(row[dimension]): row["row_total"] for row in group_rows})
        assert delivered_groups == baseline_groups

        limit_payload = client.submit("SELECT id FROM item_impl_detail LIMIT 1", timeout=60)
        assert limit_payload["row_count"] == 1
        boundary: dict[str, Any] = {}
        try:
            _verified_envelope(limit_payload, plan_max_rows=5000, approved_types={}, statement_limit=1)
        except SdmExecutionFailed as exc:
            boundary = {"reason": exc.reason}
        assert boundary == {"reason": "sql-result-end"}

        bad_client = SdmSqlClient(
            endpoint, "/v1/sql/query", credential_provider=_FixedCredential("Bearer invalid-token-acceptance-probe")
        )
        auth: dict[str, Any] = {}
        try:
            bad_client.submit("SELECT id FROM item_impl_detail", timeout=60)
        except SdmExecutionFailed as exc:
            auth = {"reason": exc.reason}
        assert auth == {"reason": "sql-service-refused"}

        detail = fetch_raw(G_VIEW, "detail")["item"]
        request = urllib.request.Request(
            f"{endpoint.rstrip('/')}/v1/sql/query",
            data=json.dumps({"model": G_CODE}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": bearer},
            method="POST",
        )
        with urllib.request.build_opener().open(request, timeout=60) as response:
            model_payload = json.loads(response.read().decode("utf-8"))
        assert model_payload["model_version"] == detail["asset"]["version"]
        definition_checksum = model_payload["definition_checksum"]
        assert isinstance(definition_checksum, str) and len(definition_checksum) == 64
        detail_checksum = detail["asset"]["checksum"]
        if baseline_rows:
            assert list(model_payload["columns"]) == list(baseline_rows[0])

        write_evidence(
            "sql-acceptance.json",
            {
                "model": G_CODE,
                "sqlPath": "/v1/sql/query",
                "baselineRowCount": len(baseline_rows),
                "sqlModeSubmissionCount": 4,
                "modelModeReadCount": 1,
                "baselineCallCount": 1,
                "countProjection": {"columns": columns, "matchesBaseline": rows[0]["row_total"] == len(baseline_rows)},
                "groupBy": {
                    "dimension": dimension,
                    "columns": group_columns,
                    "groupRowCount": len(group_rows),
                    "matchesBaseline": delivered_groups == baseline_groups,
                },
                "boundaryRefusal": {"statementShape": "SELECT id FROM <model> LIMIT 1", "reason": boundary["reason"]},
                "authRefusal": {"reason": auth["reason"]},
                "modelModeEcho": {
                    "modelVersion": model_payload["model_version"],
                    "definitionChecksum": definition_checksum,
                    "detailPageChecksum": detail_checksum,
                    "matchesDetailPage": definition_checksum == detail_checksum,
                    "columnCount": len(model_payload["columns"]),
                },
            },
        )
