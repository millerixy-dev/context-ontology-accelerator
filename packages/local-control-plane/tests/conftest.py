# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared in-memory backends and identities for the local API adapter tests."""

from __future__ import annotations

from typing import Any

import pytest
from coa_authorization.policy_evaluator import load_seed_policy
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.service import AuthorizationService

R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID


def seed_policy_items() -> dict[tuple[str, str], str]:
    """The seven built-in policies keyed by native Roles-table keys."""
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))
    return items


class Backend:
    """In-memory grant + policy tables keyed by native keys (index and base share state)."""

    def __init__(self) -> None:
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}
        for spec in fixtures.GRANTS:
            item = fixtures.build_grant_item(spec)
            self.grants[(item["PK"], item["SK"])] = item
        self.policies = seed_policy_items()
        self.grant_table_missing = False
        self.policy_table_missing = False

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        key = params.expression_values.get(":pk")
        return [dict(item) for (_, _), item in self.grants.items() if item.get("principalKey") == key]

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        return self.grants.get((key["PK"], key["SK"]))

    def service(self) -> AuthorizationService:
        """Bind the authorization service to this backend."""

        class PolicyDAO:
            def __init__(self, backend: Backend) -> None:
                self._backend = backend

            def get(
                self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False
            ) -> Any:
                if self._backend.policy_table_missing:
                    raise RuntimeError("policy table missing")
                text = self._backend.policies.get((key["PK"], key["SK"]))
                return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": text} if text is not None else None

        return AuthorizationService(candidate_dao=self, base_dao=self, policy_dao=PolicyDAO(self))


class NamespacesDAO:
    """In-memory Namespaces table: scan over METADATA records and batch_get."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.records = records
        self.fail = False

    def scan(
        self,
        *,
        filter_expression: str | None = None,
        expression_values: dict[str, Any] | None = None,
        exclusive_start_key: dict[str, Any] | None = None,
    ) -> Any:
        if self.fail:
            raise RuntimeError("namespaces table missing")
        from coa_common.dao import PaginatedResult

        wanted = (expression_values or {}).get(":sk")
        items = [dict(record) for record in self.records if not wanted or record.get("SK") == wanted]
        return PaginatedResult(items=items, last_evaluated_key=None)

    def batch_get(self, keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("namespaces table missing")
        wanted = {(key["PK"], key["SK"]) for key in keys}
        return [dict(record) for record in self.records if (record.get("PK"), record.get("SK")) in wanted]


def namespace_record(
    ns_id: str,
    *,
    name: str,
    display_name: str,
    status: str = "ACTIVE",
    language: str = "en",
) -> dict[str, Any]:
    """One Namespaces METADATA record with the fields the native summary needs."""
    return {
        "PK": f"NS#{ns_id}",
        "SK": "METADATA",
        "namespaceId": ns_id,
        "name": name,
        "displayName": display_name,
        "status": status,
        "language": language,
        "sourceCount": 0,
        "createdAt": "2026-12-20T00:00:00Z",
        "updatedAt": "2026-12-20T00:00:00Z",
    }


def console_namespaces() -> list[dict[str, Any]]:
    """The two active fixture domains plus one pending reservation (never shown)."""
    return [
        namespace_record(R, name="retail", display_name="Retail Sales"),
        namespace_record(L, name="logistics", display_name="Logistics"),
        namespace_record(
            "33333333-3333-4333-8333-333333333333",
            name="pending",
            display_name="Pending",
            status="PENDING",
        ),
    ]


def domain_role_copies() -> list[dict[str, Any]]:
    """The four built-in domain roles copied into each fixture domain partition."""
    records: list[dict[str, Any]] = []
    for ns_id in (R, L):
        for role_id, _, _filename in fixtures.BUILT_IN_ROLES:
            if role_id in {"default", "platform-admin", "platform-viewer"}:
                continue  # GLOBAL/template roles, not domain copies
            records.append(
                {
                    "PK": f"NS#{ns_id}",
                    "SK": f"ROLE#{role_id}",
                    "name": role_id,
                    "description": f"copy of {role_id}",
                    "isBuiltIn": "true",
                    "scope": "NAMESPACE",
                }
            )
    return records


@pytest.fixture()
def trusted_config() -> TrustConfig:
    principals = {}
    for principal in fixtures.PRINCIPALS:
        principals[principal.alias] = PrincipalRecord(
            user_id=principal.user_id,
            email=principal.email,
            email_verified=bool(principal.email),
            enabled=True,
        )
    groups = {"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))}
    return TrustConfig(principals=principals, groups=groups)


@pytest.fixture()
def identity_factory(trusted_config: TrustConfig):
    def resolve(alias: str) -> Any:
        return InMemoryIdentityProvider(trusted_config, alias).resolve()

    return resolve


@pytest.fixture()
def backend() -> Backend:
    return Backend()


def add_field_overrides(store: Backend) -> None:
    """Write distinguishable non-empty overrides on multi's two domain grants.

    The retail maintainer grant and the logistics analyst grant each carry a
    non-empty ``tableAllowlist`` and ``columnDenylist`` so the field-visibility
    assertions compare real values, not absent fields.
    """
    overrides = {
        (f"Namespace::{R}#User::multi", "ROLE#namespace-maintainer"): {
            "tableAllowlist": ["retail_orders", "retail_customers"],
            "columnDenylist": {"retail_orders": ["internal_cost"]},
        },
        (f"Namespace::{L}#User::multi", "ROLE#data-analyst"): {
            "tableAllowlist": ["logistics_shipments"],
            "columnDenylist": {"logistics_shipments": ["driver_ssn"]},
        },
    }
    for key, fields in overrides.items():
        assert key in store.grants, f"fixture grant missing: {key}"
        store.grants[key].update(fields)
