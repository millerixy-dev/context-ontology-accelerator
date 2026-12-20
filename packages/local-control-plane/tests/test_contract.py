# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract tests: route table validation against the real generated OpenAPI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from coa_local_control_plane.contract import (
    ContractError,
    build_route_table,
    extract_path_params,
    normalize_path,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENAPI_DIR = REPO_ROOT / "smithy-generated" / "openapi" / "openapi"


def test_route_table_binds_exactly_four_operations():
    table = build_route_table(OPENAPI_DIR)
    assert set(table.keys()) == {
        "GET /principals/{}/grants",
        "GET /roles",
        "GET /namespaces",
        "GET /namespaces/{}/roles/{}",
    }
    by_id = {binding.operation_id: binding for binding in table.values()}
    assert set(by_id) == {"ListPrincipalGrants", "ListPlatformRoles", "ListNamespaces", "GetNamespaceRole"}
    assert all(binding.method == "GET" for binding in table.values())
    # The three listings share the platform list action; the detail uses viewNamespace.
    assert by_id["GetNamespaceRole"].action == "viewNamespace"
    assert by_id["ListNamespaces"].action == "list"
    assert by_id["GetNamespaceRole"].required_params == ("namespaceId", "roleId")


def test_missing_openapi_file_refuses_startup(tmp_path: Path):
    (tmp_path / "ControlPlaneService.openapi.json").write_text(json.dumps({"paths": {}}), encoding="utf-8")
    with pytest.raises(ContractError, match="missing openapi file"):
        build_route_table(tmp_path)


def test_missing_operation_refuses_startup(tmp_path: Path):
    document = {"paths": {"/roles": {"get": {"operationId": "SomeOtherOp"}}}}
    for name in ("ControlPlaneService.openapi.json", "DataLayerService.openapi.json"):
        (tmp_path / name).write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ContractError, match="missing operation"):
        build_route_table(tmp_path)


_FOUR_OP_PATHS = {
    "/principals/{principalId}/grants": ("ListPrincipalGrants", ("principalId",)),
    "/roles": ("ListPlatformRoles", ()),
    "/namespaces": ("ListNamespaces", ()),
    "/namespaces/{namespaceId}/roles/{roleId}": ("GetNamespaceRole", ("namespaceId", "roleId")),
}


def _full_document(shadow: bool = False, management: bool = False) -> dict:
    """A synthetic contract with the four read operations and optional extras."""
    paths: dict = {}
    for path, (operation_id, param_names) in _FOUR_OP_PATHS.items():
        parameters = [
            {"name": name, "in": "path", "required": True, "schema": {"type": "string"}} for name in param_names
        ]
        paths[path] = {"get": {"operationId": operation_id, "parameters": parameters}}
    if shadow:
        paths["/principals/{who}/grants"] = {
            "get": {
                "operationId": "ListPrincipalGrantsShadow",
                "parameters": [{"name": "who", "in": "path", "required": True, "schema": {"type": "string"}}],
            }
        }
    if management:
        paths["/namespaces"]["post"] = {
            "operationId": "CreateNamespace",
            "requestBody": {
                "content": {"application/json": {"schema": {"type": "object"}}},
                "required": True,
            },
        }
        paths["/namespaces/{namespaceId}"] = {
            "get": {
                "operationId": "GetNamespace",
                "parameters": [{"name": "namespaceId", "in": "path", "required": True, "schema": {"type": "string"}}],
            }
        }
    return {"paths": paths}


def _write_synthetic(tmp_path: Path, document: dict) -> None:
    for name in ("ControlPlaneService.openapi.json", "DataLayerService.openapi.json"):
        (tmp_path / name).write_text(json.dumps(document), encoding="utf-8")


def test_conflicting_equivalent_templates_refuse_startup(tmp_path: Path):
    """Two templates differing only in parameter names count as one path."""
    _write_synthetic(tmp_path, _full_document(shadow=True))
    with pytest.raises(ContractError, match="route conflict"):
        build_route_table(tmp_path)


def test_moved_path_refuses_startup(tmp_path: Path):
    document = _full_document()
    document["paths"]["/principal-ids/{principalId}/grants"] = document["paths"].pop("/principals/{principalId}/grants")
    _write_synthetic(tmp_path, document)
    with pytest.raises(ContractError, match="moved"):
        build_route_table(tmp_path)


def test_normalize_path_collapses_parameter_names():
    assert normalize_path("/principals/{principalId}/grants") == "/principals/{}/grants"
    assert normalize_path("/principals/{who}/grants") == normalize_path("/principals/{x}/grants")
    assert normalize_path("/roles") == "/roles"


# ---------------------------------------------------------------------------
# Management bindings


def test_route_table_management_adds_exactly_two_operations():
    table = build_route_table(OPENAPI_DIR, management=True)
    assert set(table.keys()) == {
        "GET /principals/{}/grants",
        "GET /roles",
        "GET /namespaces",
        "GET /namespaces/{}/roles/{}",
        "POST /namespaces",
        "GET /namespaces/{}",
    }
    create = table["POST /namespaces"]
    assert create.operation_id == "CreateNamespace"
    assert create.action == "manageNamespace"
    assert create.resource_type == "Namespace"
    detail = table["GET /namespaces/{}"]
    assert detail.operation_id == "GetNamespace"
    assert detail.action == "viewNamespace"
    assert detail.required_params == ("namespaceId",)


def test_route_table_profile_only_excludes_management():
    table = build_route_table(OPENAPI_DIR)
    assert "POST /namespaces" not in table
    assert "GET /namespaces/{}" not in table


def test_missing_management_operation_refuses_startup(tmp_path: Path):
    document = _full_document()  # four reads only, management requested
    _write_synthetic(tmp_path, document)
    with pytest.raises(ContractError, match="missing operation"):
        build_route_table(tmp_path, management=True)


def test_post_binding_without_request_body_refuses_startup(tmp_path: Path):
    document = _full_document(management=True)
    del document["paths"]["/namespaces"]["post"]["requestBody"]
    _write_synthetic(tmp_path, document)
    with pytest.raises(ContractError, match="request body"):
        build_route_table(tmp_path, management=True)


def test_management_bindings_pass_conflict_detection(tmp_path: Path):
    """GET and POST on /namespaces differ by method; the detail template differs by shape."""
    _write_synthetic(tmp_path, _full_document(management=True))
    table = build_route_table(tmp_path, management=True)
    assert set(table.keys()) == {
        "GET /principals/{}/grants",
        "GET /roles",
        "GET /namespaces",
        "GET /namespaces/{}/roles/{}",
        "POST /namespaces",
        "GET /namespaces/{}",
    }


def test_extract_path_params_matches_and_rejects():
    values = extract_path_params("/namespaces/{namespaceId}/roles/{roleId}", "/namespaces/abc-uuid/roles/data-analyst")
    assert values == {"namespaceId": "abc-uuid", "roleId": "data-analyst"}
    assert extract_path_params("/roles", "/roles") == {}
    assert extract_path_params("/roles", "/namespaces") is None
    assert extract_path_params("/namespaces/{namespaceId}", "/namespaces") is None
    assert extract_path_params("/namespaces/{namespaceId}", "/namespaces/a/b") is None
