# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the EP-7 projection wiring in ``SourceRoutes``.

Pinned behaviors: the projection joins ``SourceRoutes``' ordered response
post-processor seam only when ``INDUCIBLE_PROJECTION`` is on and stays behind
the credential-alias processor; a qualifying list response comes back
projected through ``dispatch`` against real moto tables and the ephemeral
datazone endpoint; the flag-off assembly returns the native bytes unchanged
with no projection bound; and unauthorized responses are never touched. The
native handler and the authorized dispatch are faked — wiring is what's under
test here; qualification semantics live in the projection tests.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_ENTRY = _DEPLOY_DIR / "api_entry.py"
_DATAZONE = _DEPLOY_DIR / "datazone_endpoint.py"

if not _ENTRY.exists() or not _DATAZONE.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )

# api_entry imports the native authorizer/proxy at module scope; give them the
# minimal import-time environment before loading.
os.environ.setdefault("ONTOLOGY_ENGINE_ENDPOINT", "http://127.0.0.1:8336")
os.environ.setdefault("JWKS_ISSUER", "http://127.0.0.1:8081/realms/coa-local-test")
os.environ.setdefault("AWS_REGION", "us-east-1")
if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_entry = _load("vs_onto_api_entry", _ENTRY)
_dz = _load("vs_onto_wiring_datazone_endpoint", _DATAZONE)
SourceRoutes = _entry.SourceRoutes

NS = "33333333-3333-4333-8333-333333333333"
SRC = "0899cf0d-af66-46ae-b0a1-870b1609d4dc"
DOMAIN = "coa-local-domain"
SOURCES_TABLE = "test-wiring-sources"
NAMESPACES_TABLE = "test-wiring-namespaces"
ASSETS_TABLE = "test-wiring-assets"
LIST_TEMPLATE = "/namespaces/{namespaceId}/sources"
_DENY_BODY = json.dumps({"message": "User is not authorized to access this resource with an explicit deny"}).encode()


def _list_body(status: str = "PENDING_REVIEW") -> bytes:
    return json.dumps(
        {
            "items": [
                {
                    "sourceId": SRC,
                    "namespaceId": NS,
                    "name": "orders-source",
                    "sourceType": "DATABASE",
                    "status": status,
                }
            ]
        }
    ).encode()


def _canned_dispatch(response: bytes, status: int = 200):
    def fake(**_kwargs: Any) -> tuple[int, list[tuple[str, str]], bytes]:
        return status, [("content-type", "application/json")], response

    return fake


def _dispatch(routes: Any) -> tuple[int, bytes]:
    status, _headers, resp = routes.dispatch(
        "GET",
        f"/namespaces/{NS}/sources",
        "sourceType=DATABASE",
        {},
        "",
        LIST_TEMPLATE,
        {"namespaceId": NS},
    )
    return status, resp


def test_relocated_entry_loads_generated_preflight_contracts() -> None:
    """Canonical Mac layout must still expose the generated browser CORS routes."""
    assert _entry._OPENAPI_DIR == _REPO_ROOT / "smithy-generated" / "openapi" / "openapi"
    preflight = _entry._load_mock_preflight()
    methods, headers = preflight["/namespaces/{namespaceId}/sources"]
    assert "POST" in methods
    assert "Authorization" in headers


@pytest.fixture()
def moto_stack(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Moto tables, ephemeral datazone and a fully approved source row."""
    monkeypatch.setenv("SOURCES_TABLE", SOURCES_TABLE)
    monkeypatch.setenv("NAMESPACES_TABLE", NAMESPACES_TABLE)
    monkeypatch.setenv("SMUS_DOMAIN_ID", DOMAIN)
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (SOURCES_TABLE, NAMESPACES_TABLE):
            resource.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        resource.Table(SOURCES_TABLE).put_item(
            Item={
                "PK": f"NS#{NS}",
                "SK": f"SRC#{SRC}",
                "sourceId": SRC,
                "namespaceId": NS,
                "sourceType": "DATABASE",
                "status": "PENDING_REVIEW",
                "tablesApproved": 1,
                "tablesDiscovered": 1,
            }
        )
        resource.Table(NAMESPACES_TABLE).put_item(
            Item={"PK": f"NS#{NS}", "SK": "METADATA", "namespaceId": NS, "dataZoneProjectId": NS}
        )
        store = _dz.AssetStore(None, ASSETS_TABLE)
        store.ensure_table()
        httpd = _dz.ThreadingHTTPServer(("127.0.0.1", 0), _dz.Handler)
        httpd.daemon_threads = True
        httpd.store = store
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        monkeypatch.setenv("AWS_ENDPOINT_URL_DATAZONE", f"http://127.0.0.1:{httpd.server_address[1]}")
        boto3.client(
            "datazone",
            endpoint_url=os.environ["AWS_ENDPOINT_URL_DATAZONE"],
            region_name="us-east-1",
            aws_access_key_id="local",
            aws_secret_access_key="local",
        ).create_asset(
            domainIdentifier=DOMAIN,
            owningProjectIdentifier=NS,
            name=f"DS#{SRC}:pc_insurance.orders",
            typeIdentifier="coa::RelationalTable",
            formsInput=json.loads(json.dumps(_approved_forms())),
        )
        yield resource
        httpd.shutdown()
        httpd.server_close()


def _approved_forms() -> list[dict[str, str]]:
    from coa_common.datazone_forms import build_forms_input
    from coa_common.domain_models import BusinessMetadata, Column, Table, TechnicalMetadata

    table = Table(
        name="orders",
        database="pc_insurance",
        data_source_id=f"DS#{SRC}",
        namespace_id=NS,
        technical_metadata=TechnicalMetadata(column_count=1),
        business_metadata=BusinessMetadata(review_status="APPROVED", description="orders"),
        columns=[
            Column(name="order_id", data_type="numeric", business_metadata=BusinessMetadata(review_status="APPROVED"))
        ],
    )
    return build_forms_input(table)


def _swap_handles(routes: Any, resource: Any) -> None:
    """Point the projection's boto3 handles (built for ExtendDB) at moto."""
    assert routes._projection is not None
    routes._projection._sources = resource.Table(SOURCES_TABLE)
    routes._projection._namespaces = resource.Table(NAMESPACES_TABLE)


def test_dispatch_projects_qualifying_source(monkeypatch: pytest.MonkeyPatch, moto_stack: Any) -> None:
    monkeypatch.setenv("INDUCIBLE_PROJECTION", "1")
    monkeypatch.setattr(
        SourceRoutes, "_load_handler", staticmethod(lambda: lambda event, ctx: {"statusCode": 200, "body": ""})
    )
    routes = SourceRoutes()
    assert routes._projection is not None
    assert [p.__name__ for p in routes._post_processors] == ["_project_response"]
    _swap_handles(routes, moto_stack)

    native = _list_body()
    monkeypatch.setattr(_entry, "_dispatch_authorized", _canned_dispatch(native))
    status, resp = _dispatch(routes)
    assert status == 200
    assert json.loads(resp)["items"][0]["status"] == "APPROVED"
    assert json.loads(resp)["items"][0]["name"] == "orders-source"


def test_projection_disabled_keeps_native_bytes(monkeypatch: pytest.MonkeyPatch, moto_stack: Any) -> None:
    monkeypatch.delenv("INDUCIBLE_PROJECTION", raising=False)
    monkeypatch.setattr(
        SourceRoutes, "_load_handler", staticmethod(lambda: lambda event, ctx: {"statusCode": 200, "body": ""})
    )
    routes = SourceRoutes()
    assert routes._projection is None
    assert routes._post_processors == []

    native = _list_body()
    monkeypatch.setattr(_entry, "_dispatch_authorized", _canned_dispatch(native))
    status, resp = _dispatch(routes)
    assert status == 200
    assert resp is native


def test_dispatch_unauthorized_never_projects(monkeypatch: pytest.MonkeyPatch, moto_stack: Any) -> None:
    monkeypatch.setenv("INDUCIBLE_PROJECTION", "1")
    monkeypatch.setattr(
        SourceRoutes, "_load_handler", staticmethod(lambda: lambda event, ctx: {"statusCode": 200, "body": ""})
    )
    routes = SourceRoutes()
    _swap_handles(routes, moto_stack)
    monkeypatch.setattr(_entry, "_dispatch_authorized", _canned_dispatch(_DENY_BODY, status=403))
    status, resp = _dispatch(routes)
    assert status == 403
    assert resp == _DENY_BODY


def test_alias_processor_runs_before_projection(
    monkeypatch: pytest.MonkeyPatch, moto_stack: Any, tmp_path: Path
) -> None:
    credentials = tmp_path / "jdbc-credentials.json"
    credentials.write_text(
        json.dumps(
            {
                "version": 1,
                "secrets": [
                    {
                        "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/orders",
                        "username": "pc_app",
                        "password": "secret",
                        "tags": {"coa:namespace": NS},
                    }
                ],
            }
        )
    )
    credentials.chmod(0o600)
    monkeypatch.setenv("INDUCIBLE_PROJECTION", "1")
    monkeypatch.setenv("CREDENTIAL_ALIAS", "1")
    monkeypatch.setenv("JDBC_CREDENTIALS_FILE", str(credentials))
    monkeypatch.setattr(
        SourceRoutes, "_load_handler", staticmethod(lambda: lambda event, ctx: {"statusCode": 200, "body": ""})
    )
    routes = SourceRoutes()
    assert routes._aliases is not None and routes._projection is not None
    assert [p.__name__ for p in routes._post_processors] == ["_collapse_response", "_project_response"]
