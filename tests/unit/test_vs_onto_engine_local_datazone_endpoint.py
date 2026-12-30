# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local DataZone asset compat endpoint (vs-jdbc-source-local 4.4).

The native write path (``metadata_writer.write_to_datazone`` → ``SMUSClient``)
and the native table routes (ListTables/GetTable/review/metadata-update via
``search_assets``/``get_asset``/``create_asset_revision``) run a plain boto3
``datazone`` client against this endpoint. So these tests drive REAL boto3
datazone clients — with exactly the kwargs the native callers send — over an
ephemeral loopback server, so a response botocore cannot parse fails here, not
in a scan. The store's DynamoDB sits behind moto's in-process backend: moto
intercepts only the default endpoint chain, so the store is built with
``endpoint_url=None`` (and stale endpoint env overrides are cleared).

Pinned behaviors: asset create/get/revise/delete roundtrip, native
CoaTableMetadata forms surviving the wire verbatim (including a parse-back
through ``deserialize_form``), project-scoped Search with name matching and
pagination, the namespace-flow project operations, shaped 404s, the unknown
route/bad body refusals, and the startup ``self_check``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import uuid
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "datazone_endpoint.py"

if not _SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vs_onto_datazone_endpoint", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vs_onto_datazone_endpoint"] = module
    spec.loader.exec_module(module)
    return module


_mod = _load()

from coa_common.datazone_forms import build_forms_input, deserialize_form, serialize_form  # noqa: E402
from coa_common.domain_models import BusinessMetadata, Column, ForeignKey, PrimaryKey, Table  # noqa: E402

ASSETS_TABLE = "test-datazone-assets"
DOMAIN = "test-domain"
NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
SRC = "0f1e2d3c-1111-4222-8333-444455556666"
DB = "pc_insurance"
ORDERS = f"DS#{SRC}:{DB}.orders"
ORDERS_ITEMS = f"DS#{SRC}:{DB}.orders_items"


def _forms_output_of(forms_input: list[dict[str, str]]) -> list[dict[str, str]]:
    """DataZone's wire output renames a form's ``typeIdentifier`` to ``typeName``."""
    return [
        {"formName": form["formName"], "typeName": form["typeIdentifier"], "content": form["content"]}
        for form in forms_input
    ]


USERS = f"DS#{SRC}:{DB}.users"


def _orders_table() -> Table:
    return Table(
        name="orders",
        database=DB,
        data_source_id=f"DS#{SRC}",
        namespace_id=NS_A,
        columns=[
            Column(name="order_id", data_type="character varying", nullable=False),
            Column(name="amount", data_type="numeric"),
        ],
        primary_key=PrimaryKey(columns=["order_id"], source="DETERMINISTIC", confidence=1.0),
        foreign_keys=[
            ForeignKey(
                column="customer_id",
                target_table=f"{DB}.customers",
                target_column="customer_id",
                source="DETERMINISTIC",
                confidence=1.0,
            )
        ],
    )


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch):
    """Ephemeral loopback server; the AssetStore's DynamoDB rides moto's backend."""
    # A stale endpoint override would route the store (and moto traffic) to a dead URL.
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        store = _mod.AssetStore(None, ASSETS_TABLE)
        store.ensure_table()
        httpd = _mod.ThreadingHTTPServer(("127.0.0.1", 0), _mod.Handler)
        httpd.daemon_threads = True
        httpd.store = store
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()
            httpd.server_close()


@pytest.fixture()
def dz(server):
    """A real boto3 datazone client pointed at the compat endpoint."""
    return boto3.client(
        "datazone",
        endpoint_url=server,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


def _create(dz, name: str, project: str = NS_A, forms_input: list | None = None) -> str:
    kwargs: dict = {
        "domainIdentifier": DOMAIN,
        "owningProjectIdentifier": project,
        "name": name,
        "typeIdentifier": "coa::RelationalTable",
    }
    if forms_input:
        kwargs["formsInput"] = forms_input
    resp = dz.create_asset(**kwargs)
    assert resp["name"] == name
    assert resp["owningProjectId"] == project
    return resp["id"]


def test_asset_roundtrip_with_native_forms(dz) -> None:
    """create → get keeps the native CoaTableMetadata form intact, parse-back included."""
    forms_input = build_forms_input(_orders_table())
    asset_id = _create(dz, ORDERS, forms_input=forms_input)

    detail = dz.get_asset(domainIdentifier=DOMAIN, identifier=asset_id)
    assert detail["id"] == asset_id
    assert detail["name"] == ORDERS
    assert detail["owningProjectId"] == NS_A
    assert detail["revision"] == "1"
    assert detail["formsOutput"] == _forms_output_of(forms_input)

    content = json.loads(detail["formsOutput"][0]["content"])
    table = deserialize_form(content, data_source_id=f"DS#{SRC}")
    assert table.name == "orders"
    assert table.database == DB
    assert table.table_id == f"{DB}.orders"
    assert [c.name for c in table.columns] == ["order_id", "amount"]
    assert [c.data_type for c in table.columns] == ["character varying", "numeric"]
    assert table.primary_key.columns == ["order_id"]
    assert table.foreign_keys[0].target_table == f"{DB}.customers"
    assert table.foreign_keys[0].target_column == "customer_id"


def test_native_form_shape_matches_smithy_flat_structure() -> None:
    """The form the test drives is genuinely the native flat serialize_form shape."""
    form = serialize_form(_orders_table())
    assert form["tableName"] == "orders"
    assert form["databaseName"] == DB
    assert form["dataSourceId"] == f"DS#{SRC}"
    assert form["reviewStatus"] == "PENDING_REVIEW"  # the domain model's default for undiscovered-review tables
    for key in ("columns", "foreignKeys", "primaryKeyColumns"):
        assert isinstance(form[key], str) and json.loads(form[key])  # complex members are JSON strings


def test_revision_replaces_forms_and_bumps_revision(dz) -> None:
    """Review writes go through create_asset_revision: same id, new forms, revision+1."""
    asset_id = _create(dz, ORDERS, forms_input=build_forms_input(_orders_table()))
    approved = replace(
        _orders_table(),
        business_metadata=BusinessMetadata(review_status="APPROVED", description="保险订单表"),
    )
    resp = dz.create_asset_revision(
        domainIdentifier=DOMAIN,
        identifier=asset_id,
        name=ORDERS,
        description="reviewed",
        formsInput=build_forms_input(approved),
    )
    assert resp["id"] == asset_id
    assert resp["owningProjectId"] == NS_A

    detail = dz.get_asset(domainIdentifier=DOMAIN, identifier=asset_id)
    assert detail["revision"] == "2"
    content = json.loads(detail["formsOutput"][0]["content"])
    table = deserialize_form(content, data_source_id=f"DS#{SRC}")
    assert table.business_metadata.review_status == "APPROVED"
    assert table.business_metadata.description == "保险订单表"


def test_delete_removes_and_get_is_shaped_404(dz) -> None:
    asset_id = _create(dz, ORDERS)
    assert set(dz.delete_asset(domainIdentifier=DOMAIN, identifier=asset_id)) == {"ResponseMetadata"}

    with pytest.raises(ClientError) as excinfo:
        dz.get_asset(domainIdentifier=DOMAIN, identifier=asset_id)
    err = excinfo.value.response
    assert err["Error"]["Code"] == "ResourceNotFoundException"
    assert err["ResponseMetadata"]["HTTPStatusCode"] == 404

    with pytest.raises(ClientError) as excinfo:
        dz.delete_asset(domainIdentifier=DOMAIN, identifier=asset_id)
    assert excinfo.value.response["Error"]["Code"] == "ResourceNotFoundException"


def test_revision_on_missing_asset_is_404(dz) -> None:
    with pytest.raises(ClientError) as excinfo:
        dz.create_asset_revision(domainIdentifier=DOMAIN, identifier="absent", name=ORDERS)
    assert excinfo.value.response["Error"]["Code"] == "ResourceNotFoundException"
    assert excinfo.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_foreign_domain_sees_nothing(dz) -> None:
    """Domain scoping mirrors DataZone: a foreign domainIdentifier finds no asset."""
    asset_id = _create(dz, ORDERS)
    with pytest.raises(ClientError) as get_exc:
        dz.get_asset(domainIdentifier="other-domain", identifier=asset_id)
    assert get_exc.value.response["Error"]["Code"] == "ResourceNotFoundException"
    assert get_exc.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404
    with pytest.raises(ClientError) as rev_exc:
        dz.create_asset_revision(domainIdentifier="other-domain", identifier=asset_id, name="renamed")
    assert rev_exc.value.response["Error"]["Code"] == "ResourceNotFoundException"
    with pytest.raises(ClientError) as del_exc:
        dz.delete_asset(domainIdentifier="other-domain", identifier=asset_id)
    assert del_exc.value.response["Error"]["Code"] == "ResourceNotFoundException"
    page = dz.search(
        domainIdentifier="other-domain",
        owningProjectIdentifier=NS_A,
        searchScope="ASSET",
        searchText=ORDERS,
    )
    assert page["items"] == []
    assert page["totalMatchCount"] == 0
    assert dz.get_asset(domainIdentifier=DOMAIN, identifier=asset_id)["id"] == asset_id


def test_search_is_project_scoped_and_matches_names(dz) -> None:
    """Substring name matching covers prefix lookups; other projects never leak."""
    orders_id = _create(dz, ORDERS)
    _create(dz, ORDERS_ITEMS)
    _create(dz, USERS)
    _create(dz, f"DS#{SRC}:other_db.orders", project=NS_B)

    page = dz.search(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS_A,
        searchScope="ASSET",
        searchText=f"DS#{SRC}:{DB}.orders",
        searchIn=[{"attribute": "name"}],
        maxResults=50,
    )
    names = {item["assetItem"]["name"] for item in page["items"]}
    ids = {item["assetItem"]["identifier"] for item in page["items"]}
    assert names == {ORDERS, ORDERS_ITEMS}  # exact-name filtering stays the caller's job
    assert orders_id in ids
    assert page["totalMatchCount"] == 2

    empty = dz.search(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS_A,
        searchScope="ASSET",
        searchText=f"DS#{SRC}:{DB}.users",
        searchIn=[{"attribute": "name"}],
        maxResults=50,
    )
    assert [item["assetItem"]["name"] for item in empty["items"]] == [USERS]


def test_search_pagination_walks_all_pages(dz) -> None:
    for i in range(5):
        _create(dz, f"DS#{SRC}:{DB}.t{i}")
    token = None
    seen: list[str] = []
    pages = 0
    while True:
        kwargs: dict = {
            "domainIdentifier": DOMAIN,
            "owningProjectIdentifier": NS_A,
            "searchScope": "ASSET",
            "searchText": f"DS#{SRC}:",
            "searchIn": [{"attribute": "name"}],
            "maxResults": 2,
        }
        if token:
            kwargs["nextToken"] = token
        page = dz.search(**kwargs)
        seen.extend(item["assetItem"]["name"] for item in page["items"])
        pages += 1
        token = page.get("nextToken")
        if not token:
            break
    assert pages == 3
    assert len(seen) == 5
    assert seen == sorted(seen)  # stable order: an offset cursor, not a shuffled page


def test_search_include_forms_and_invalid_token(dz) -> None:
    forms_input = build_forms_input(_orders_table())
    _create(dz, ORDERS, forms_input=forms_input)
    with_forms = dz.search(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS_A,
        searchScope="ASSET",
        searchText=f"DS#{SRC}:{DB}.orders",
        searchIn=[{"attribute": "name"}],
        additionalAttributes=["FORMS"],
        maxResults=10,
    )
    carried = with_forms["items"][0]["assetItem"]["additionalAttributes"]["formsOutput"]
    assert carried == _forms_output_of(forms_input)

    without = dz.search(
        domainIdentifier=DOMAIN,
        owningProjectIdentifier=NS_A,
        searchScope="ASSET",
        searchText=f"DS#{SRC}:{DB}.orders",
        searchIn=[{"attribute": "name"}],
        maxResults=10,
    )
    assert "additionalAttributes" not in without["items"][0]["assetItem"]

    with pytest.raises(ClientError) as excinfo:
        dz.search(
            domainIdentifier=DOMAIN,
            owningProjectIdentifier=NS_A,
            searchScope="ASSET",
            searchText="x",
            nextToken="!!!not-base64!!!",
        )
    assert excinfo.value.response["Error"]["Code"] == "ValidationException"


def test_project_operations_answer_the_namespace_flow(dz) -> None:
    resp = dz.create_project(domainIdentifier=DOMAIN, name=NS_A, description="namespace flow")
    assert resp["id"] == NS_A
    assert resp["name"] == NS_A

    membership = dz.create_project_membership(
        domainIdentifier=DOMAIN,
        projectIdentifier=NS_A,
        member={"userIdentifier": "user-1"},
        designation="PROJECT_CONTRIBUTOR",
    )
    assert set(membership) == {"ResponseMetadata"}
    deleted = dz.delete_project(domainIdentifier=DOMAIN, identifier=NS_A, skipDeletionCheck=False)
    assert set(deleted) == {"ResponseMetadata"}


def test_project_operations_reject_non_uuid_names(dz) -> None:
    with pytest.raises(ClientError) as excinfo:
        dz.create_project(domainIdentifier=DOMAIN, name="not-a-uuid")
    assert excinfo.value.response["Error"]["Code"] == "ValidationException"
    assert excinfo.value.response["ResponseMetadata"]["HTTPStatusCode"] == 400

    with pytest.raises(ClientError):
        dz.create_project_membership(
            domainIdentifier=DOMAIN,
            projectIdentifier=NS_A,
            member={"userIdentifier": ""},
            designation="PROJECT_CONTRIBUTOR",
        )

    with pytest.raises(ClientError):
        dz.delete_project(domainIdentifier=DOMAIN, identifier="junk")


def test_unknown_route_and_non_object_body_are_refused(server) -> None:
    import urllib.error
    import urllib.request

    def post(path: str, body: bytes) -> tuple[int, dict]:
        request = urllib.request.Request(
            server + path,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    status, body = post("/v2/domains/x/nonsense", b"{}")
    assert status == 400
    assert body["__type"] == "UnknownOperationException"

    status, body = post(f"/v2/domains/{DOMAIN}/assets", b"[]")
    assert status == 400
    assert body["__type"] == "ValidationException"


def test_self_check_passes_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        store = _mod.AssetStore(None, "test-selfcheck-assets")
        store.ensure_table()
        store.ensure_table()  # idempotent second call
        _mod.self_check(store)
        leftover = store.search(
            {"owningProjectIdentifier": str(uuid.UUID(int=0)), "searchText": "selfcheck", "maxResults": 10}
        )
        assert leftover["items"] == []


def test_search_walks_every_dynamodb_scan_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single 1 MB DynamoDB scan page must not hide assets from bulk review."""
    with mock_aws():
        store = _mod.AssetStore(None, ASSETS_TABLE)
        store.ensure_table()
        first = {"assetId": "a1", "domainId": DOMAIN, "projectId": NS_A, "name": f"DS#{SRC}:{DB}.t1"}
        second = {"assetId": "a2", "domainId": DOMAIN, "projectId": NS_A, "name": f"DS#{SRC}:{DB}.t2"}
        calls: list[dict] = []

        def fake_scan(**kwargs):
            calls.append(dict(kwargs))
            if "ExclusiveStartKey" not in kwargs:
                return {"Items": [first], "LastEvaluatedKey": {"assetId": "a1"}}
            return {"Items": [second]}

        monkeypatch.setattr(store._table, "scan", fake_scan)
        result = store.search(
            {
                "domainIdentifier": DOMAIN,
                "owningProjectIdentifier": NS_A,
                "searchText": f"DS#{SRC}:",
                "maxResults": 50,
            }
        )
        assert [item["assetItem"]["name"] for item in result["items"]] == [first["name"], second["name"]]
        assert calls[0].get("ConsistentRead") is True
        assert calls[1]["ExclusiveStartKey"] == {"assetId": "a1"}
