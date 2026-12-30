# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Wire-protocol tests for the VS-SDM-01 Lambda/Athena management endpoint.

These tests run the REAL native code paths (``check_connector_namespace_binding``,
``register_lambda_catalog``, ``delete_lambda_catalog``) with real boto3 clients
against the loopback endpoint — deliberately WITHOUT ``mock_aws``: moto
intercepts every boto3 call in-process, which would mean the clients never
reach the endpoint's wire and the protocol (rest-json tags, Athena JSON 1.1
targets, error codes) would go untested. The endpoint's DDB backends are
injected doubles, so nothing here needs an emulator either.

What is pinned: the endpoint serves exactly the operations the native create /
delete flows call, with the error semantics the native reader expects
(``InvalidRequestException`` + "not found" for absent catalogs, duplicate
creates indistinguishable from any 400, composite function parameters rewritten
the way Athena reads them back, conditional-put convergence under a create
race), and it refuses to register a catalog that does not derive from a trusted
source row.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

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
# botocore signs every request even against a loopback endpoint; these are the
# same throwaway credentials the moto tests use and never leave the process.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SECURITY_TOKEN", "testing")
for _path in (str(_SDM_DIR),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from coa_common.constants import namespace_tag_key  # noqa: E402
from coa_sources.database.connector_binding import check_connector_namespace_binding  # noqa: E402
from coa_sources.database.connectors import athena_catalog  # noqa: E402
from coa_sources.database.connectors.athena_catalog import (  # noqa: E402
    AthenaCatalogConflictError,
    AthenaCatalogError,
    delete_lambda_catalog,
    derive_catalog_name,
    register_lambda_catalog,
)
from sdm_connector.management_endpoint import SdmManagementEndpoint  # noqa: E402
from sdm_connector.registry import ConnectorRegistry  # noqa: E402

ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz"
QUALIFIED_ARN = ARN + ":prod"
FOREIGN_ARN = "arn:aws:lambda:us-east-1:000000000000:function:other-connector"
NS_A = "11111111-1111-4111-8111-111111111111"
NS_B = "22222222-2222-4222-8222-222222222222"
NS_OTHER = "99999999-9999-4999-8999-999999999999"
DATABASE = "sdm_gz"
SOURCE_ID = "12345678-1234-4123-8123-123456789abc"
OTHER_SOURCE_ID = "87654321-4321-4321-8321-cba987654321"

TAG_KEY = namespace_tag_key()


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
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return ConnectorRegistry.from_path(path)


class FakeStore:
    """In-memory CatalogStore double with the same conditional-put semantics."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._items.get(name)
            return dict(item) if item else None

    def put(self, name: str, item: dict[str, Any]) -> bool:
        with self._lock:
            if name in self._items:
                return False
            self._items[name] = {"catalogName": name, **item}
            return True

    def delete(self, name: str) -> None:
        with self._lock:
            self._items.pop(name, None)


class FakeIndex:
    """In-memory SourceOwnershipIndex double: derived catalog name → source row."""

    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows = rows

    def row_for_catalog(self, name: str) -> dict[str, Any] | None:
        return self.rows.get(name)


def _source_row(source_id: str, *, arn: str = ARN, namespace_id: str = NS_A) -> dict[str, Any]:
    return {
        "PK": f"NS#{namespace_id}",
        "SK": f"SRC#{source_id}",
        "sourceId": source_id,
        "namespaceId": namespace_id,
        "configuration": json.dumps({"connectorFunctionArn": arn}),
    }


@pytest.fixture()
def endpoint(tmp_path: Path) -> Any:
    registry = _registry(tmp_path)
    ep = SdmManagementEndpoint(
        registry,
        sources_table="sources",
        catalogs_table="catalogs",
        resource_prefix="coa-local",
        host="127.0.0.1",
        port=0,
        store=FakeStore(),  # type: ignore[arg-type]
        index=FakeIndex({}),  # type: ignore[arg-type]
    )
    ep.start()
    yield ep
    ep.httpd.shutdown()
    ep.httpd.server_close()


@pytest.fixture()
def native_athena(monkeypatch: pytest.MonkeyPatch, endpoint: Any) -> None:
    """Point the native athena client at the endpoint via the env override."""
    monkeypatch.setenv("AWS_ENDPOINT_URL_ATHENA", endpoint.endpoint)
    monkeypatch.setattr(athena_catalog, "_athena_client", None)


# -- Lambda ListTags: the connector namespace binding -----------------------


def test_native_binding_check_reads_registry_tag(monkeypatch: pytest.MonkeyPatch, endpoint: Any) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", endpoint.endpoint)
    for arn in (ARN, QUALIFIED_ARN):
        verdict = check_connector_namespace_binding(arn, NS_A)
        assert verdict.ok and verdict.reason == "bound", verdict.message
    assert check_connector_namespace_binding(ARN, NS_B).ok
    other = check_connector_namespace_binding(ARN, NS_OTHER)
    assert not other.ok
    assert other.reason == "not-listed"


def test_unknown_connector_fails_closed(monkeypatch: pytest.MonkeyPatch, endpoint: Any) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", endpoint.endpoint)
    verdict = check_connector_namespace_binding(FOREIGN_ARN, NS_A)
    assert not verdict.ok
    assert verdict.reason == "unreadable"


def test_tags_wire_serves_space_joined_namespaces(endpoint: Any) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", endpoint.httpd.server_address[1])
    conn.request("GET", f"/2017-03-31/tags/{ARN}")
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 200
    assert body == {"Tags": {TAG_KEY: f"{NS_A} {NS_B}"}}


# -- Athena GetDataCatalog / CreateDataCatalog -------------------------------


def test_get_data_catalog_unknown_is_invalid_request(native_athena: None) -> None:
    client = boto3.client("athena", region_name="us-east-1")
    with pytest.raises(ClientError) as excinfo:
        client.get_data_catalog(Name="never-registered")
    error = excinfo.value.response["Error"]
    assert error["Code"] == "InvalidRequestException"
    assert "was not found" in str(error.get("Message", ""))
    # The native reader's absence check, against the real endpoint.
    assert athena_catalog._describe_catalog(client, "never-registered") is None


def test_native_register_creates_and_replays(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    assert register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN) is True
    item = endpoint.store.get(catalog_name)
    assert item is not None
    assert item["sourceId"] == SOURCE_ID
    assert item["namespaceId"] == NS_A
    assert item["connectorArn"] == ARN
    # A retried create finds an equivalent registration and does not re-create.
    assert register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN) is False
    assert len(endpoint.store._items) == 1


def test_read_back_parameters_rewrite_composite_function(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN)
    client = boto3.client("athena", region_name="us-east-1")
    data_catalog = client.get_data_catalog(Name=catalog_name)["DataCatalog"]
    assert data_catalog["Type"] == "LAMBDA"
    # The stored item keeps the composite spelling Athena receives...
    assert json.loads(endpoint.store.get(catalog_name)["parameters"]) == {"function": ARN}
    # ...while reads report the rewritten map, which is what the native
    # idempotency check compares against.
    assert data_catalog["Parameters"] == {
        "catalog": catalog_name,
        "metadata-function": ARN,
        "record-function": ARN,
    }


def test_conflicting_arn_registration_raises_and_keeps_catalog(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN)
    with pytest.raises(AthenaCatalogConflictError):
        register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=FOREIGN_ARN)
    client = boto3.client("athena", region_name="us-east-1")
    parameters = client.get_data_catalog(Name=catalog_name)["DataCatalog"]["Parameters"]
    assert parameters["metadata-function"] == ARN  # untouched — never delete a foreign catalog


def test_create_without_source_row_refused(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)  # no row behind this name
    with pytest.raises(AthenaCatalogError):
        register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN)
    assert endpoint.store.get(catalog_name) is None


def test_create_with_untrusted_arn_refused(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    # The row itself carries a connector the deployer never registered: the
    # ownership comparison passes, the registry check must still refuse.
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID, arn=FOREIGN_ARN)}
    with pytest.raises(AthenaCatalogError):
        register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=FOREIGN_ARN)
    assert endpoint.store.get(catalog_name) is None


def test_create_race_admits_one_winner(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    client = boto3.client("athena", region_name="us-east-1")
    barrier = threading.Barrier(2)

    def create(_: int) -> str:
        barrier.wait()
        try:
            client.create_data_catalog(Name=catalog_name, Type="LAMBDA", Parameters={"function": ARN})
            return "ok"
        except ClientError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(create, range(2)))
    assert sorted(outcomes) == ["conflict", "ok"]
    assert endpoint.store.get(catalog_name) is not None


def test_cross_source_ownership_stays_isolated(native_athena: None, endpoint: Any) -> None:
    first = derive_catalog_name(SOURCE_ID)
    second = derive_catalog_name(OTHER_SOURCE_ID)
    endpoint.index.rows = {first: _source_row(SOURCE_ID), second: _source_row(OTHER_SOURCE_ID, namespace_id=NS_B)}
    register_lambda_catalog(catalog_name=first, connector_function_arn=ARN)
    register_lambda_catalog(catalog_name=second, connector_function_arn=ARN)
    assert endpoint.store.get(first)["sourceId"] == SOURCE_ID
    assert endpoint.store.get(second)["sourceId"] == OTHER_SOURCE_ID
    assert endpoint.store.get(second)["namespaceId"] == NS_B


# -- Athena DeleteDataCatalog -------------------------------------------------


def test_delete_then_duplicate_delete_converges(native_athena: None, endpoint: Any) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN)
    delete_lambda_catalog(catalog_name=catalog_name)
    assert endpoint.store.get(catalog_name) is None
    # A retried delete finds absence and succeeds instead of stalling.
    delete_lambda_catalog(catalog_name=catalog_name)


def test_delete_never_consults_the_registry(
    monkeypatch: pytest.MonkeyPatch, native_athena: None, endpoint: Any
) -> None:
    catalog_name = derive_catalog_name(SOURCE_ID)
    endpoint.index.rows = {catalog_name: _source_row(SOURCE_ID)}
    register_lambda_catalog(catalog_name=catalog_name, connector_function_arn=ARN)

    def _forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("delete must not consult the trusted registry")

    monkeypatch.setattr(endpoint.registry, "binding_for", _forbidden)
    delete_lambda_catalog(catalog_name=catalog_name)  # revoked bindings keep cleanup working


# -- protocol edges -----------------------------------------------------------


def test_unknown_athena_target_is_refused(endpoint: Any) -> None:
    port = endpoint.httpd.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port)
    conn.request(
        "POST",
        "/",
        body=json.dumps({"Name": "x"}),
        headers={"X-Amz-Target": "AmazonAthena.ListDataCatalogs", "Content-Type": "application/x-amz-json-1.1"},
    )
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 400
    assert body["__type"] == "UnknownOperationException"


def test_unrouted_get_is_refused(endpoint: Any) -> None:
    port = endpoint.httpd.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port)
    conn.request("GET", "/not-a-route")
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 404
    assert body["__type"] == "UnknownOperationException"
