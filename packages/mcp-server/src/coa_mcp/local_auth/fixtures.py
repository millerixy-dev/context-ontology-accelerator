# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local role, principal and grant fixtures for the controlled demo backend.

The role set matches the native v0.4.0 built-in roles: six assignable roles
plus the non-assignable ``default`` policy. Principal and grant fixtures mirror
the VS-POC-01 eight-principal / two-domain matrix so the controlled entry can
be verified against the recorded native decisions.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from coa_common import sanitize_principal_key

RETAIL_UUID = "11111111-1111-4111-8111-111111111111"
LOGISTICS_UUID = "22222222-2222-4222-8222-222222222222"
DOMAINS = {"R": RETAIL_UUID, "L": LOGISTICS_UUID}

# role id, partition key, seed file. ``default`` is required but not assignable.
BUILT_IN_ROLES: tuple[tuple[str, str, str], ...] = (
    ("default", "GLOBAL", "default.cedar"),
    ("platform-admin", "GLOBAL", "global_admin.cedar"),
    ("platform-viewer", "GLOBAL", "global_viewer.cedar"),
    ("namespace-owner", "NAMESPACE_TEMPLATE", "namespace_owner.cedar"),
    ("data-steward", "NAMESPACE_TEMPLATE", "namespace_data_steward.cedar"),
    ("data-analyst", "NAMESPACE_TEMPLATE", "namespace_data_analyst.cedar"),
    ("namespace-maintainer", "NAMESPACE_TEMPLATE", "namespace_maintainer.cedar"),
)
ASSIGNABLE_ROLES = frozenset(role for role, _, _ in BUILT_IN_ROLES if role != "default")
DISCOVERY_ROLE = "ontology-viewer"
DISCOVERY_POLICY = Path(__file__).with_name("ontology_viewer.cedar")
DEFAULT_ROLE = "default"
GRANTED_AT = "2026-12-20T00:00:00Z"
GRANTED_BY = "coa-auth"


@dataclass(frozen=True)
class Principal:
    """A controlled identity: stable id, verified email and trusted groups."""

    alias: str
    user_id: str
    email: str = ""
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class GrantSpec:
    """One grant: principal type/id, role, resource type/id."""

    principal_type: str
    principal_id: str
    role: str
    resource_type: str
    resource_id: str


PRINCIPALS: tuple[Principal, ...] = (
    Principal("admin", "admin"),
    Principal("eve", "eve"),
    Principal("alice", "alice", email="alice@example.com"),
    Principal("bob", "bob", groups=("retail-stewards",)),
    Principal("carol", "carol"),
    Principal("david", "david"),
    Principal("frank", "frank"),
    Principal("multi", "multi"),
)

GRANTS: tuple[GrantSpec, ...] = (
    GrantSpec("User", "admin", "platform-admin", "Platform", "GLOBAL"),
    GrantSpec("User", "eve", "platform-viewer", "Platform", "GLOBAL"),
    GrantSpec("User", "alice@example.com", "namespace-owner", "Namespace", RETAIL_UUID),
    GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", RETAIL_UUID),
    GrantSpec("User", "carol", "data-analyst", "Namespace", RETAIL_UUID),
    GrantSpec("User", "david", "data-steward", "Namespace", LOGISTICS_UUID),
    GrantSpec("User", "multi", "namespace-maintainer", "Namespace", RETAIL_UUID),
    GrantSpec("User", "multi", "data-analyst", "Namespace", LOGISTICS_UUID),
)

# Expected viewOntology decisions from VS-POC-01, keyed by (principal, domain).
EXPECTED_VIEW_ONTOLOGY: dict[tuple[str, str], bool] = {
    ("admin", "R"): True,
    ("admin", "L"): True,
    ("eve", "R"): True,
    ("eve", "L"): True,
    ("alice", "R"): True,
    ("alice", "L"): False,
    ("bob", "R"): True,
    ("bob", "L"): False,
    ("carol", "R"): False,
    ("carol", "L"): False,
    ("david", "R"): False,
    ("david", "L"): True,
    ("frank", "R"): False,
    ("frank", "L"): False,
    ("multi", "R"): True,
    ("multi", "L"): False,
}


def build_grant_item(grant: GrantSpec) -> dict[str, str]:
    """Build a grant item with the native 13-field layout and encoded keys."""
    encoded = sanitize_principal_key(grant.principal_id)
    platform = grant.resource_type == "Platform"
    resource_part = f"{grant.resource_type}::{grant.resource_id}"
    namespace_key = "NS#GLOBAL" if platform else f"NS#{grant.resource_id}"
    return {
        "PK": f"{resource_part}#{grant.principal_type}::{encoded}",
        "SK": f"ROLE#{grant.role}",
        "resourceType": grant.resource_type,
        "resourceId": grant.resource_id,
        "principalType": grant.principal_type,
        "principalId": grant.principal_id,
        "role": grant.role,
        "principalKey": f"{grant.principal_type}::{encoded}",
        "resourceRoleKey": f"{resource_part}#ROLE#{grant.role}",
        "namespaceKey": namespace_key,
        "principalRoleKey": f"{grant.principal_type}::{encoded}#ROLE#{grant.role}",
        "grantedBy": GRANTED_BY,
        "grantedAt": GRANTED_AT,
    }


def discovery_role_enabled() -> bool:
    """Whether this local process enables the optional discovery role."""
    return os.environ.get("COA_LOCAL_DISCOVERY_ROLE_ENABLED") == "1"


def _policy_item(role_id: str, partition: str, path: Path, *, built_in: bool) -> dict[str, str]:
    policy = path.read_text(encoding="utf-8")
    if not policy.strip():
        raise ValueError(f"seed policy is empty: {path.name}")
    return {
        "PK": partition,
        "SK": f"ROLE#{role_id}",
        "name": role_id,
        "description": f"seed {path.name}",
        "isBuiltIn": "true" if built_in else "false",
        "cedarPolicy": policy,
        "scope": "GLOBAL" if partition == "GLOBAL" else "NAMESPACE",
        "createdAt": GRANTED_AT,
        "updatedAt": GRANTED_AT,
    }


def discovery_policy_item() -> dict[str, str]:
    """Build the namespace role template from the packaged local policy."""
    if not discovery_role_enabled():
        raise ValueError("COA_LOCAL_DISCOVERY_ROLE_ENABLED=1 is required")
    return _policy_item(DISCOVERY_ROLE, "NAMESPACE_TEMPLATE", DISCOVERY_POLICY, built_in=False)


def build_policy_items(seed_dir: Path) -> list[dict[str, str]]:
    """Build role templates for local initialization, including enabled extensions."""
    items = [
        _policy_item(role, partition, seed_dir / filename, built_in=True)
        for role, partition, filename in BUILT_IN_ROLES
    ]
    if discovery_role_enabled():
        items.append(discovery_policy_item())
    return items
