# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Native OpenAPI contract loading and explicit route binding.

The adapter reads the two Smithy-generated OpenAPI documents and binds exactly
the four read operations of the Profile, plus the two management operations
(``CreateNamespace`` and ``GetNamespace``) when the management extension is
explicitly enabled. Path templates are normalized so two templates that differ
only in parameter names count as the same path (a conflict), and every binding
records the operation's raw parameter names for request validation. Any missing
file, missing operation, authorization gap or conflicting template refuses
startup before the server binds a socket.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

CONTROL_PLANE_SPEC = "ControlPlaneService.openapi.json"
DATA_LAYER_SPEC = "DataLayerService.openapi.json"

# The only operations the local console may reach, with the Cedar action and
# resource type the native control-plane authorizer maps for their routes.
OPERATION_BINDINGS: tuple[dict[str, str], ...] = (
    {
        "operation_id": "ListPrincipalGrants",
        "method": "GET",
        "path": "/principals/{principalId}/grants",
        "action": "list",
        "resource_type": "Namespace",
    },
    {
        "operation_id": "ListPlatformRoles",
        "method": "GET",
        "path": "/roles",
        "action": "list",
        "resource_type": "Namespace",
    },
    {
        "operation_id": "ListNamespaces",
        "method": "GET",
        "path": "/namespaces",
        "action": "list",
        "resource_type": "Namespace",
    },
    {
        "operation_id": "GetNamespaceRole",
        "method": "GET",
        "path": "/namespaces/{namespaceId}/roles/{roleId}",
        "action": "viewNamespace",
        "resource_type": "Namespace",
    },
)

# The two management operations. They follow the same explicit-binding rules as
# the Profile reads: the generated contract must declare them with the exact
# method and path, and CreateNamespace must carry its required JSON request
# body. CreateNamespace is judged platform-wide against the Namespace wildcard
# (`manageNamespace`); GetNamespace is judged per target UUID (`viewNamespace`).
MANAGEMENT_OPERATION_BINDINGS: tuple[dict[str, str], ...] = (
    {
        "operation_id": "CreateNamespace",
        "method": "POST",
        "path": "/namespaces",
        "action": "manageNamespace",
        "resource_type": "Namespace",
    },
    {
        "operation_id": "GetNamespace",
        "method": "GET",
        "path": "/namespaces/{namespaceId}",
        "action": "viewNamespace",
        "resource_type": "Namespace",
    },
)

_TEMPLATE_PARAM = re.compile(r"\{[^}]+\}")


class ContractError(Exception):
    """The generated contract cannot serve the requested bindings; refuse startup."""


@dataclass(frozen=True)
class OperationBinding:
    """One explicitly registered route with its native contract metadata."""

    operation_id: str
    method: str
    raw_path: str
    normalized_path: str
    param_names: tuple[str, ...]
    required_params: tuple[str, ...]
    action: str
    resource_type: str


def normalize_path(template: str) -> str:
    """Collapse every ``{param}`` to a single placeholder so name-only differences conflict."""
    return _TEMPLATE_PARAM.sub("{}", template)


def load_operations(openapi_dir: Path) -> dict[str, dict]:
    """Load both generated specs and index their operations by ``operationId``.

    Raises :class:`ContractError` when a file is missing, unparsable or its
    paths member is not an object.
    """
    operations: dict[str, dict] = {}
    for filename in (CONTROL_PLANE_SPEC, DATA_LAYER_SPEC):
        path = openapi_dir / filename
        if not path.is_file():
            raise ContractError(f"missing openapi file: {path}")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ContractError(f"unreadable openapi file {filename}: {type(exc).__name__}") from exc
        paths = document.get("paths")
        if not isinstance(paths, dict):
            raise ContractError(f"openapi file without paths: {filename}")
        for raw_path, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            for method, operation in path_item.items():
                if method.lower() not in {"get", "post", "put", "delete", "patch"} or not isinstance(operation, dict):
                    continue
                operation_id = operation.get("operationId")
                if isinstance(operation_id, str):
                    operations[operation_id] = {
                        "method": method.upper(),
                        "raw_path": raw_path,
                        "operation": operation,
                    }
    return operations


def build_route_table(openapi_dir: Path, *, management: bool = False) -> dict[str, OperationBinding]:
    """Validate the bound operations against the generated contract and index them by method and path.

    Returns a mapping of ``METHOD normalized-path`` to the binding. Startup is
    refused when an operation is missing, its parameters diverge from the
    binding's expectations, a POST binding has no required JSON request body,
    or any two operations in the contract normalize to the same method and
    path — a template that differs only in parameter names would make routing
    ambiguous. ``management=True`` adds the two management bindings.
    """
    operations = load_operations(openapi_dir)
    seen_normalized: dict[str, str] = {}
    for operation_id, found in operations.items():
        route_key = f"{found['method']} {normalize_path(found['raw_path'])}"
        previous = seen_normalized.get(route_key)
        if previous is not None and previous != operation_id:
            raise ContractError(f"route conflict on {route_key}: {previous} vs {operation_id}")
        seen_normalized[route_key] = operation_id

    specs = OPERATION_BINDINGS + (MANAGEMENT_OPERATION_BINDINGS if management else ())
    table: dict[str, OperationBinding] = {}
    for spec in specs:
        operation_id = spec["operation_id"]
        contract_entry: dict | None = operations.get(operation_id)
        if contract_entry is None:
            raise ContractError(f"missing operation in generated contract: {operation_id}")
        if contract_entry["method"] != spec["method"]:
            raise ContractError(f"operation {operation_id} is not {spec['method']} in the contract")
        raw_path: str = contract_entry["raw_path"]
        normalized = normalize_path(raw_path)
        if normalized != normalize_path(spec["path"]):
            raise ContractError(f"operation {operation_id} moved: contract path {raw_path} != binding {spec['path']}")
        operation: dict = contract_entry["operation"]
        if spec["method"] == "POST" and not operation.get("requestBody"):
            raise ContractError(f"operation {operation_id} has no request body in the contract")
        raw_params = []
        required_params = []
        for parameter in operation.get("parameters", []):
            if not isinstance(parameter, dict) or parameter.get("in") != "path":
                continue
            name = parameter.get("name")
            if isinstance(name, str):
                raw_params.append(name)
                if parameter.get("required"):
                    required_params.append(name)
        template_params = tuple(re.findall(r"\{([^}]+)\}", raw_path))
        if sorted(raw_params) != sorted(template_params):
            raise ContractError(f"operation {operation_id} path parameters diverge from the contract")
        table[f"{spec['method']} {normalized}"] = OperationBinding(
            operation_id=operation_id,
            method=spec["method"],
            raw_path=raw_path,
            normalized_path=normalized,
            param_names=tuple(template_params),
            required_params=tuple(required_params),
            action=spec["action"],
            resource_type=spec["resource_type"],
        )
    return table


def extract_path_params(pattern: str, path: str) -> dict[str, str] | None:
    """Match a raw template against a concrete path, returning parameter values.

    ``None`` when the path does not match the template (segment count or
    non-empty-segment mismatch). Parameter values may be empty only when the
    template segment would also accept it — caller validates semantic content.
    """
    pattern_segments = pattern.strip("/").split("/")
    path_segments = path.strip("/").split("/")
    if len(pattern_segments) != len(path_segments):
        return None
    values: dict[str, str] = {}
    for template_segment, actual in zip(pattern_segments, path_segments, strict=True):
        if template_segment.startswith("{") and template_segment.endswith("}"):
            if not actual:
                return None
            values[template_segment[1:-1]] = actual
        elif template_segment != actual:
            return None
    return values
