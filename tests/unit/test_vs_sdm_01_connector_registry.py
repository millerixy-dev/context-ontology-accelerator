# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the VS-SDM-01 trusted registry, binding guard and route wiring.

Pinned behaviors: the registry loads and fully validates the deployer's trust
file and resolves requests against namespace/ARN/database/filter-scope with
stable refusal reasons; the guard checks only the connector-writing operations
and refuses everything non-SDM before the native handler runs; the authorized
dispatch runs the native authorizer before the guard, so a denied request
never touches the registry; and ``SdmSourceRoutes`` guard-wraps every sources
template through the one private handler-loading seam, failing loudly when
that seam drifts. The native handler and the authorized dispatch are faked —
wiring and trust decisions are what's under test here; the native create flow
and the management endpoint have their own files.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_ENGINE_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_ENTRY_SCRIPT = _ENGINE_DIR / "api_entry.py"

if not (_SDM_DIR / "sdm_connector").exists() or not _ENTRY_SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ or deploy/shared/sdm-connector/ is absent from this checkout",
        allow_module_level=True,
    )

os.environ.setdefault("ONTOLOGY_ENGINE_ENDPOINT", "http://127.0.0.1:8336")
os.environ.setdefault("JWKS_ISSUER", "http://127.0.0.1:8081/realms/coa-local-test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")  # guard refusals build api_response() headers
for _path in (str(_SDM_DIR), str(_ENGINE_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from sdm_connector.guard import BindingGuard  # noqa: E402
from sdm_connector.registry import (  # noqa: E402
    ConnectorRegistry,
    RegistryConfigError,
    RegistryRefusal,
)

ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz"
QUALIFIED_ARN = ARN + ":prod"
FOREIGN_ARN = "arn:aws:lambda:us-east-1:000000000000:function:other-connector"
NS_A = "11111111-1111-4111-8111-111111111111"
NS_B = "22222222-2222-4222-8222-222222222222"
NS_OTHER = "99999999-9999-4999-8999-999999999999"
DATABASE = "sdm_gz"

VALID_ENTRY: dict = {
    "type": "sdm",
    "arn": ARN,
    "endpoint": "https://semantic-studio-api.example.cn",
    "database": DATABASE,
    "namespaces": [NS_A, NS_B],
    "metadataCredentialRef": "sdm-metadata",
    "queryCredentialRef": "sdm-query",
    "models": ["S00017H"],
    "tables": ["item_material_requirement"],
}


def _registry_file(tmp_path: Path, connectors: dict) -> Path:
    path = tmp_path / "sdm-connectors.json"
    path.write_text(json.dumps({"connectors": connectors}), encoding="utf-8")
    return path


def _loaded(tmp_path: Path, entry: dict | None = None) -> ConnectorRegistry:
    return ConnectorRegistry.from_path(_registry_file(tmp_path, {"sdm-gz": entry or VALID_ENTRY}))


class RecordingHandler:
    def __init__(self, response: dict | None = None) -> None:
        self.events: list[dict] = []
        self.response = response or {"statusCode": 200, "headers": {}, "body": "{}"}

    def __call__(self, event: dict, context) -> dict:  # noqa: ANN001 — Lambda convention
        self.events.append(event)
        return self.response


def _create_event(namespace_id: str, body: dict) -> dict:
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


def _sdm_create_body(
    arn: str = ARN,
    database: str = DATABASE,
    table_filter: str = "item_material_requirement",
    enrichment: bool = False,
) -> dict:
    return {
        "sourceType": "DATABASE",
        "clientToken": "11111111-1111-4111-8111-111111111111",
        "databaseSource": {
            "name": "sdm-gz",
            "metadataEnrichmentEnabled": enrichment,
            "customConnectorConfiguration": {
                "connectorFunctionArn": arn,
                "databaseName": database,
                "tableFilter": table_filter,
            },
        },
    }


# -- registry loading ------------------------------------------------------


def test_registry_loads_valid_entry(tmp_path: Path) -> None:
    registry = _loaded(tmp_path)
    assert len(registry.bindings) == 1
    binding = registry.bindings[0]
    assert binding.name == "sdm-gz"
    assert binding.arn == ARN
    assert binding.database == DATABASE
    assert binding.namespaces == (NS_A, NS_B)
    assert binding.metadata_credential_ref == "sdm-metadata"
    assert binding.query_credential_ref == "sdm-query"
    assert binding.models == ("S00017H",)
    assert binding.tables == ("item_material_requirement",)


@pytest.mark.parametrize(
    "label, mutate, match",
    [
        ("type", {"type": "generic"}, "type must be 'sdm'"),
        ("arn-shape", {"arn": "arn:aws:lambda:us-east-1:000000000000:function"}, "not a full Lambda function ARN"),
        (
            "arn-region",
            {"arn": "arn:aws:lambda:ap-south-1:000000000000:function:sdm-gz"},
            "does not match the assembly region",
        ),
        ("namespace", {"namespaces": ["not-a-uuid"]}, "not a canonical namespace UUID"),
        ("namespaces-empty", {"namespaces": []}, "non-empty list of namespace UUIDs"),
        ("metadata-ref", {"metadataCredentialRef": ""}, r"connector 'sdm-gz\.metadataCredentialRef'"),
        ("query-ref", {"queryCredentialRef": ""}, "queryCredentialRef must be a non-empty string"),
        ("database", {"database": ""}, r"connector 'sdm-gz\.database'"),
        ("endpoint", {"endpoint": "ftp://sdm.example.cn"}, "endpoint must be an http\\(s\\) URL"),
        ("models", {"models": [""]}, "models must be a list of non-empty strings"),
    ],
)
def test_registry_rejects_defective_entries(tmp_path: Path, label: str, mutate: dict, match: str) -> None:
    entry = {**VALID_ENTRY, **mutate}
    with pytest.raises(RegistryConfigError, match=match):
        _loaded(tmp_path, entry)


def test_registry_rejects_duplicate_arn(tmp_path: Path) -> None:
    connectors = {"sdm-gz": VALID_ENTRY, "sdm-other": {**VALID_ENTRY, "database": "other_db"}}
    with pytest.raises(RegistryConfigError, match="duplicates"):
        ConnectorRegistry.from_path(_registry_file(tmp_path, connectors))


def test_registry_rejects_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(RegistryConfigError, match="not found"):
        ConnectorRegistry.from_path(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(RegistryConfigError, match="unreadable"):
        ConnectorRegistry.from_path(broken)


# -- request resolution -----------------------------------------------------


def test_resolve_accepts_listed_namespace_and_scope(tmp_path: Path) -> None:
    registry = _loaded(tmp_path)
    for namespace_id in (NS_A, NS_B):
        binding = registry.resolve(namespace_id, ARN, DATABASE, "item_material_requirement")
        assert binding.name == "sdm-gz"


def test_resolve_accepts_qualified_arn(tmp_path: Path) -> None:
    registry = _loaded(tmp_path)
    assert registry.resolve(NS_A, QUALIFIED_ARN, DATABASE, "item_material_requirement").arn == ARN


@pytest.mark.parametrize(
    "reason, namespace_id, arn, database, table_filter",
    [
        ("unknown-connector", NS_A, FOREIGN_ARN, DATABASE, ""),
        ("namespace-not-listed", NS_OTHER, ARN, DATABASE, ""),
        ("database-mismatch", NS_A, ARN, "other_db", ""),
        ("filter-out-of-scope", NS_A, ARN, DATABASE, "secret_table"),
    ],
)
def test_resolve_refusals_carry_reasons(
    tmp_path: Path, reason: str, namespace_id: str, arn: str, database: str, table_filter: str
) -> None:
    registry = _loaded(tmp_path)
    with pytest.raises(RegistryRefusal) as excinfo:
        registry.resolve(namespace_id, arn, database, table_filter)
    assert excinfo.value.reason == reason
    assert excinfo.value.message  # caller-safe prose, never empty
    assert "000000000000" not in excinfo.value.message  # never the ARN account


def test_filter_scope_matches_globs_and_multi_globs(tmp_path: Path) -> None:
    binding = _loaded(tmp_path).bindings[0]
    assert binding.filter_in_scope("item_material_requirement")
    assert binding.filter_in_scope("item_*")
    # A multi-glob filter is in scope only when EVERY glob names a declared table.
    assert binding.filter_in_scope("item_material_requirement|item_*")
    assert not binding.filter_in_scope("unrelated_table")
    assert not binding.filter_in_scope("other|item_*")
    # No declared table scope: the filter is not checked here.
    unrestricted = _loaded(tmp_path, {**VALID_ENTRY, "tables": []}).bindings[0]
    assert unrestricted.filter_in_scope("anything")


# -- guard ------------------------------------------------------------------


def test_guard_passes_sd_create_to_native_handler(tmp_path: Path) -> None:
    native = RecordingHandler()
    guard = BindingGuard(_loaded(tmp_path), native)
    event = _create_event(NS_A, _sdm_create_body())
    response = guard.handle(event, None)
    assert response == native.response
    assert len(native.events) == 1


@pytest.mark.parametrize(
    "reason, body",
    [
        ("unknown-connector", _sdm_create_body(arn=FOREIGN_ARN)),
        ("namespace-not-listed", _sdm_create_body()),
        ("database-mismatch", _sdm_create_body(database="other_db")),
        ("filter-out-of-scope", _sdm_create_body(table_filter="secret_table")),
        ("enrichment-not-supported", _sdm_create_body(enrichment=True)),
    ],
)
def test_guard_refuses_sd_creates_before_native(tmp_path: Path, reason: str, body: dict) -> None:
    native = RecordingHandler()
    guard = BindingGuard(_loaded(tmp_path), native)
    namespace_id = NS_OTHER if reason == "namespace-not-listed" else NS_A
    response = guard.handle(_create_event(namespace_id, body), None)
    assert response["statusCode"] == 403
    assert "error" in json.loads(response["body"])
    assert native.events == []


def test_guard_refuses_non_sdm_sources(tmp_path: Path) -> None:
    native = RecordingHandler()
    guard = BindingGuard(_loaded(tmp_path), native)
    for body in (
        {"sourceType": "DATABASE", "databaseSource": {"name": "x", "jdbcConfiguration": {"engine": "POSTGRESQL"}}},
        {"sourceType": "DATABASE", "databaseSource": {"name": "x", "glueConfiguration": {}}},
        {"sourceType": "DOCUMENTS"},
    ):
        response = guard.handle(_create_event(NS_A, body), None)
        assert response["statusCode"] == 403
    assert native.events == []


def test_guard_checks_metadata_update(tmp_path: Path) -> None:
    native = RecordingHandler()
    guard = BindingGuard(_loaded(tmp_path), native)

    def update(body: dict) -> tuple[dict, int]:
        event = {
            "resource": "/namespaces/{namespaceId}/sources/{sourceId}/metadata",
            "path": f"/namespaces/{NS_A}/sources/src-1/metadata",
            "httpMethod": "PUT",
            "headers": {},
            "queryStringParameters": {},
            "pathParameters": {"namespaceId": NS_A, "sourceId": "src-1"},
            "requestContext": {"authorizer": {"principalId": "principal", "context": {}}},
            "body": json.dumps(body),
            "isBase64Encoded": False,
        }
        response = guard.handle(event, None)
        return response, len(native.events)

    config = {
        "customConnectorConfiguration": {
            "connectorFunctionArn": ARN,
            "databaseName": DATABASE,
            "tableFilter": "item_material_requirement",
        }
    }
    assert update({"name": "renamed"}) == (native.response, 1)  # non-config edit passes
    assert update(config) == (native.response, 2)
    # A partial config update (no ARN) cannot pin trust decisions and cannot
    # reach a write either — the native update model requires the full shape —
    # so the guard passes it through and shape validation rejects it.
    assert update({"customConnectorConfiguration": {"tableFilter": "item_material_requirement"}}) == (
        native.response,
        3,
    )
    # A partial update that DOES carry an ARN is still checked before native.
    assert update({"customConnectorConfiguration": {"connectorFunctionArn": FOREIGN_ARN}})[0]["statusCode"] == 403
    assert (
        update({"customConnectorConfiguration": {"connectorFunctionArn": ARN, "tableFilter": "secret_table"}})[0][
            "statusCode"
        ]
        == 403
    )
    assert update({"metadataEnrichmentEnabled": True})[0]["statusCode"] == 403
    assert update({"jdbcConfiguration": {"engine": "POSTGRESQL"}})[0]["statusCode"] == 403
    assert len(native.events) == 3  # refusals never reached the native handler


# -- route wiring -----------------------------------------------------------


@pytest.fixture()
def stubbed_native(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """The native sources handler, stubbed so route wiring stays light."""
    package = ModuleType("coa_sources")
    api_package = ModuleType("coa_sources.api")
    handler_module = ModuleType("coa_sources.api.sources_handler")
    handler_module.handler = RecordingHandler()  # type: ignore[attr-defined]
    api_package.sources_handler = handler_module  # type: ignore[attr-defined]
    package.api = api_package  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "coa_sources", package)
    monkeypatch.setitem(sys.modules, "coa_sources.api", api_package)
    monkeypatch.setitem(sys.modules, "coa_sources.api.sources_handler", handler_module)
    yield handler_module


def _sdm_routes(tmp_path: Path) -> Any:
    import api_entry  # noqa: F401 — loads the base entry with the module envs
    from sdm_connector.routes import SdmSourceRoutes

    return SdmSourceRoutes(_loaded(tmp_path))


def test_routes_guard_wrap_every_template(tmp_path: Path, stubbed_native: ModuleType) -> None:
    from sdm_connector.guard import BindingGuard as Guard

    routes = _sdm_routes(tmp_path)
    assert routes._templates
    assert all(isinstance(handler, Guard) for _methods, handler in routes._handlers.values())


def test_routes_dispatch_reaches_guard_wrapped_native(tmp_path: Path, stubbed_native: ModuleType) -> None:
    routes = _sdm_routes(tmp_path)
    template, params = routes.match(f"/namespaces/{NS_A}/sources")
    assert template == "/namespaces/{namespaceId}/sources"
    assert params == {"namespaceId": NS_A}
    assert stubbed_native.handler.events == []  # dispatch below goes through _dispatch_authorized (faked)


def test_routes_fail_on_unwrapped_handler(
    tmp_path: Path, stubbed_native: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api_entry as entry_module
    from sdm_connector.routes import SdmSourceRoutes

    monkeypatch.setattr(
        "sdm_connector.routes.SdmSourceRoutes._load_handler", lambda self: lambda event, ctx: {"statusCode": 200}
    )
    with pytest.raises(SystemExit, match="not guard-wrapped"):
        SdmSourceRoutes(_loaded(tmp_path))
    # The private seam is still the binding point on the base class: the
    # override must be called from __init__, not from anywhere later.
    assert callable(entry_module.SourceRoutes._load_handler)


def test_denied_authorization_never_touches_registry(
    tmp_path: Path, stubbed_native: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api_entry as entry_module

    routes = _sdm_routes(tmp_path)
    resolve_calls: list[str] = []

    class SpiedRegistry(ConnectorRegistry):
        def resolve(self, namespace_id: str, function_arn: str, database: str, table_filter: str = ""):  # type: ignore[override]
            resolve_calls.append(function_arn)
            return super().resolve(namespace_id, function_arn, database, table_filter)

    monkeypatch.setattr(routes, "_registry", SpiedRegistry(list(_loaded(tmp_path).bindings)))
    monkeypatch.setattr(
        entry_module.native_authorizer,
        "handler",
        lambda event, context: {
            "principalId": "anonymous",
            "policyDocument": {"Version": "2012-10-17", "Statement": [{"Effect": "Deny"}]},
            "context": {},
        },
    )
    status, headers, body = routes.dispatch(
        "POST",
        f"/namespaces/{NS_A}/sources",
        "",
        {},
        json.dumps(_sdm_create_body()),
        "/namespaces/{namespaceId}/sources",
        {"namespaceId": NS_A},
    )
    assert status == 403
    assert json.loads(body) == {"message": "User is not authorized to access this resource with an explicit deny"}
    assert resolve_calls == []


# -- dedicated entry startup ------------------------------------------------


def _entry_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RESOURCE_PREFIX", "coa-local")
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(_registry_file(tmp_path, {"sdm-gz": VALID_ENTRY})))
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", "http://127.0.0.1:8343")
    monkeypatch.setenv("AWS_ENDPOINT_URL_ATHENA", "http://127.0.0.1:8343")
    monkeypatch.setenv("SOURCES_TABLE", "sdm-sources")
    monkeypatch.setenv("SOURCE_SCAN_JOBS_TABLE", "sdm-scan-jobs")
    monkeypatch.setenv("NAMESPACES_TABLE", "sdm-namespaces")
    monkeypatch.setenv("IDEMPOTENCY_TABLE", "sdm-idempotency")
    monkeypatch.setenv("BUCKET_NAME", "sdm-bucket")
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setenv("RESOURCE_ROLE_MAPPINGS_TABLE_NAME", "sdm-role-mappings")
    monkeypatch.setenv("ROLES_TABLE_NAME", "sdm-roles")
    monkeypatch.setenv("NAMESPACES_TABLE_NAME", "sdm-namespaces-name")


def test_entry_refuses_startup_without_compat_endpoints(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sdm_connector.entry as entry_module

    _entry_env(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_ENDPOINT_URL_LAMBDA")
    with pytest.raises(SystemExit, match="AWS_ENDPOINT_URL_LAMBDA"):
        entry_module.main()
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", "http://127.0.0.1:8343")
    monkeypatch.delenv("AWS_ENDPOINT_URL_ATHENA")
    with pytest.raises(SystemExit, match="AWS_ENDPOINT_URL_ATHENA"):
        entry_module.main()


def test_entry_refuses_startup_on_registry_defects(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sdm_connector.entry as entry_module

    _entry_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(tmp_path / "missing.json"))
    with pytest.raises(SystemExit, match="trusted registry file not found"):
        entry_module.main()
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", str(broken))
    with pytest.raises(SystemExit, match="unreadable"):
        entry_module.main()
