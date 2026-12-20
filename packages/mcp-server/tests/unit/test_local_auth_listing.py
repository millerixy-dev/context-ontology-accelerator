# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Listing authorization tests: platform list entry, viewSource domains, review extraction.

Covers the VS-CONSOLE-01 requirements: a principal without any grant may list
under the validated default policy, platform roles participate in the
``Namespace::*`` decision, domain roles stay out of it, and ``viewSource`` is
evaluated per domain with every depended-on policy validated first.
"""

from __future__ import annotations

from typing import Any

import pytest
from coa_authorization.policy_evaluator import load_seed_policy
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.review import GrantReadError, collect_reviewed_grants, review_grants
from coa_mcp.local_auth.service import (
    ALLOWED,
    DENIED,
    SERVICE_UNAVAILABLE,
    AuthorizationService,
)

R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID
PLATFORM_WILDCARD = "*"


def _seed_items() -> dict[tuple[str, str], str]:
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))
    return items


class Backend:
    """In-memory grant + policy tables keyed by native keys."""

    def __init__(
        self, *, principals: tuple[str, ...] = ("admin", "eve", "alice", "bob", "carol", "david", "frank", "multi")
    ) -> None:
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}
        selected = [
            spec for spec in fixtures.GRANTS if spec.principal_id in principals or spec.principal_type == "Group"
        ]
        for spec in selected:
            item = fixtures.build_grant_item(spec)
            self.grants[(item["PK"], item["SK"])] = item
        self.policies = _seed_items()
        self.grant_table_missing = False
        self.policy_table_missing = False

    # grant candidate DAO
    def query_all(self, params: Any) -> list[dict[str, Any]]:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        key = params.expression_values.get(":pk")
        return [dict(item) for (_, _), item in self.grants.items() if item.get("principalKey") == key]

    # base grant DAO
    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        return self.grants.get((key["PK"], key["SK"]))


class PolicyDAO:
    def __init__(self, backend: Backend) -> None:
        self.backend = backend

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        if self.backend.policy_table_missing:
            raise RuntimeError("policy table missing")
        text = self.backend.policies.get((key["PK"], key["SK"]))
        return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": text} if text is not None else None


def _service(backend: Backend) -> AuthorizationService:
    return AuthorizationService(candidate_dao=backend, base_dao=backend, policy_dao=PolicyDAO(backend))


def _trusted_config() -> TrustConfig:
    principals = {}
    for p in fixtures.PRINCIPALS:
        principals[p.alias] = PrincipalRecord(
            user_id=p.user_id,
            email=p.email,
            email_verified=bool(p.email),
            enabled=True,
        )
    groups = {"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))}
    return TrustConfig(principals=principals, groups=groups)


def _identity(alias: str) -> Any:
    return InMemoryIdentityProvider(_trusted_config(), alias).resolve()


# ---------------------------------------------------------------------------
# collect_reviewed_grants: all-domain retention


def test_collect_reviewed_keeps_both_domains():
    backend = Backend()
    reviewed = collect_reviewed_grants(_identity("multi"), candidate_dao=backend, base_dao=backend)
    resources = {item["resourceId"] for item in reviewed.items}
    assert resources == {R, L}
    assert reviewed.candidate_count == len(reviewed.items) == 2
    assert reviewed.base_reads == 2
    assert reviewed.skipped_deleted == 0


def test_collect_reviewed_dedupes_and_skips_deleted():
    backend = Backend()
    deleted_key = (f"Namespace::{R}#Group::retail-stewards", "ROLE#data-steward")

    class _DeletedBase:
        """Base-table view where the key is already gone while the index still returns it."""

        def get(
            self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False
        ) -> Any:
            if (key["PK"], key["SK"]) == deleted_key:
                return None
            return backend.get(key, consistent_read=consistent_read, raise_on_missing_table=raise_on_missing_table)

    reviewed = collect_reviewed_grants(_identity("bob"), candidate_dao=backend, base_dao=_DeletedBase())
    assert reviewed.candidate_count == 1
    assert reviewed.base_reads == 1
    assert reviewed.skipped_deleted == 1
    assert reviewed.items == []


def test_collect_reviewed_role_mismatch_fails_closed():
    backend = Backend()
    mismatched_key = (f"Namespace::{R}#User::carol", "ROLE#data-analyst")

    class _MutatedBase:
        """Base-table record whose role diverges from the index candidate."""

        def get(
            self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False
        ) -> Any:
            item = backend.get(key, consistent_read=consistent_read, raise_on_missing_table=raise_on_missing_table)
            if item is not None and (key["PK"], key["SK"]) == mismatched_key:
                return {**item, "role": "platform-admin"}
            return item

    with pytest.raises(GrantReadError):
        collect_reviewed_grants(_identity("carol"), candidate_dao=backend, base_dao=_MutatedBase())


def test_review_grants_single_domain_projection_unchanged():
    backend = Backend()
    reviewed = review_grants(_identity("multi"), candidate_dao=backend, base_dao=backend, domain=R)
    assert {item["resourceId"] for item in reviewed.items} == {R}
    reviewed_l = review_grants(_identity("multi"), candidate_dao=backend, base_dao=backend, domain=L)
    assert {item["resourceId"] for item in reviewed_l.items} == {L}


# ---------------------------------------------------------------------------
# authorize_listing: default-only principals reach Cedar


def test_listing_without_grants_allowed_under_default_policy():
    backend = Backend()
    service = _service(backend)
    decision = service.authorize_listing(_identity("frank"))
    assert decision.allowed is True
    assert decision.code == ALLOWED
    assert decision.global_roles == []
    assert decision.resource_roles == []
    assert decision.candidate_count == 0


def test_listing_with_platform_role_projects_global_roles_only():
    backend = Backend()
    service = _service(backend)
    decision = service.authorize_listing(_identity("eve"))
    assert decision.allowed is True
    assert decision.global_roles == ["platform-viewer"]
    assert decision.resource_roles == []


def test_listing_domain_roles_do_not_widen_platform_decision():
    backend = Backend()
    service = _service(backend)
    decision = service.authorize_listing(_identity("multi"))
    assert decision.allowed is True
    assert decision.global_roles == []
    assert decision.resource_roles == []


def test_listing_grant_table_failure_fails_closed():
    backend = Backend()
    backend.grant_table_missing = True
    service = _service(backend)
    decision = service.authorize_listing(_identity("frank"))
    assert decision.code == SERVICE_UNAVAILABLE
    assert decision.allowed is False


def test_listing_missing_policy_fails_closed():
    backend = Backend()
    del backend.policies[("GLOBAL", "ROLE#default")]
    service = _service(backend)
    decision = service.authorize_listing(_identity("frank"))
    assert decision.code == SERVICE_UNAVAILABLE
    assert decision.allowed is False


# ---------------------------------------------------------------------------
# view_source_domains: per-domain field visibility


def test_view_source_multi_sees_retail_only():
    backend = Backend()
    service = _service(backend)
    decision = service.view_source_domains(_identity("multi"))
    assert decision.code == ALLOWED
    assert decision.failed is False
    assert R in decision.namespaces
    assert L not in decision.namespaces
    assert PLATFORM_WILDCARD not in decision.namespaces


def test_view_source_platform_viewer_is_platform_wide():
    backend = Backend()
    service = _service(backend)
    decision = service.view_source_domains(_identity("eve"))
    assert decision.code == ALLOWED
    assert PLATFORM_WILDCARD in decision.namespaces


def test_view_source_analyst_has_no_schema_visibility():
    backend = Backend()
    service = _service(backend)
    decision = service.view_source_domains(_identity("carol"))
    assert decision.code == ALLOWED
    assert R not in decision.namespaces
    assert PLATFORM_WILDCARD not in decision.namespaces


def test_view_source_policy_missing_fails_whole_request():
    backend = Backend()
    del backend.policies[("NAMESPACE_TEMPLATE", "ROLE#namespace-maintainer")]
    service = _service(backend)
    decision = service.view_source_domains(_identity("multi"))
    assert decision.failed is True
    assert decision.namespaces == frozenset()


def test_view_source_grant_table_failure_fails_closed():
    backend = Backend()
    backend.grant_table_missing = True
    service = _service(backend)
    decision = service.view_source_domains(_identity("multi"))
    assert decision.failed is True


# ---------------------------------------------------------------------------
# require_on_resource: parameterized single-domain decision


def test_require_on_resource_view_source_domain_split():
    backend = Backend()
    service = _service(backend)
    retail = service.require_on_resource(_identity("multi"), "viewSource", R, resource_type="Source")
    logistics = service.require_on_resource(_identity("multi"), "viewSource", L, resource_type="Source")
    assert retail.allowed is True
    assert logistics.allowed is False
    assert logistics.code == DENIED


def test_require_on_resource_analyst_denied_view_source():
    backend = Backend()
    service = _service(backend)
    decision = service.require_on_resource(_identity("carol"), "viewSource", R, resource_type="Source")
    assert decision.allowed is False
    assert decision.code == DENIED


def test_require_on_resource_keeps_no_role_early_deny():
    backend = Backend()
    service = _service(backend)
    decision = service.require_on_resource(_identity("frank"), "viewSource", R, resource_type="Source")
    assert decision.allowed is False
    assert decision.code == DENIED
    assert decision.candidate_count == 0


def test_require_view_ontology_regression_unchanged():
    backend = Backend()
    service = _service(backend)
    assert service.require(_identity("frank"), "viewOntology", R).code == DENIED
    assert service.require(_identity("bob"), "viewOntology", R).code == ALLOWED
    assert service.require(_identity("bob"), "viewOntology", L).code == DENIED
