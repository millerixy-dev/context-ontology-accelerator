# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Native registration-flow tests for VS-SDM-01 (task 2.1).

Runs the UNMODIFIED native create path end to end — ``sources_handler`` →
``idempotent_create`` → ``_create_database_source`` → namespace-tag check →
DDB put → catalog claim → ``register_lambda_catalog`` → scan-job write —
behind the ``BindingGuard`` that ``SdmSourceRoutes`` wraps it with. AWS
backends are moto's in-process fakes; the guard's registry is a real
deployment-style trust file. The management endpoint is NOT involved here:
moto intercepts the native clients in-process (which is exactly why the
endpoint's wire protocol has its own file). What is pinned here is the
REGISTRATION behavior a caller observes and the rollback semantics native
code owns: convergence under replay, isolation of the dedicated scan-job
table, conflict → source rolled back but foreign catalog untouched, and no
credential references in responses or stored state.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import uuid as uuid_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Moto pins its account id at import time; the trusted registry and the Smithy
# model agree on 000000000000, so align moto BEFORE it is imported.
os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_ENTRY_SCRIPT = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "api_entry.py"

if not (_SDM_DIR / "sdm_connector").exists() or not _ENTRY_SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ or deploy/shared/sdm-connector/ is absent from this checkout",
        allow_module_level=True,
    )

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "coa-local")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")  # refusal/rollback paths build api_response() headers
os.environ.setdefault("SOURCES_TABLE", "vs-sdm-sources")
os.environ.setdefault("SOURCE_SCAN_JOBS_TABLE", "vs-sdm-scan-jobs")
os.environ.setdefault("NAMESPACES_TABLE", "vs-sdm-namespaces")
os.environ.setdefault("IDEMPOTENCY_TABLE", "vs-sdm-idempotency")
os.environ.setdefault("BUCKET_NAME", "vs-sdm-bucket")
os.environ.pop("SCAN_QUEUE_URL", None)  # create skips its SQS enqueue; isolation of tables is what's under test
for _path in (str(_SDM_DIR),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from coa_common.constants import namespace_tag_key  # noqa: E402
from coa_sources.database.connectors.athena_catalog import derive_catalog_name  # noqa: E402
from sdm_connector.guard import BindingGuard  # noqa: E402
from sdm_connector.registry import ConnectorRegistry  # noqa: E402

# sources_handler opens the sources_handler ↔ database_routes import cycle and must
# start first; importlib keeps that order explicit where import sorting cannot.
sources_handler = importlib.import_module("coa_sources.api.sources_handler")
# An earlier-collected module (test_graph_source_entry_points) may have imported
# sources_handler before this module set its env vars; the handler captures table
# names at import, so reload in place when the captured env is stale.
if os.environ["NAMESPACES_TABLE"] != sources_handler._NAMESPACES_TABLE:
    importlib.reload(sources_handler)
database_routes = importlib.import_module("coa_sources.api.database_routes")

ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz"
FOREIGN_ARN = "arn:aws:lambda:us-east-1:000000000000:function:other-connector"
NS_A = "11111111-1111-4111-8111-111111111111"
NS_B = "22222222-2222-4222-8222-222222222222"
DATABASE = "sdm_gz"
TAG_KEY = namespace_tag_key()
FIXED_SOURCE_ID = uuid_module.UUID("fedcba98-7654-4765-8ba9-fedcba987654")
REGION = "us-east-1"


def _registry(tmp_path: Path) -> ConnectorRegistry:
    path = tmp_path / "sdm-connectors.json"
    path.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-gz": {
                        "type": "sdm",
                        "arn": ARN,
                        "endpoint": "https://semantic-studio-api.example.cn",
                        "database": DATABASE,
                        "namespaces": [NS_A, NS_B],
                        "metadataCredentialRef": "sdm-metadata",
                        "queryCredentialRef": "sdm-query",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return ConnectorRegistry.from_path(path)


@pytest.fixture(autouse=True)
def _pin_handler_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the handler's captured table names to the current env, per test.

    Other SDM suites overwrite the shared table-name env at import time, and
    pytest may import this file before them, so the names sources_handler
    captured at its own import can be stale by test time; cached DAO singletons
    would keep pointing at the old tables. Every test re-pins the names the
    moto_stack creates and drops the caches.
    """
    monkeypatch.setattr(sources_handler, "_SOURCES_TABLE", os.environ["SOURCES_TABLE"])
    monkeypatch.setattr(sources_handler, "_SOURCE_SCAN_JOBS_TABLE", os.environ["SOURCE_SCAN_JOBS_TABLE"])
    monkeypatch.setattr(sources_handler, "_NAMESPACES_TABLE", os.environ["NAMESPACES_TABLE"])
    monkeypatch.setattr(sources_handler, "_BUCKET_NAME", os.environ["BUCKET_NAME"])
    # Registration tests run without a DataZone domain: the delete flow must take
    # its no-domain cleanup skip, not an unresolvable-project retention branch.
    monkeypatch.setattr(sources_handler, "_SMUS_DOMAIN_ID", "")
    monkeypatch.setattr(sources_handler, "_dao", None)
    monkeypatch.setattr(sources_handler, "_ns_dao", None)
    monkeypatch.setattr(sources_handler, "_scan_dao", None)


@pytest.fixture(autouse=True)
def _moto_athena_absent_catalog(monkeypatch: pytest.MonkeyPatch):
    """Moto answers a missing data catalog with ``{"DataCatalog": null}`` and
    does not implement ``DeleteDataCatalog`` at all; real Athena answers 400
    ``InvalidRequestException`` "was not found" in both cases. The native
    get-then-create guard and its absence confirmation on delete are written
    against the real semantics, so the shim restores them."""
    from moto.athena.responses import AthenaResponse
    from moto.core.exceptions import JsonRESTError

    def _not_found(name: str) -> JsonRESTError:
        return JsonRESTError("InvalidRequestException", f"Catalog '{name}' was not found")

    def get_data_catalog(self):
        name = self._get_param("Name")
        catalog = self.athena_backend.get_data_catalog(name)
        if catalog is None:
            raise _not_found(name)
        return json.dumps({"DataCatalog": catalog})

    def delete_data_catalog(self):
        name = self._get_param("Name")
        if name not in self.athena_backend.data_catalogs:
            raise _not_found(name)
        del self.athena_backend.data_catalogs[name]
        return json.dumps({})

    monkeypatch.setattr(AthenaResponse, "get_data_catalog", get_data_catalog)
    # DeleteDataCatalog is entirely absent from moto; adding it is the point.
    monkeypatch.setattr(AthenaResponse, "delete_data_catalog", delete_data_catalog, raising=False)


@pytest.fixture()
def moto_stack():
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        # The code under test reads table names from os.environ, and other SDM
        # suites may have overwritten those values at import time; create the
        # tables under the same names so the stack matches in any collection order.
        for name in (os.environ["SOURCES_TABLE"], os.environ["SOURCE_SCAN_JOBS_TABLE"], os.environ["NAMESPACES_TABLE"]):
            ddb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        ddb.create_table(
            TableName=os.environ["IDEMPOTENCY_TABLE"],
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=os.environ["BUCKET_NAME"])
        boto3.client("iam", region_name=REGION).create_role(
            RoleName="connector",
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
        boto3.client("lambda", region_name=REGION).create_function(
            FunctionName="sdm-gz",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/connector",
            Handler="app.handler",
            Code={"ZipFile": b"def handler(event, ctx):\n    return {}\n"},
            Tags={TAG_KEY: f"{NS_A} {NS_B}"},
        )
        namespaces_table = os.environ["NAMESPACES_TABLE"]
        ddb.put_item(
            TableName=namespaces_table,
            Item={"PK": {"S": f"NS#{NS_A}"}, "SK": {"S": "METADATA"}, "name": {"S": "sdm-ns"}, "language": {"S": "en"}},
        )
        ddb.put_item(
            TableName=namespaces_table,
            Item={
                "PK": {"S": f"NS#{NS_B}"},
                "SK": {"S": "METADATA"},
                "name": {"S": "sdm-ns-b"},
                "language": {"S": "en"},
            },
        )
        yield ddb


@pytest.fixture()
def guard(moto_stack, tmp_path: Path) -> BindingGuard:
    return BindingGuard(_registry(tmp_path), sources_handler.handler)


def _table(moto_stack, name: str) -> Any:
    resource = boto3.resource("dynamodb", region_name=REGION)
    return resource.Table(name)


def _scan(table: Any) -> list[dict]:
    return table.scan()["Items"]


def _create_event(body: dict, client_token: str) -> dict:
    return {
        "resource": "/namespaces/{namespaceId}/sources",
        "path": f"/namespaces/{NS_A}/sources",
        "httpMethod": "POST",
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": {"namespaceId": NS_A},
        "requestContext": {"authorizer": {"principalId": "steward@example.com", "context": {}}},
        "body": json.dumps({**body, "clientToken": client_token}),
        "isBase64Encoded": False,
    }


def _sdm_create_body(table_filter: str = "item_material_requirement") -> dict:
    return {
        "sourceType": "DATABASE",
        "databaseSource": {
            "name": "sdm-gz-source",
            "metadataEnrichmentEnabled": False,
            "customConnectorConfiguration": {
                "connectorFunctionArn": ARN,
                "databaseName": DATABASE,
                "tableFilter": table_filter,
            },
        },
    }


def _get_event(source_id: str) -> dict:
    return {
        "resource": "/namespaces/{namespaceId}/sources/{sourceId}",
        "path": f"/namespaces/{NS_A}/sources/{source_id}",
        "httpMethod": "GET",
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": {"namespaceId": NS_A, "sourceId": source_id},
        "requestContext": {"authorizer": {"principalId": "steward@example.com", "context": {}}},
        "body": None,
        "isBase64Encoded": False,
    }


def _update_event(source_id: str, body: dict) -> dict:
    return {
        "resource": "/namespaces/{namespaceId}/sources/{sourceId}/metadata",
        "path": f"/namespaces/{NS_A}/sources/{source_id}/metadata",
        "httpMethod": "PUT",
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": {"namespaceId": NS_A, "sourceId": source_id},
        "requestContext": {"authorizer": {"principalId": "steward@example.com", "context": {}}},
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _delete_event(namespace_id: str, source_id: str) -> dict:
    return {
        "resource": "/namespaces/{namespaceId}/sources/{sourceId}",
        "path": f"/namespaces/{namespace_id}/sources/{source_id}",
        "httpMethod": "DELETE",
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": {"namespaceId": namespace_id, "sourceId": source_id},
        "requestContext": {"authorizer": {"principalId": "steward@example.com", "context": {}}},
        "body": None,
        "isBase64Encoded": False,
    }


# -- the create flow ---------------------------------------------------------


def test_create_registers_source_and_scan_job(guard: BindingGuard, moto_stack) -> None:
    response = guard.handle(_create_event(_sdm_create_body(), "token-create-1"), None)
    assert response["statusCode"] == 202
    created = json.loads(response["body"])
    source_id = created["sourceId"]
    assert created["status"] == "REGISTERED"

    detail = json.loads(guard.handle(_get_event(source_id), None)["body"])
    assert detail["sourceId"] == source_id
    assert detail["status"] == "REGISTERED"
    assert detail["sourceSubType"] == "CUSTOM_CONNECTOR"
    db_detail = detail["databaseDetails"]
    assert db_detail["athenaDataCatalogName"] == derive_catalog_name(source_id)
    assert db_detail["customConnectorConfiguration"]["databaseName"] == DATABASE
    assert db_detail["metadataEnrichmentEnabled"] is False

    row = next(
        item for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])) if item["SK"] == f"SRC#{source_id}"
    )
    assert row["queryable"] is False  # serve gates on this; only a verified scan may set it
    assert row["status"] == "REGISTERED"

    catalogs = boto3.client("athena", region_name=REGION).list_data_catalogs()["DataCatalogsSummary"]
    assert [catalog["CatalogName"] for catalog in catalogs] == [derive_catalog_name(source_id)]
    catalog = boto3.client("athena", region_name=REGION).get_data_catalog(Name=derive_catalog_name(source_id))[
        "DataCatalog"
    ]
    assert catalog["Parameters"] == {"function": ARN}  # moto stores the composite spelling verbatim


def test_scan_job_lands_only_in_dedicated_table(guard: BindingGuard, moto_stack) -> None:
    response = guard.handle(_create_event(_sdm_create_body(), "token-scan-isolation"), None)
    assert response["statusCode"] == 202
    source_id = json.loads(response["body"])["sourceId"]

    table_names = set(boto3.client("dynamodb", region_name=REGION).list_tables()["TableNames"])
    assert os.environ["SOURCE_SCAN_JOBS_TABLE"] in table_names
    assert "source-scan-jobs" not in table_names  # the generic worker's table never materializes here

    jobs = _scan(_table(moto_stack, os.environ["SOURCE_SCAN_JOBS_TABLE"]))
    assert len(jobs) == 1
    assert jobs[0]["PK"] == f"SRC#{source_id}"
    assert jobs[0]["status"] == "IN_PROGRESS"
    assert jobs[0]["triggerType"] == "INITIAL"
    # and nothing landed in the sources table under a scan-job-like key
    sources = _scan(_table(moto_stack, os.environ["SOURCES_TABLE"]))
    assert f"SRC#{source_id}" not in {item["PK"] for item in sources}


def test_shared_api_routes_use_distinct_scan_stores(tmp_path, moto_stack, monkeypatch):
    from sdm_connector.routes import SdmSourceRoutes

    dedicated = os.environ["SOURCE_SCAN_JOBS_TABLE"]
    generic = "generic-scan-jobs"
    client = boto3.client("dynamodb", region_name=REGION)
    schema = client.describe_table(TableName=dedicated)["Table"]
    client.create_table(
        TableName=generic,
        KeySchema=schema["KeySchema"],
        AttributeDefinitions=schema["AttributeDefinitions"],
        BillingMode="PAY_PER_REQUEST",
    )
    monkeypatch.setattr(sources_handler, "_SOURCE_SCAN_JOBS_TABLE", generic)
    routes = SdmSourceRoutes(_registry(tmp_path), scan_table=dedicated)
    response = routes._load_handler()(_create_event(_sdm_create_body(), "token-shared"), None)
    assert response["statusCode"] == 202
    assert len(_scan(_table(moto_stack, dedicated))) == 1
    assert not _scan(_table(moto_stack, generic))
    sources_handler._get_scan_dao().put({"PK": "generic", "SK": "job"})
    assert len(_scan(_table(moto_stack, generic))) == 1
    assert len(_scan(_table(moto_stack, dedicated))) == 1


def test_same_client_token_replay_converges(guard: BindingGuard, moto_stack) -> None:
    event = _create_event(_sdm_create_body(), "token-replay-1")
    first = guard.handle(event, None)
    assert first["statusCode"] == 202
    replay = guard.handle(event, None)
    assert replay["statusCode"] == 202
    assert replay["headers"].get("X-Idempotent-Replay") == "true"
    assert json.loads(replay["body"]) == json.loads(first["body"])

    source_rows = [
        item for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])) if item["SK"].startswith("SRC#")
    ]
    assert len(source_rows) == 1
    assert len(_scan(_table(moto_stack, os.environ["SOURCE_SCAN_JOBS_TABLE"]))) == 1
    catalogs = boto3.client("athena", region_name=REGION).list_data_catalogs()["DataCatalogsSummary"]
    assert len(catalogs) == 1


def test_distinct_tokens_create_independently(guard: BindingGuard, moto_stack) -> None:
    first = guard.handle(_create_event(_sdm_create_body(), "token-a"), None)
    second = guard.handle(_create_event(_sdm_create_body(), "token-b"), None)
    assert first["statusCode"] == 202 and second["statusCode"] == 202
    assert json.loads(first["body"])["sourceId"] != json.loads(second["body"])["sourceId"]
    source_rows = [
        item for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])) if item["SK"].startswith("SRC#")
    ]
    assert len(source_rows) == 2
    assert len(_scan(_table(moto_stack, os.environ["SOURCE_SCAN_JOBS_TABLE"]))) == 2
    catalogs = boto3.client("athena", region_name=REGION).list_data_catalogs()["DataCatalogsSummary"]
    assert len(catalogs) == 2


def test_conflicting_catalog_rolls_back_source_only(
    guard: BindingGuard, moto_stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    conflicting_name = derive_catalog_name(str(FIXED_SOURCE_ID))
    boto3.client("athena", region_name=REGION).create_data_catalog(
        Name=conflicting_name, Type="LAMBDA", Parameters={"function": FOREIGN_ARN}
    )

    with monkeypatch.context() as fixed_uuid:
        fixed_uuid.setattr(database_routes, "uuid", SimpleNamespace(uuid4=lambda: FIXED_SOURCE_ID), raising=True)
        response = guard.handle(_create_event(_sdm_create_body(), "token-conflict"), None)

    assert response["statusCode"] == 500
    assert "Failed to register the Athena data catalog" in json.loads(response["body"])["error"]

    # The source row and its claim are gone, no scan job was written...
    source_rows = [
        item for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])) if item["SK"].startswith("SRC#")
    ]
    assert source_rows == []
    assert _scan(_table(moto_stack, os.environ["SOURCE_SCAN_JOBS_TABLE"])) == []
    # ...but the catalog belongs to something else and must survive untouched.
    catalog = boto3.client("athena", region_name=REGION).get_data_catalog(Name=conflicting_name)["DataCatalog"]
    assert catalog["Parameters"] == {"function": FOREIGN_ARN}

    # A retry with the same token is permitted (the failed create released its claim).
    retry = guard.handle(_create_event(_sdm_create_body(), "token-conflict"), None)
    assert retry["statusCode"] == 202


def test_table_filter_update_through_guard(guard: BindingGuard, moto_stack) -> None:
    created = json.loads(guard.handle(_create_event(_sdm_create_body(), "token-update"), None)["body"])["sourceId"]
    response = guard.handle(
        _update_event(
            created,
            {
                "customConnectorConfiguration": {
                    "connectorFunctionArn": ARN,
                    "databaseName": DATABASE,
                    "tableFilter": "item_*",
                }
            },
        ),
        None,
    )
    assert response["statusCode"] == 200
    row = next(
        item for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])) if item["SK"] == f"SRC#{created}"
    )
    assert json.loads(row["configuration"])["tableFilter"] == "item_*"


def test_delete_frees_own_source_and_leaves_other_namespace_intact(guard: BindingGuard, moto_stack) -> None:
    first = json.loads(guard.handle(_create_event(_sdm_create_body(), "token-del-a"), None)["body"])["sourceId"]
    in_b = _create_event(_sdm_create_body(), "token-del-b")
    in_b["pathParameters"]["namespaceId"] = NS_B
    in_b["path"] = f"/namespaces/{NS_B}/sources"
    second = json.loads(guard.handle(in_b, None)["body"])["sourceId"]

    # No scan worker runs in this assembly, so the row stays REGISTERED, which
    # is an active-scan state and refuses deletion. Settle it the way the scan
    # worker would on failure before exercising the delete.
    _table(moto_stack, os.environ["SOURCES_TABLE"]).update_item(
        Key={"PK": f"NS#{NS_A}", "SK": f"SRC#{first}"},
        UpdateExpression="SET #s = :v",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":v": "SCAN_FAILED"},
    )

    response = guard.handle(_delete_event(NS_A, first), None)
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"sourceId": first, "status": "DELETED"}

    catalogs = {
        c["CatalogName"] for c in boto3.client("athena", region_name=REGION).list_data_catalogs()["DataCatalogsSummary"]
    }
    assert derive_catalog_name(first) not in catalogs
    assert derive_catalog_name(second) in catalogs  # the other namespace's catalog is untouched

    sources = _scan(_table(moto_stack, os.environ["SOURCES_TABLE"]))
    by_source = {item["sourceId"]: item for item in sources if item["SK"].startswith("SRC#")}
    assert first not in by_source and second in by_source  # row freed; the other namespace's row intact
    # The platform catalog claims were released exactly for the deleted source.
    claims = {item["sourceId"]: item for item in sources if not item["SK"].startswith("SRC#")}
    assert first not in claims and second in claims

    jobs = {item["PK"] for item in _scan(_table(moto_stack, os.environ["SOURCE_SCAN_JOBS_TABLE"]))}
    assert f"SRC#{first}" not in jobs and f"SRC#{second}" in jobs  # this source's scan job freed with it

    # A repeated delete converges: the row is gone, the answer is 404, and no
    # catalog or claim of the survivor is touched again.
    repeat = guard.handle(_delete_event(NS_A, first), None)
    assert repeat["statusCode"] == 404
    assert {
        c["CatalogName"] for c in boto3.client("athena", region_name=REGION).list_data_catalogs()["DataCatalogsSummary"]
    } == {derive_catalog_name(second)}


def test_no_credential_refs_in_response_or_stored_state(guard: BindingGuard, moto_stack) -> None:
    response = guard.handle(_create_event(_sdm_create_body(), "token-secrets"), None)
    assert response["statusCode"] == 202
    body = response["body"]
    assert "sdm-metadata" not in body
    assert "sdm-query" not in body
    for item in _scan(_table(moto_stack, os.environ["SOURCES_TABLE"])):
        dumped = json.dumps(item, default=str)  # DynamoDB numbers arrive as Decimal
        assert "sdm-metadata" not in dumped
        assert "sdm-query" not in dumped
