# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the inducible source projection (vs-local-inducible-source-projection).

Pinned behaviors: a fully table-reviewed ``PENDING_REVIEW`` database source
projects to ``APPROVED`` in the LIST response only (tables approved with
pending columns stay inducible, matching the catalog endpoint's predicate);
any pending or rejected table, a missing source row, an empty asset set or a
storage failure fails closed to the native bytes; counter mismatches skip the
prescreen with a warning; non-list routes, non-GET methods, non-2xx statuses
and malformed bodies pass through by identity — re-serialization happens only
when at least one ``items[].status`` actually changed.

The qualification path rides the real integration seam: moto's in-process
DynamoDB for the sources/namespaces tables and the native
``read_assets_for_datasource`` against an ephemeral loopback datazone endpoint.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_SCRIPT = _DEPLOY_DIR / "inducible_projection.py"
_DATAZONE = _DEPLOY_DIR / "datazone_endpoint.py"

if not _SCRIPT.exists() or not _DATAZONE.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )

if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_mod = _load("vs_onto_inducible_projection", _SCRIPT)
_dz = _load("vs_onto_inducible_datazone_endpoint", _DATAZONE)

from coa_common.datazone_forms import build_forms_input  # noqa: E402
from coa_common.domain_models import (  # noqa: E402
    BusinessMetadata,
    Column,
    Table,
    TechnicalMetadata,
)
from coa_common.metadata_store.reader import read_assets_for_datasource  # noqa: E402

DOMAIN = "coa-local-domain"
NS = "33333333-3333-4333-8333-333333333333"
SRC = "0899cf0d-af66-46ae-b0a1-870b1609d4dc"
SOURCES_TABLE = "test-inducible-sources"
NAMESPACES_TABLE = "test-inducible-namespaces"
ASSETS_TABLE = "test-inducible-assets"
LIST_TEMPLATE = "/namespaces/{namespaceId}/sources"
DETAIL_TEMPLATE = "/namespaces/{namespaceId}/sources/{sourceId}"


def _table(name: str, review_status: str = "APPROVED", column_reviews: tuple[str, ...] = ("APPROVED",)) -> Table:
    names = ("order_id", "amount", "memo")
    columns = [
        Column(
            name=col_name,
            data_type="numeric" if col_name == "amount" else "character varying",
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
        business_metadata=BusinessMetadata(review_status=review_status, description=f"{name} table"),
        columns=columns,
    )


def _put_asset(dz, table: Table) -> str:
    """Create one discovered-table asset; returns the asset id revisions need."""
    resp = dz.create_asset(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS,
        name=f"DS#{SRC}:{table.database}.{table.name}",
        typeIdentifier="coa::RelationalTable",
        formsInput=build_forms_input(table),
    )
    return resp["id"]


def _source_row(tables_approved: int, tables_discovered: int) -> dict[str, Any]:
    return {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "sourceId": SRC,
        "namespaceId": NS,
        "name": "orders-source",
        "sourceType": "DATABASE",
        "sourceSubType": "POSTGRESQL",
        "status": "PENDING_REVIEW",
        "tablesApproved": tables_approved,
        "tablesDiscovered": tables_discovered,
    }


def _seed(resource, tables_approved: int, tables_discovered: int, status: str = "PENDING_REVIEW") -> None:
    row = _source_row(tables_approved, tables_discovered)
    row["status"] = status
    resource.Table(SOURCES_TABLE).put_item(Item=row)
    resource.Table(NAMESPACES_TABLE).put_item(
        Item={"PK": f"NS#{NS}", "SK": "METADATA", "namespaceId": NS, "dataZoneProjectId": NS}
    )


def _summary(status: str = "PENDING_REVIEW", tables_discovered: int | None = 2) -> dict[str, Any]:
    item: dict[str, Any] = {
        "sourceId": SRC,
        "namespaceId": NS,
        "name": "orders-source",
        "sourceType": "DATABASE",
        "sourceSubType": "POSTGRESQL",
        "status": status,
        "createdAt": 1766500000,
        "updatedAt": 1766500100,
    }
    if tables_discovered is not None:
        item["tablesDiscovered"] = tables_discovered
    return item


def _list_body(**extra: Any) -> bytes:
    payload: dict[str, Any] = {"items": [_summary()]}
    payload.update(extra)
    return json.dumps(payload).encode("utf-8")


def _projection(env) -> Any:
    return _mod.InducibleSourceProjection(
        env.Table(SOURCES_TABLE),
        env.Table(NAMESPACES_TABLE),
        DOMAIN,
        read_assets_for_datasource,
        _mod._lazy_approved_databases,
        _mod._lazy_project_id_for,
    )


def _project(
    projection: Any, body: bytes, *, method: str = "GET", template: str = LIST_TEMPLATE, status: int = 200
) -> bytes:
    return projection.project_response(method, template, {"namespaceId": NS}, status, body)


def _dz_client() -> Any:
    return boto3.client(
        "datazone",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DATAZONE"],
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


def _revoke(dz, asset_id: str, table: Table) -> None:
    """Publish an asset revision replacing the form with ``table``'s, as reviews do."""
    dz.create_asset_revision(
        domainIdentifier=DOMAIN,
        identifier=asset_id,
        name=f"DS#{SRC}:{table.database}.{table.name}",
        formsInput=build_forms_input(table),
    )


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch):
    """Moto-backed sources/namespaces tables plus an ephemeral datazone endpoint."""
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        for table_name in (SOURCES_TABLE, NAMESPACES_TABLE):
            resource.create_table(
                TableName=table_name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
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
        monkeypatch.setenv("AWS_ENDPOINT_URL_DATAZONE", f"http://127.0.0.1:{httpd.server_address[1]}")
        yield resource
        httpd.shutdown()
        httpd.server_close()


def test_from_env_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INDUCIBLE_PROJECTION", raising=False)
    assert _mod.InducibleSourceProjection.from_env() is None
    monkeypatch.setenv("INDUCIBLE_PROJECTION", "0")
    assert _mod.InducibleSourceProjection.from_env() is None


def test_from_env_requires_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INDUCIBLE_PROJECTION", "1")
    monkeypatch.delenv("SMUS_DOMAIN_ID", raising=False)
    with pytest.raises(SystemExit, match="SMUS_DOMAIN_ID"):
        _mod.InducibleSourceProjection.from_env()


def test_all_tables_approved_projects_status(env) -> None:
    _seed(env, tables_approved=2, tables_discovered=2)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    _put_asset(dz, _table("order_items"))

    original = _list_body(nextToken="tok")
    projected = json.loads(_project(_projection(env), original))

    assert [item["status"] for item in projected["items"]] == ["APPROVED"]
    assert projected["nextToken"] == "tok"
    item = projected["items"][0]
    assert list(item) == list(_summary())
    for key, value in _summary().items():
        if key == "status":
            continue
        assert item[key] == value


def test_pending_or_rejected_table_stays_native(env) -> None:
    _seed(env, tables_approved=2, tables_discovered=2)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    pending_id = _put_asset(dz, _table("order_items", review_status="PENDING_REVIEW"))

    original = _list_body()
    assert _project(_projection(env), original) is original

    _revoke(dz, pending_id, _table("order_items", review_status="REJECTED"))
    assert _project(_projection(env), original) is original


def test_review_revocation_reflected_on_next_read(env, caplog: pytest.LogCaptureFixture) -> None:
    _seed(env, tables_approved=2, tables_discovered=2)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    items_id = _put_asset(dz, _table("order_items"))
    projection = _projection(env)
    assert json.loads(_project(projection, _list_body()))["items"][0]["status"] == "APPROVED"

    _revoke(dz, items_id, _table("order_items", review_status="PENDING_REVIEW"))
    # Counters still claim 2/2 (drift): the asset re-check fails closed.
    stale = _list_body()
    assert _project(projection, stale) is stale

    # Once the native counter decrement lands (1 of 2 approved): the prescreen
    # skips with a warning instead of reading assets.
    env.Table(SOURCES_TABLE).update_item(
        Key={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}"},
        UpdateExpression="SET tablesApproved = :v",
        ExpressionAttributeValues={":v": 1},
    )
    with caplog.at_level("WARNING", logger="inducible_projection"):
        decremented = _list_body()
        assert _project(projection, decremented) is decremented
        assert "projection_prescreen_skip" in caplog.text


def test_no_approved_tables_stays_quiet(env, caplog: pytest.LogCaptureFixture) -> None:
    _seed(env, tables_approved=0, tables_discovered=2)
    dz = _dz_client()
    _put_asset(dz, _table("orders", review_status="PENDING_REVIEW"))

    original = _list_body()
    with caplog.at_level("WARNING", logger="inducible_projection"):
        assert _project(_projection(env), original) is original
        assert "projection_prescreen_skip" not in caplog.text


def test_counter_mismatch_warns_and_skips(env, caplog: pytest.LogCaptureFixture) -> None:
    _seed(env, tables_approved=2, tables_discovered=5)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    _put_asset(dz, _table("order_items"))

    original = _list_body()
    with caplog.at_level("WARNING", logger="inducible_projection"):
        assert _project(_projection(env), original) is original
        assert "projection_prescreen_skip" in caplog.text
        assert "tablesApproved=2" in caplog.text and "tablesDiscovered=5" in caplog.text


def test_approved_tables_with_pending_columns_still_project(env) -> None:
    _seed(env, tables_approved=1, tables_discovered=1)
    dz = _dz_client()
    _put_asset(dz, _table("orders", column_reviews=("APPROVED", "PENDING_REVIEW", "APPROVED")))

    projected = json.loads(_project(_projection(env), _list_body()))
    assert [item["status"] for item in projected["items"]] == ["APPROVED"]


def test_missing_source_row_stays_native(env) -> None:
    resource = env
    resource.Table(NAMESPACES_TABLE).put_item(
        Item={"PK": f"NS#{NS}", "SK": "METADATA", "namespaceId": NS, "dataZoneProjectId": NS}
    )
    original = _list_body()
    assert _project(_projection(env), original) is original


def test_empty_assets_stay_native(env) -> None:
    _seed(env, tables_approved=1, tables_discovered=1)
    original = _list_body()
    assert _project(_projection(env), original) is original


def test_missing_project_stays_native(env) -> None:
    _seed(env, tables_approved=1, tables_discovered=1)
    env.Table(NAMESPACES_TABLE).delete_item(Key={"PK": f"NS#{NS}", "SK": "METADATA"})
    original = _list_body()
    assert _project(_projection(env), original) is original


def test_storage_failure_fails_closed(env, caplog: pytest.LogCaptureFixture) -> None:
    class BrokenTable:
        def get_item(self, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("dynamodb unavailable")

    projection = _mod.InducibleSourceProjection(
        BrokenTable(),
        env.Table(NAMESPACES_TABLE),
        DOMAIN,
        read_assets_for_datasource,
        _mod._lazy_approved_databases,
        _mod._lazy_project_id_for,
    )
    original = _list_body()
    with caplog.at_level("ERROR", logger="inducible_projection"):
        assert _project(projection, original) is original
        assert "projection_source_row_failed" in caplog.text


def test_non_list_routes_and_statuses_pass_through(env) -> None:
    _seed(env, tables_approved=1, tables_discovered=1)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    projection = _projection(env)
    original = _list_body()

    assert _project(projection, original, template=DETAIL_TEMPLATE) is original
    assert _project(projection, original, method="POST") is original
    assert _project(projection, original, status=403) is original
    assert _project(projection, b"") == b""


def test_malformed_and_shapeless_bodies_pass_through(env) -> None:
    projection = _projection(env)
    for body in (b"not-json", b"[]", json.dumps({"error": "boom"}).encode(), b"null"):
        assert _project(projection, body) is body


def test_items_without_candidates_pass_through(env) -> None:
    _seed(env, tables_approved=1, tables_discovered=1)
    dz = _dz_client()
    _put_asset(dz, _table("orders"))
    body = json.dumps({"items": [_summary(status="APPROVED"), _summary(status="SCAN_FAILED")]}).encode()
    assert _project(_projection(env), body) is body
