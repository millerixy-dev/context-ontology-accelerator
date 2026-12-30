# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local data catalog endpoint (vs-jdbc-source-local 5.2).

The native induction path fetches ``GET {DATA_CATALOG_URL}/api/v1/catalogs/{id}``
and feeds the response into proposal generation expecting catalog_reader's
nested shape. These tests drive the endpoint over its real integration seam:
the native ``read_assets_for_datasource`` parses CoaTableMetadata forms from an
ephemeral loopback instance of the datazone endpoint (its boto3 datazone client
honors ``AWS_ENDPOINT_URL_DATAZONE``), while the sources/namespaces tables ride
moto's in-process backend. Pinned: approved-only table and column filtering,
the induction column/key mapping, the empty catalog, missing sources (404),
and the wire shape the engine's ``httpx`` client parses.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import ModuleType

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CATALOG = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "data_catalog_endpoint.py"
_DATAZONE = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "datazone_endpoint.py"

if not _CATALOG.exists() or not _DATAZONE.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_mod = _load("vs_onto_data_catalog_endpoint", _CATALOG)
_dz = _load("vs_onto_datazone_endpoint", _DATAZONE)

from coa_common.datazone_forms import build_forms_input  # noqa: E402
from coa_common.domain_models import (  # noqa: E402
    BusinessMetadata,
    Column,
    ForeignKey,
    PrimaryKey,
    Table,
    TechnicalMetadata,
)
from coa_common.metadata_store.reader import read_assets_for_datasource  # noqa: E402

DOMAIN = "coa-local-domain"
NS = "33333333-3333-4333-8333-333333333333"
SRC = "0899cf0d-af66-46ae-b0a1-870b1609d4dc"
SOURCES_TABLE = "test-catalog-sources"
NAMESPACES_TABLE = "test-catalog-namespaces"
ASSETS_TABLE = "test-catalog-assets"


def _table(name: str, review_status: str = "APPROVED", column_reviews: tuple[str, ...] = ("APPROVED",)) -> Table:
    """A pc_insurance-shaped Table with per-table and per-column review status."""
    names = ("order_id", "amount", "memo")
    columns = [
        Column(
            name=col_name,
            data_type="character varying" if col_name != "amount" else "numeric",
            nullable=col_name == "memo",
            business_metadata=BusinessMetadata(review_status=col_review, description=f"{col_name} column"),
        )
        for col_name, col_review in zip(names, column_reviews, strict=False)
    ]
    return Table(
        name=name,
        database="pc_insurance",
        data_source_id=f"DS#{SRC}",
        namespace_id=NS,
        database_description="insurance orders schema",
        technical_metadata=TechnicalMetadata(column_count=len(columns)),
        business_metadata=BusinessMetadata(
            review_status=review_status,
            description=f"{name} table",
            synonyms=["orders"],
            glossary_terms=["insurance"],
            tags=["pii"],
        ),
        primary_key=PrimaryKey(columns=["order_id"], source="DETERMINISTIC", confidence=1.0),
        foreign_keys=[
            ForeignKey(
                column="customer_id",
                target_table="pc_insurance.customers",
                target_column="customer_id",
                source="DETERMINISTIC",
                confidence=1.0,
            )
        ],
        columns=columns,
    )


def _put_asset(dz, table: Table) -> None:
    """Write one discovered-table asset named the way metadata_writer does."""
    resp = dz.create_asset(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS,
        name=f"DS#{SRC}:{table.database}.{table.name}",
        typeIdentifier="coa::RelationalTable",
        formsInput=build_forms_input(table),
    )
    assert resp["name"] == f"DS#{SRC}:{table.database}.{table.name}"


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch):
    """Moto-backed sources/namespaces tables plus an ephemeral datazone endpoint."""
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        for table_name, hash_key in ((SOURCES_TABLE, "PK"), (NAMESPACES_TABLE, "PK")):
            resource.create_table(
                TableName=table_name,
                KeySchema=[{"AttributeName": hash_key, "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": hash_key, "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        store = _dz.AssetStore(None, ASSETS_TABLE)
        store.ensure_table()
        httpd = _dz.ThreadingHTTPServer(("127.0.0.1", 0), _dz.Handler)
        httpd.daemon_threads = True
        httpd.store = store
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        datazone_url = f"http://127.0.0.1:{httpd.server_address[1]}"
        # The native asset reader builds a plain boto3 datazone client; the
        # service-level endpoint env var routes it at the ephemeral stub.
        monkeypatch.setenv("AWS_ENDPOINT_URL_DATAZONE", datazone_url)
        yield resource
        httpd.shutdown()
        httpd.server_close()


def _catalog_deps(env):
    return env.Table(SOURCES_TABLE), env.Table(NAMESPACES_TABLE)


def _seed_source(resource, status: str = "PENDING_REVIEW") -> None:
    resource.Table(SOURCES_TABLE).put_item(
        Item={
            "PK": f"NS#{NS}",
            "SK": f"SRC#{SRC}",
            "sourceId": SRC,
            "namespaceId": NS,
            "name": "orders-source",
            "sourceType": "DATABASE",
            "status": status,
        }
    )
    resource.Table(NAMESPACES_TABLE).put_item(
        Item={"PK": f"NS#{NS}", "SK": "METADATA", "namespaceId": NS, "dataZoneProjectId": NS}
    )


def _build(env) -> dict:
    sources, namespaces = _catalog_deps(env)
    return _mod.build_catalog(sources, namespaces, read_assets_for_datasource, SRC, DOMAIN)


def test_approved_tables_and_columns_only(env) -> None:
    """PENDING tables and PENDING columns never reach the catalog."""
    _seed_source(env)
    dz = boto3.client(
        "datazone",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DATAZONE"],
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    _put_asset(
        dz, _table("orders", review_status="APPROVED", column_reviews=("APPROVED", "APPROVED", "PENDING_REVIEW"))
    )
    _put_asset(dz, _table("orders_pending", review_status="PENDING_REVIEW"))

    catalog = _build(env)
    assert catalog["datasourceId"] == SRC
    assert catalog["sourceType"] == "DATABASE"
    assert [db["name"] for db in catalog["databases"]] == ["pc_insurance"]
    tables = catalog["databases"][0]["tables"]
    assert [t["name"] for t in tables] == ["orders"]
    assert [c["name"] for c in tables[0]["columns"]] == ["order_id", "amount"]


def test_column_and_key_mapping(env) -> None:
    """The induction shape: types, PK, FK provenance, business metadata."""
    _seed_source(env)
    dz = boto3.client(
        "datazone",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DATAZONE"],
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    _put_asset(dz, _table("orders"))

    table = _build(env)["databases"][0]["tables"][0]
    assert table["businessMetadata"]["description"] == "orders table"
    assert table["businessMetadata"]["reviewStatus"] == "APPROVED"
    assert table["primaryKey"] == {"columns": ["order_id"], "source": "DETERMINISTIC", "confidence": 1.0}
    assert table["foreignKeys"] == [
        {
            "column": "customer_id",
            "targetTable": "pc_insurance.customers",
            "targetColumn": "customer_id",
            "source": "DETERMINISTIC",
            "confidence": 1.0,
            "reviewStatus": "",
            "targetDatasourceId": "",
            "provenance": "",
        }
    ]
    column = table["columns"][0]
    assert column["name"] == "order_id"
    assert column["type"] == "character varying"
    assert column["nullable"] is False
    assert column["businessMetadata"]["reviewStatus"] == "APPROVED"
    assert table["technicalMetadata"]["columnCount"] == 1


def test_empty_catalog_when_nothing_approved(env) -> None:
    """A scanned source with no approved tables yields an empty databases list."""
    _seed_source(env)
    catalog = _build(env)
    assert catalog == {"datasourceId": SRC, "sourceType": "DATABASE", "databases": []}


def test_missing_source_raises(env) -> None:
    """An unknown datasource id raises the not-found error the route maps to 404."""
    _seed_source(env)
    sources, namespaces = _catalog_deps(env)
    missing = "00000000-0000-4000-8000-000000000000"
    with pytest.raises(_mod.SourceNotFoundError):
        _mod.build_catalog(sources, namespaces, read_assets_for_datasource, missing, DOMAIN)


def test_http_route_serves_engine_shape(env, monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /api/v1/catalogs/{id}: the JSON the engine's httpx client parses."""
    import urllib.error
    import urllib.request

    _seed_source(env)
    monkeypatch.setattr(_mod, "LISTEN_HOST", "127.0.0.1")
    monkeypatch.setattr(_mod, "LISTEN_PORT", 0)
    monkeypatch.setattr(_mod, "DDB_ENDPOINT", None)
    monkeypatch.setattr(_mod, "SOURCES_TABLE", SOURCES_TABLE)
    monkeypatch.setattr(_mod, "NAMESPACES_TABLE", NAMESPACES_TABLE)
    monkeypatch.setattr(_mod, "SMUS_DOMAIN_ID", DOMAIN)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "local")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "local")
    server = _mod.CatalogServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/api/v1/catalogs/{SRC}") as resp:
            body = json.loads(resp.read())
            assert resp.status == 200
        assert body["datasourceId"] == SRC
        assert body["databases"] == []
        missing = "00000000-0000-4000-8000-000000000000"
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{base}/api/v1/catalogs/{missing}")
        assert excinfo.value.code == 404
        assert "not found" in json.loads(excinfo.value.read())["error"]
    finally:
        server.httpd.shutdown()
        server.httpd.server_close()
