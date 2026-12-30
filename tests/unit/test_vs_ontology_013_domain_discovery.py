# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Domain discovery mode tests (VS-ONTOLOGY-013 tasks 1.1–1.3).

What is pinned, layer by layer:

* the registry loads the explicit ``discoveryMode`` choice — ``domain`` entries
  carry no pre-registered database/models/tables/published mapping, and the
  request's databaseName is shape-checked as the documented business-domain id
  instead of being compared to a registered database;
* the binding guard validates the domain against the ordinary registry face
  under the metadata credential before a create or a domain-changing update
  reaches the native handler — not registered, unreachable, and unresolved
  credentials each refuse with a stable reason;
* the API client sends exactly the documented reads (``GET
  /v1/console/domains/meta/options``, ``GET /v1/console/views?domain_code=...``)
  and resolves the registered domain codes from the options items;
* ``discover_domain_models`` re-checks the domain, pages through the domain's
  published models with the documented envelope semantics (Spring
  ``total_pages``, echo checks, exact page sizes), refuses incomplete pages,
  foreign domains, unpublished rows and duplicate identities before any
  per-model read, applies the include/exclude filters to the enumerated
  logical table names BEFORE reads, and reuses the static per-model contract
  verification with the enumerated published code pinned;
* ``LocalCustomConnector`` dispatches a domain-mode source record to the
  dynamic enumeration over real HTTP.

Enumeration-level contract breaches are tested against a stubbed client (the
checks are pure); happy paths run over the loopback query-aware HTTP server so
paths, query strings, Authorization headers and statuses are real wire
behavior.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3"

if not (_SDM_DIR / "sdm_connector").exists() or not _FIXTURE_DIR.exists():
    pytest.skip("deploy/shared/sdm-connector/ is absent from this checkout", allow_module_level=True)

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")  # guard refusals build api_response() headers

# isort: off

from vs_sdm_02_harness import (  # noqa: E402
    ARN,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    SRC,
    FixtureHTTPServer,
    FixtureServer,
)

from sdm_connector.api_client import SdmApiClient, SdmApiError, SdmContractError, SdmDomainMissing  # noqa: E402
from sdm_connector.credentials import CredentialResolutionError  # noqa: E402
from sdm_connector.guard import BindingGuard  # noqa: E402
from sdm_connector.local_connector import LocalCustomConnector  # noqa: E402
from sdm_connector.metadata_connector import SdmMetadataConnector  # noqa: E402
from sdm_connector.registry import ConnectorRegistry, RegistryConfigError, RegistryRefusal  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402

# isort: on

DOMAIN = "item_domain"
OTHER_DOMAIN = "other_domain"

STATIC_ENTRY: dict[str, Any] = {
    "type": "sdm",
    "arn": ARN,
    "endpoint": "https://semantic-studio-api.example.cn",
    "database": "sdm_gz",
    "namespaces": [NS],
    "metadataCredentialRef": METADATA_REF,
    "models": ["S00017H"],
}

DOMAIN_ENTRY: dict[str, Any] = {
    "type": "sdm",
    "arn": ARN,
    "endpoint": "https://semantic-studio-api.example.cn",
    "namespaces": [NS],
    "metadataCredentialRef": METADATA_REF,
    "discoveryMode": "domain",
}


# -- loopback server with query-aware routing --------------------------------


class _QueryHandler(BaseHTTPRequestHandler):
    """Serve a route table whose entries may be callables receiving the query."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        server: FixtureHTTPServer = self.server  # type: ignore[assignment]
        path, _, query = self.path.partition("?")
        with server.lock:
            server.requests.append({"path": self.path, "authorization": self.headers.get("Authorization", "")})
            entry = server.routes.get(path)
        if entry is None:
            status, body = 404, {"message": "not found"}
        elif callable(entry):
            status, body = entry(query)
        else:
            status, body = entry
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class QueryServer(FixtureServer):
    """Loopback SDM metadata API whose routes see the query string."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, str]] = []
        self.routes: dict[str, Any] = {}
        self.httpd = FixtureHTTPServer(("127.0.0.1", 0), _QueryHandler)
        self.httpd.routes, self.httpd.requests, self.httpd.lock = self.routes, self.requests, self.lock
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()


@pytest.fixture()
def server() -> Iterator[QueryServer]:
    server = QueryServer()
    yield server
    server.close()


# -- fixture builders ---------------------------------------------------------


def _registry_file(tmp_path: Path, connectors: dict[str, Any]) -> Path:
    path = tmp_path / "sdm-connectors.json"
    path.write_text(json.dumps({"connectors": connectors}), encoding="utf-8")
    return path


def _views_item(view_id: str, code: str, *, domain: str = DOMAIN, lifecycle: str = "published") -> dict[str, Any]:
    """One documented ViewListItem summary row."""
    return {"id": view_id, "name": code, "code": code, "domain": domain, "lifecycle_status": lifecycle}


def _views_page(
    items: list[dict[str, Any]],
    total: int,
    *,
    page: int = 1,
    page_size: int = 100,
    total_pages: int | None = None,
) -> dict[str, Any]:
    """The documented ``{items, total, page, page_size, total_pages}`` envelope."""
    pages = (total + page_size - 1) // page_size if total else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": pages if total_pages is None else total_pages,
    }


def _serve_views(server: QueryServer, pages: list[dict[str, Any]]) -> None:
    def route(query: str) -> tuple[int, dict[str, Any]]:
        params = dict(part.split("=", 1) for part in query.split("&"))
        return 200, pages[int(params["page"]) - 1]

    server.routes["/v1/console/views"] = route


def _serve_options(server: QueryServer, *, status: int = 200, body: dict[str, Any] | None = None) -> None:
    server.routes["/v1/console/domains/meta/options"] = (
        status,
        body
        if body is not None
        else {"items": [{"domain_code": DOMAIN, "title": "事项域", "certification": "active"}], "total": 1},
    )


def _serve_model(server: QueryServer, view_id: str, code: str, *, logical_table: str | None = None) -> None:
    """Serve one model's five contract documents, re-identified for the model."""
    docs: dict[str, dict[str, Any]] = {
        stage: copy.deepcopy(FixtureServer.fixture(name))
        for stage, name in (
            ("api-protocol", "api_protocol"),
            ("detail", "detail"),
            ("outputs", "outputs"),
            ("inputs", "inputs"),
            ("relations", "relations"),
        )
    }
    for doc in docs.values():
        doc["viewId"] = view_id
        doc["code"] = code
    docs["detail"]["logicalTable"] = logical_table or code
    docs["detail"]["modelDescription"] = f"model {code}"
    for stage, doc in docs.items():
        server.serve(stage, doc, view_id=view_id)


def _domain_adapter(
    server: QueryServer, tmp_path: Path, *, database: str = DOMAIN, discover_metrics: bool = False
) -> SdmMetadataConnector:
    client = SdmApiClient(server.endpoint, bearer="Bearer test-only")
    return SdmMetadataConnector(
        client, VersionManifest(tmp_path / "manifest.json"), database=database, discover_metrics=discover_metrics
    )


def _offline_adapter(
    tmp_path: Path, pages: list[dict[str, Any]], *, discover_metrics: bool = False
) -> SdmMetadataConnector:
    """An adapter whose client serves the page list without any HTTP."""
    client = SdmApiClient("https://sdm.invalid", bearer="Bearer test-only")
    client.domain_codes = lambda: {DOMAIN}  # type: ignore[method-assign,assignment]
    client.published_views_page = lambda code, page, size: pages[page - 1]  # type: ignore[method-assign,assignment]
    return SdmMetadataConnector(
        client, VersionManifest(tmp_path / "manifest.json"), database=DOMAIN, discover_metrics=discover_metrics
    )


def _discover_domain(adapter: SdmMetadataConnector, *, table_filter: str = "", table_exclude_filter: str = "") -> Any:
    return adapter.discover_domain_models(
        domain_code=DOMAIN,
        namespace_id=NS,
        source_id=SRC,
        table_filter=table_filter,
        table_exclude_filter=table_exclude_filter,
    )


# -- registry: the explicit mode choice ---------------------------------------


def test_registry_loads_domain_entry(tmp_path: Path) -> None:
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": DOMAIN_ENTRY}))
    (binding,) = registry.bindings
    assert binding.discovery_mode == "domain"
    assert binding.database == ""
    assert binding.models == ()
    assert binding.tables == ()
    assert binding.published_model_codes == ()
    assert binding.metadata_credential_ref == METADATA_REF


def test_registry_static_mode_is_the_default(tmp_path: Path) -> None:
    entry = {"sdm-gz": STATIC_ENTRY}
    assert ConnectorRegistry.from_path(_registry_file(tmp_path, entry)).bindings[0].discovery_mode == "static"
    static = {**STATIC_ENTRY, "discoveryMode": "static"}
    explicit = {"sdm-gz": static}
    assert ConnectorRegistry.from_path(_registry_file(tmp_path, explicit)).bindings[0].discovery_mode == "static"


@pytest.mark.parametrize(
    "mutate",
    [
        {"database": "sdm_gz"},
        {"models": ["S00017H"]},
        {"tables": ["item_x"]},
        {"publishedModelCodes": {"S00017H": "item_x"}},
    ],
)
def test_registry_rejects_domain_entry_with_static_scope(tmp_path: Path, mutate: dict[str, Any]) -> None:
    with pytest.raises(RegistryConfigError, match="domain discovery mode"):
        ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": {**DOMAIN_ENTRY, **mutate}}))


def test_registry_rejects_unknown_discovery_mode(tmp_path: Path) -> None:
    with pytest.raises(RegistryConfigError, match="discoveryMode must be one of"):
        ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-gz": {**STATIC_ENTRY, "discoveryMode": "hybrid"}}))


def test_resolve_domain_mode_accepts_valid_domain_ids(tmp_path: Path) -> None:
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": DOMAIN_ENTRY}))
    for domain in (DOMAIN, "s00017h", "a1_b2"):
        assert registry.resolve(NS, ARN, domain).discovery_mode == "domain"


def test_resolve_domain_mode_refuses_invalid_domain_ids(tmp_path: Path) -> None:
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": DOMAIN_ENTRY}))
    for domain in ("a", "A_domain", "9domain", "dom-ain"):
        with pytest.raises(RegistryRefusal) as excinfo:
            registry.resolve(NS, ARN, domain)
        assert excinfo.value.reason == "invalid-domain-id"


def test_resolve_domain_mode_allows_empty_database_for_updates(tmp_path: Path) -> None:
    """A partial update may omit databaseName; the domain it keeps is re-checked at scan time."""
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": DOMAIN_ENTRY}))
    assert registry.resolve(NS, ARN, "").discovery_mode == "domain"


# -- guard: the create/update domain validation --------------------------------


class RecordingHandler:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.response = {"statusCode": 200, "headers": {}, "body": "{}"}

    def __call__(self, event: dict, context: Any) -> dict:  # noqa: ANN001 — Lambda convention
        self.events.append(event)
        return self.response


class RecordingValidator:
    """A stub domain validator that records calls or raises a canned error."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error = error

    def __call__(self, binding: Any, domain_code: str) -> None:
        self.calls.append((binding.name, domain_code))
        if self.error is not None:
            raise self.error


def _domain_guard(tmp_path: Path, validator: RecordingValidator) -> tuple[BindingGuard, RecordingHandler]:
    native = RecordingHandler()
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-domain": DOMAIN_ENTRY}))
    return BindingGuard(registry, native, domain_validator=validator), native


def _create_event(namespace_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "resource": "/namespaces/{namespaceId}/sources",
        "path": f"/namespaces/{namespace_id}/sources",
        "httpMethod": "POST",
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": {"namespaceId": namespace_id},
        "requestContext": {"authorizer": {"principalId": "principal", "context": {}}},
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _domain_create_body(database: str = DOMAIN, table_filter: str = "") -> dict[str, Any]:
    return {
        "sourceType": "DATABASE",
        "clientToken": "11111111-1111-4111-8111-111111111111",
        "databaseSource": {
            "name": "sdm-domain",
            "metadataEnrichmentEnabled": False,
            "customConnectorConfiguration": {
                "connectorFunctionArn": ARN,
                "databaseName": database,
                "tableFilter": table_filter,
            },
        },
    }


def _update_event(namespace_id: str, body: dict[str, Any]) -> dict[str, Any]:
    event = _create_event(namespace_id, body)
    event["resource"] = "/namespaces/{namespaceId}/sources/{sourceId}/metadata"
    event["path"] = f"/namespaces/{namespace_id}/sources/src-1/metadata"
    event["httpMethod"] = "PUT"
    event["pathParameters"] = {"namespaceId": namespace_id, "sourceId": "src-1"}
    return event


def _error_body(response: dict[str, Any]) -> str:
    return str(json.loads(response["body"])["error"])


def test_guard_create_validates_domain_before_delegating(tmp_path: Path) -> None:
    validator = RecordingValidator()
    guard, native = _domain_guard(tmp_path, validator)
    response = guard.handle(_create_event(NS, _domain_create_body()), None)
    assert response == native.response
    assert len(native.events) == 1
    assert validator.calls == [("sdm-domain", DOMAIN)]


def test_guard_create_requires_domain_id(tmp_path: Path) -> None:
    validator = RecordingValidator()
    guard, native = _domain_guard(tmp_path, validator)
    response = guard.handle(_create_event(NS, _domain_create_body(database="")), None)
    assert response["statusCode"] == 403
    assert "business-domain id" in _error_body(response)
    assert validator.calls == []
    assert native.events == []


def test_guard_create_refuses_unregistered_domain(tmp_path: Path) -> None:
    validator = RecordingValidator(
        SdmDomainMissing("domain-validate", "business domain 'dom_x' is not registered under the domain options face")
    )
    guard, native = _domain_guard(tmp_path, validator)
    response = guard.handle(_create_event(NS, _domain_create_body()), None)
    assert response["statusCode"] == 403
    assert "does not exist or is not registered" in _error_body(response)
    assert validator.calls == [("sdm-domain", DOMAIN)]
    assert native.events == []


@pytest.mark.parametrize(
    "error",
    [
        SdmApiError("domain-validate", 503, "SDM rejected the request"),
        SdmContractError("domain-validate", "domain response carries no item envelope"),
    ],
)
def test_guard_create_refuses_unreachable_domain(tmp_path: Path, error: Exception) -> None:
    validator = RecordingValidator(error)
    guard, native = _domain_guard(tmp_path, validator)
    response = guard.handle(_create_event(NS, _domain_create_body()), None)
    assert response["statusCode"] == 403
    assert "could not be validated" in _error_body(response)
    assert native.events == []


def test_guard_create_refuses_unresolved_credential(tmp_path: Path) -> None:
    validator = RecordingValidator(CredentialResolutionError("SDM_CREDENTIAL_SDM_METADATA is not set"))
    guard, native = _domain_guard(tmp_path, validator)
    response = guard.handle(_create_event(NS, _domain_create_body()), None)
    assert response["statusCode"] == 403
    assert native.events == []


def test_guard_update_validates_only_a_changed_domain(tmp_path: Path) -> None:
    validator = RecordingValidator()
    guard, native = _domain_guard(tmp_path, validator)
    config = {"customConnectorConfiguration": {"connectorFunctionArn": ARN, "databaseName": DOMAIN}}
    assert guard.handle(_update_event(NS, {"name": "renamed"}), None) == native.response  # no config: no validation
    assert validator.calls == []
    assert guard.handle(_update_event(NS, config), None) == native.response
    assert validator.calls == [("sdm-domain", DOMAIN)]
    assert len(native.events) == 2


def test_guard_update_refuses_failing_domain_validation(tmp_path: Path) -> None:
    validator = RecordingValidator(SdmDomainMissing("domain-validate", "business domain 'dom_x' is not registered"))
    guard, native = _domain_guard(tmp_path, validator)
    config = {"customConnectorConfiguration": {"connectorFunctionArn": ARN, "databaseName": DOMAIN}}
    assert guard.handle(_update_event(NS, config), None)["statusCode"] == 403
    assert native.events == []


def test_guard_update_refuses_invalid_domain_shape(tmp_path: Path) -> None:
    validator = RecordingValidator()
    guard, native = _domain_guard(tmp_path, validator)
    config = {"customConnectorConfiguration": {"connectorFunctionArn": ARN, "databaseName": "Bad Domain"}}
    response = guard.handle(_update_event(NS, config), None)
    assert response["statusCode"] == 403
    assert "valid SDM business-domain id" in _error_body(response)
    assert validator.calls == []  # resolve refused before the validator ran
    assert native.events == []


# -- api client: the documented domain reads -----------------------------------


def test_domain_codes_read_the_documented_registry_face(server: QueryServer) -> None:
    _serve_options(server)
    client = SdmApiClient(server.endpoint, bearer="Bearer meta-value")
    codes = client.domain_codes()
    assert codes == {DOMAIN}
    (request,) = server.served_paths()
    assert request["path"] == "/v1/console/domains/meta/options"
    assert request["authorization"] == "Bearer meta-value"


def test_domain_codes_skips_items_without_a_code(server: QueryServer) -> None:
    _serve_options(
        server,
        body={
            "items": [
                {"domain_code": DOMAIN, "title": "事项域"},
                {"domain_code": OTHER_DOMAIN, "title": "other"},
                {"title": "no code"},
                "not-an-object",
            ],
            "total": 4,
        },
    )
    client = SdmApiClient(server.endpoint, bearer="Bearer meta-value")
    assert client.domain_codes() == {DOMAIN, OTHER_DOMAIN}


def test_domain_codes_refuses_a_broken_envelope(server: QueryServer) -> None:
    _serve_options(server, body={"item": {}})
    client = SdmApiClient(server.endpoint, bearer="Bearer meta-value")
    with pytest.raises(SdmContractError, match="no items envelope"):
        client.domain_codes()


def test_domain_codes_refuses_http_failure(server: QueryServer) -> None:
    _serve_options(server, status=401, body={"message": "unauthenticated"})
    client = SdmApiClient(server.endpoint, bearer="Bearer meta-value")
    with pytest.raises(SdmApiError) as excinfo:
        client.domain_codes()
    assert excinfo.value.status == 401


def test_published_views_page_sends_the_documented_query(server: QueryServer) -> None:
    _serve_views(server, [_views_page([_views_item("vw-1", "item_impl_detail")], 1)])
    client = SdmApiClient(server.endpoint, bearer="Bearer meta-value")
    page = client.published_views_page(DOMAIN, 1, 100)
    assert page["total"] == 1
    (request,) = server.served_paths()
    assert request["path"] == (
        f"/v1/console/views?domain_code={DOMAIN}&lifecycle_status=published&page=1&page_size=100"
    )


# -- discover_domain_models: the dynamic enumeration ---------------------------


def test_domain_discovery_discovers_all_published_models(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(
        server,
        [_views_page([_views_item("vw-1", "item_impl_detail"), _views_item("vw-2", "item_material_requirement")], 2)],
    )
    _serve_model(server, "vw-1", "item_impl_detail")
    _serve_model(server, "vw-2", "item_material_requirement")
    metadata = _discover_domain(_domain_adapter(server, tmp_path))
    assert [t.name for t in metadata.tables] == ["item_impl_detail", "item_material_requirement"]
    assert all(t.database == DOMAIN for t in metadata.tables)
    assert all(t.data_source_id == f"DS#{SRC}" for t in metadata.tables)
    paths = server.served_paths()
    assert paths[0]["path"] == "/v1/console/domains/meta/options"  # domain recheck precedes enumeration
    assert all(t.name != OTHER_DOMAIN for t in metadata.tables)
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, "item_impl_detail")
    assert entry is not None
    assert entry["viewId"] == "vw-1"
    assert entry["table"] == "item_impl_detail"
    assert entry["code"] == "item_impl_detail"


def test_domain_discovery_applies_filters_before_model_reads(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(
        server,
        [
            _views_page(
                [
                    _views_item("vw-1", "item_impl_detail"),
                    _views_item("vw-2", "item_material_requirement"),
                    _views_item("vw-3", "secret_model"),
                ],
                3,
            )
        ],
    )
    for view_id, code in (("vw-1", "item_impl_detail"), ("vw-2", "item_material_requirement")):
        _serve_model(server, view_id, code)
    adapter = _domain_adapter(server, tmp_path)
    metadata = _discover_domain(adapter, table_filter="item_impl_detail|item_material_requirement")
    assert [t.name for t in metadata.tables] == ["item_impl_detail", "item_material_requirement"]
    requested = [r["path"] for r in server.served_paths()]
    assert not any("/v1/console/views/vw-3" in path for path in requested)  # filtered out before any read


def test_domain_discovery_zero_matches_is_a_legal_empty_result(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(server, [_views_page([_views_item("vw-1", "item_impl_detail")], 1)])
    metadata = _discover_domain(_domain_adapter(server, tmp_path), table_exclude_filter="item_impl_detail")
    assert metadata.tables == []


def test_domain_discovery_empty_domain_is_a_legal_empty_result(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(server, [_views_page([], 0)])
    metadata = _discover_domain(_domain_adapter(server, tmp_path))
    assert metadata.tables == []


def test_domain_discovery_refuses_domain_absent_from_registry_face(tmp_path: Path) -> None:
    """A domain that vanished from the options face fails the scan, never reads as empty."""
    adapter = _offline_adapter(tmp_path, [_views_page([], 0)])
    adapter._client.domain_codes = lambda: set()  # type: ignore[method-assign,assignment]
    with pytest.raises(SdmDomainMissing, match="no longer registered"):
        _discover_domain(adapter)


def test_domain_discovery_refuses_table_drift_after_enumeration(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(server, [_views_page([_views_item("vw-1", "item_impl_detail")], 1)])
    _serve_model(server, "vw-1", "item_impl_detail", logical_table="renamed_table")
    with pytest.raises(SdmContractError, match="does not match the published code"):
        _discover_domain(_domain_adapter(server, tmp_path))


def test_domain_discovery_refuses_drift_when_view_id_equals_code(server: QueryServer, tmp_path: Path) -> None:
    """The 012 identity gate cannot see this drift (published code == view id), the 013 pin can."""
    _serve_options(server)
    _serve_views(server, [_views_page([_views_item("vw-1", "vw-1")], 1)])
    _serve_model(server, "vw-1", "vw-1", logical_table="renamed_table")
    with pytest.raises(SdmContractError, match="does not match the enumerated model"):
        _discover_domain(_domain_adapter(server, tmp_path))


def test_domain_discovery_refuses_contract_code_drift(server: QueryServer, tmp_path: Path) -> None:
    _serve_options(server)
    _serve_views(server, [_views_page([_views_item("vw-1", "item_impl_detail")], 1)])
    _serve_model(server, "vw-1", "vw-1")  # contract answers a different published code than the enumeration
    with pytest.raises(SdmContractError, match="does not match the enumerated model"):
        _discover_domain(_domain_adapter(server, tmp_path))


def test_domain_discovery_requires_the_domain_code(tmp_path: Path) -> None:
    adapter = _offline_adapter(tmp_path, [])
    with pytest.raises(SdmContractError, match="no business-domain id"):
        adapter.discover_domain_models(
            domain_code="", namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
        )


# -- enumeration completeness and identity breaches (offline) -------------------


def _hundred_items() -> list[dict[str, Any]]:
    return [_views_item(f"vw-{i}", f"table_{i:03d}") for i in range(100)]


def test_domain_views_incomplete_page_refuses(tmp_path: Path) -> None:
    pages = [_views_page(_hundred_items(), 101), _views_page([], 101, page=2)]
    with pytest.raises(SdmContractError, match="incomplete view list page 2"):
        _discover_domain(_offline_adapter(tmp_path, pages))


def test_domain_views_total_moved_refuses(tmp_path: Path) -> None:
    pages = [_views_page(_hundred_items(), 101), _views_page([_views_item("vw-x", "table_100")], 102, page=2)]
    with pytest.raises(SdmContractError, match="total moved"):
        _discover_domain(_offline_adapter(tmp_path, pages))


def test_domain_views_page_echo_refuses(tmp_path: Path) -> None:
    with pytest.raises(SdmContractError, match="does not match the request"):
        _discover_domain(_offline_adapter(tmp_path, [_views_page([], 0, page=2)]))


def test_domain_views_wrong_total_pages_refuses(tmp_path: Path) -> None:
    pages = [_views_page([_views_item("vw-1", "item_impl_detail")], 1, total_pages=5)]
    with pytest.raises(SdmContractError, match="total_pages"):
        _discover_domain(_offline_adapter(tmp_path, pages))


@pytest.mark.parametrize(
    "label, item, match",
    [
        ("non-object", "not-an-object", "entry is not an object"),
        ("missing-id", {"code": "x", "domain": DOMAIN, "lifecycle_status": "published"}, "no view id"),
        (
            "foreign-domain",
            _views_item("vw-1", "item_impl_detail", domain=OTHER_DOMAIN),
            "foreign domain",
        ),
        (
            "unpublished",
            _views_item("vw-1", "item_impl_detail", lifecycle="draft"),
            "is not published",
        ),
        (
            "missing-code",
            {"id": "vw-1", "name": "", "domain": DOMAIN, "lifecycle_status": "published"},
            "no model code",
        ),
    ],
)
def test_domain_views_rejects_contract_breaches(tmp_path: Path, label: str, item: Any, match: str) -> None:
    with pytest.raises(SdmContractError, match=match):
        _discover_domain(_offline_adapter(tmp_path, [_views_page([item], 1)]))


def test_domain_views_rejects_duplicate_view_ids(tmp_path: Path) -> None:
    pages = [_views_page([_views_item("vw-1", "table_a"), _views_item("vw-1", "table_b")], 2)]
    with pytest.raises(SdmContractError, match="duplicate view id"):
        _discover_domain(_offline_adapter(tmp_path, pages))


def test_domain_views_rejects_duplicate_model_codes(tmp_path: Path) -> None:
    pages = [_views_page([_views_item("vw-1", "table_a"), _views_item("vw-2", "table_a")], 2)]
    with pytest.raises(SdmContractError, match="duplicate model code"):
        _discover_domain(_offline_adapter(tmp_path, pages))


def test_domain_views_survives_a_multi_page_enumeration(server: QueryServer, tmp_path: Path) -> None:
    """101 models over two full pages: every page is read and identity is checked on each."""
    _serve_options(server)
    _serve_views(
        server,
        [
            _views_page(_hundred_items(), 101),
            _views_page([_views_item("vw-100", "table_100")], 101, page=2),
        ],
    )
    _serve_model(server, "vw-100", "table_100")
    adapter = _domain_adapter(server, tmp_path, discover_metrics=True)
    metric_requests: list[list[str]] = []

    def metric_references(view_ids: list[str]) -> dict[str, list[dict[str, str]]]:
        metric_requests.append(view_ids)
        return {view: [{"code": f"m_{view}"}] for view in view_ids}

    adapter._client.metric_references = metric_references  # type: ignore[method-assign]
    metadata = adapter.discover_domain_models(
        domain_code=DOMAIN,
        namespace_id=NS,
        source_id=SRC,
        table_filter="table_100",
        table_exclude_filter="",
    )
    # The metric catalog is read once, for the SELECTED models only.
    assert metric_requests == [["vw-100"]]
    assert [t.name for t in metadata.tables] == ["table_100"]
    entry = VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, "table_100")
    assert entry is not None
    assert entry["metricRefs"] == [{"code": "m_vw-100"}]


# -- LocalCustomConnector: the dynamic dispatch ---------------------------------


@pytest.fixture()
def connector_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("RESOURCE_PREFIX", "vs")
    monkeypatch.setenv("SOURCES_TABLE", "test-sources")
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
    yield


@pytest.fixture()
def sources(connector_env: None) -> Iterator[Any]:
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName="test-sources",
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
        yield resource


def _put_domain_source(resource: Any) -> None:
    """One domain-mode CUSTOM_CONNECTOR source row."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    resource.Table("test-sources").put_item(
        Item={
            "PK": f"NS#{NS}",
            "SK": f"SRC#{SRC}",
            "sourceId": SRC,
            "namespaceId": NS,
            "sourceType": "DATABASE",
            "sourceSubType": "CUSTOM_CONNECTOR",
            "status": "SCANNING",
            "metadataEnrichmentEnabled": False,
            "athenaDataCatalogName": derive_catalog_name(SRC),
            "configuration": {"connectorFunctionArn": ARN, "databaseName": DOMAIN, "tableFilter": ""},
        }
    )


def _domain_config(catalog: str) -> dict[str, Any]:
    return {
        "database_name": DOMAIN,
        "athena_data_catalog_name": catalog,
        "namespace_id": NS,
        "data_source_id": f"DS#{SRC}",
        "source_sub_type": "CUSTOM_CONNECTOR",
    }


def _domain_local_connector(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str) -> LocalCustomConnector:
    entry = {**DOMAIN_ENTRY, "endpoint": endpoint}
    path = tmp_path / "sdm-registry.json"
    path.write_text(json.dumps({"connectors": {"sdm-domain": entry}}), encoding="utf-8")
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(path))
    monkeypatch.setenv("SDM_VERSION_MANIFEST", str(tmp_path / "manifest.json"))
    return LocalCustomConnector()


def test_local_connector_discovers_the_domain_over_http(
    server: QueryServer, sources: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    _put_domain_source(sources)
    _serve_options(server)
    _serve_views(server, [_views_page([_views_item("vw-1", "item_impl_detail")], 1)])
    _serve_model(server, "vw-1", "item_impl_detail")
    connector = _domain_local_connector(monkeypatch, tmp_path, server.endpoint)
    metadata = connector.discover_metadata(_domain_config(derive_catalog_name(SRC)))
    assert [t.name for t in metadata.tables] == ["item_impl_detail"]
    assert all(t.database == DOMAIN for t in metadata.tables)
    paths = server.served_paths()
    assert paths[0]["path"] == "/v1/console/domains/meta/options"


def test_local_connector_test_connection_reports_domain_mode(
    sources: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    _put_domain_source(sources)
    connector = _domain_local_connector(monkeypatch, tmp_path, "https://sdm.example.invalid")
    result = connector.test_connection(_domain_config(derive_catalog_name(SRC)))
    assert result.success is True
    assert "business-domain discovery mode" in result.message
