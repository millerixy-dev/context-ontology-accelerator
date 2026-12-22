# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Service tests: 16-combination matrix, projection, fail-closed, probe calls."""

from __future__ import annotations

from typing import Any

import pytest
from coa_authorization.policy_evaluator import load_seed_policy
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.service import ALLOWED, DENIED, SERVICE_UNAVAILABLE, AuthorizationService

R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID


def _seed_items() -> dict[tuple[str, str], str]:
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))
    return items


class Backend:
    """In-memory grant + policy tables keyed by native keys."""

    def __init__(self) -> None:
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}
        for spec in fixtures.GRANTS:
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


def test_sixteen_combination_matrix_matches_poc():
    backend = Backend()
    service = _service(backend)
    config = _trusted_config()
    for (alias, domain_key), expected in fixtures.EXPECTED_VIEW_ONTOLOGY.items():
        identity = InMemoryIdentityProvider(config, alias).resolve()
        decision = service.require(identity, "viewOntology", fixtures.DOMAINS[domain_key])
        assert decision.allowed is expected, f"{alias}/{domain_key}: expected {expected}, got {decision.code}"
        assert decision.code == (ALLOWED if expected else DENIED)


def test_multi_projects_only_target_domain_role():
    backend = Backend()
    service = _service(backend)
    identity = InMemoryIdentityProvider(_trusted_config(), "multi").resolve()
    retail = service.require(identity, "viewOntology", R)
    logistics = service.require(identity, "viewOntology", L)
    assert retail.allowed and {r["role"] for r in retail.resource_roles} == {"namespace-maintainer"}
    assert not logistics.allowed and {r["role"] for r in logistics.resource_roles} == {"data-analyst"}


def test_probe_called_once_on_allow_zero_on_deny():
    backend = Backend()
    service = _service(backend)
    config = _trusted_config()
    calls: list[str] = []
    bob = InMemoryIdentityProvider(config, "bob").resolve()
    assert service.require(bob, "viewOntology", R, probe=calls.append).probe_calls == 1
    assert calls == [R]
    assert service.require(bob, "viewOntology", L, probe=calls.append).probe_calls == 0
    assert calls == [R]


def test_partial_revocation_keeps_other_source():
    backend = Backend()
    service = _service(backend)
    config = _trusted_config()
    # Bob has only group grant in fixtures; adding a direct grant then revoking group keeps allow.
    from coa_mcp.local_auth.fixtures import GrantSpec

    item = fixtures.build_grant_item(GrantSpec("User", "bob", "data-steward", "Namespace", R))
    backend.grants[(item["PK"], item["SK"])] = item
    group_item = fixtures.build_grant_item(GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", R))
    del backend.grants[(group_item["PK"], group_item["SK"])]
    bob = InMemoryIdentityProvider(config, "bob").resolve()
    assert service.require(bob, "viewOntology", R).allowed is True


def test_last_grant_deleted_denies_even_if_index_candidate_stale():
    backend = Backend()
    service = _service(backend)
    config = _trusted_config()
    # Stale index candidate remains (query_all), base table has no item.
    bob = InMemoryIdentityProvider(config, "bob").resolve()
    group_item = fixtures.build_grant_item(
        fixtures.GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", R)
    )
    del backend.grants[(group_item["PK"], group_item["SK"])]
    backend.stale_candidates = [group_item]  # type: ignore[attr-defined]
    # Emulate stale index by overriding query_all on this instance.
    original = backend.query_all

    def stale_query(params: Any) -> list[dict[str, Any]]:
        key = params.expression_values.get(":pk")
        result = original(params)
        result.extend(i for i in backend.stale_candidates if i.get("principalKey") == key)
        return result

    backend.query_all = stale_query  # type: ignore[method-assign]
    decision = service.require(bob, "viewOntology", R)
    assert not decision.allowed
    assert decision.skipped_deleted >= 1


def test_admin_fails_closed_on_missing_policy():
    backend = Backend()
    backend.policies.pop(("GLOBAL", "ROLE#default"))
    service = _service(backend)
    admin = InMemoryIdentityProvider(_trusted_config(), "admin").resolve()
    decision = service.require(admin, "viewOntology", R)
    assert decision.code == SERVICE_UNAVAILABLE and not decision.allowed


def test_all_principals_fail_closed_on_grant_table_missing():
    backend = Backend()
    backend.grant_table_missing = True
    service = _service(backend)
    for alias in ("admin", "bob", "frank"):
        identity = InMemoryIdentityProvider(_trusted_config(), alias).resolve()
        decision = service.require(identity, "viewOntology", R)
        assert decision.code == SERVICE_UNAVAILABLE and not decision.allowed
        assert decision.probe_calls == 0


def test_carol_query_allowed_but_view_ontology_denied():
    backend = Backend()
    service = _service(backend)
    carol = InMemoryIdentityProvider(_trusted_config(), "carol").resolve()
    assert service.require(carol, "query", R).allowed is True
    assert service.require(carol, "viewOntology", R).allowed is False


def test_eve_manage_ontology_active_vs_archived():
    """platform-viewer cannot manageOntology; platform-admin can only when ACTIVE."""
    backend = Backend()
    service = _service(backend)
    config = _trusted_config()
    eve = InMemoryIdentityProvider(config, "eve").resolve()
    admin = InMemoryIdentityProvider(config, "admin").resolve()
    assert service.require(eve, "manageOntology", R, context={"namespaceStatus": "ACTIVE"}).allowed is False
    assert service.require(admin, "manageOntology", R, context={"namespaceStatus": "ACTIVE"}).allowed is True
    # default.cedar forbid overrides every permit when status is not ACTIVE.
    assert service.require(admin, "manageOntology", R, context={"namespaceStatus": "ARCHIVED"}).allowed is False


def test_malformed_policy_is_service_unavailable_not_plain_deny():
    backend = Backend()
    backend.policies[("GLOBAL", "ROLE#default")] = "not valid cedar !!!"
    service = _service(backend)
    admin = InMemoryIdentityProvider(_trusted_config(), "admin").resolve()
    decision = service.require(admin, "viewOntology", R)
    assert decision.code == SERVICE_UNAVAILABLE and not decision.allowed


def test_opt_in_ontology_viewer_is_scoped_and_integrity_checked(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("COA_LOCAL_DISCOVERY_ROLE_ENABLED", "1")
    backend = Backend()
    policy = fixtures.discovery_policy_item()
    key = (policy["PK"], policy["SK"])
    backend.policies[key] = policy["cedarPolicy"]
    grant = fixtures.build_grant_item(fixtures.GrantSpec("User", "frank", fixtures.DISCOVERY_ROLE, "Namespace", R))
    backend.grants[(grant["PK"], grant["SK"])] = grant
    service = _service(backend)
    viewer = InMemoryIdentityProvider(_trusted_config(), "frank").resolve()

    assert service.require(viewer, "viewOntology", R).code == ALLOWED
    assert service.require(viewer, "query", R).code == DENIED
    assert service.require(viewer, "viewOntology", L).code == DENIED

    monkeypatch.delenv("COA_LOCAL_DISCOVERY_ROLE_ENABLED")
    assert service.require(viewer, "viewOntology", R).code == SERVICE_UNAVAILABLE
    monkeypatch.setenv("COA_LOCAL_DISCOVERY_ROLE_ENABLED", "1")
    backend.policies[key] += "permit(principal, action, resource);"
    assert service.require(viewer, "query", R).code == SERVICE_UNAVAILABLE
