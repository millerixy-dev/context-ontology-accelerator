# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.3: ``require_on_resource`` carries Ontology resources and trusted status.

The extension mirrors :meth:`require` exactly: an optional discovery probe and
server-side Cedar context ride the same single-domain decision path. The tests
use the real seed policies and the VS-POC-01 fixture grants, pin the resource
UUID / namespace attribute projection, the non-ACTIVE write deny for
``manageOntology`` on ``Ontology``, and that the MCP Namespace judgment
(:meth:`require`) stays byte-for-byte identical to the resource-typed path.
"""

from __future__ import annotations

from typing import Any

from coa_authorization.policy_evaluator import load_seed_policy
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.service import ALLOWED, DENIED, SERVICE_UNAVAILABLE, AuthorizationService

R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID


def _seed_items() -> dict[tuple[str, str], str]:
    """The seven built-in seed policies keyed by native Roles-table keys."""
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))
    return items


class Backend:
    """In-memory grant + policy tables keyed by native keys (as in VS-POC-01)."""

    def __init__(self) -> None:
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}
        for spec in fixtures.GRANTS:
            item = fixtures.build_grant_item(spec)
            self.grants[(item["PK"], item["SK"])] = item
        self.policies = _seed_items()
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


def _identity(alias: str):
    return InMemoryIdentityProvider(_trusted_config(), alias).resolve()


def _service_with_backend() -> tuple:
    backend = Backend()
    service = _service(backend)
    return service, backend


def _role_view(decision) -> tuple[str, ...]:
    return tuple(role["role"] for role in decision.resource_roles)


# ---------------------------------------------------------------------------
# Resource UUID and namespace attribute projection


def test_probe_receives_the_target_uuid_exactly_once_on_allow():
    service, _backend = _service_with_backend()
    alice = _identity("alice")
    calls: list[str] = []
    decision = service.require_on_resource(alice, "viewOntology", R, resource_type="Ontology", probe=calls.append)
    assert decision.allowed is True and decision.code == ALLOWED
    assert calls == [R]  # the Ontology resource id is the namespace UUID
    assert decision.probe_calls == 1


def test_probe_never_invoked_on_deny():
    service, _backend = _service_with_backend()
    alice = _identity("alice")  # Owner of R only
    calls: list[str] = []
    decision = service.require_on_resource(alice, "viewOntology", L, resource_type="Ontology", probe=calls.append)
    assert decision.allowed is False and decision.code == DENIED
    assert calls == [] and decision.probe_calls == 0


def test_namespace_attribute_projects_domain_roles_only():
    """Bob holds data-steward via a Group scoped to retail only."""
    service, _backend = _service_with_backend()
    bob = _identity("bob")
    retail = service.require_on_resource(bob, "viewOntology", R, resource_type="Ontology")
    logistics = service.require_on_resource(bob, "viewOntology", L, resource_type="Ontology")
    assert retail.allowed is True and _role_view(retail) == ("data-steward",)
    assert logistics.allowed is False and logistics.resource_roles == []
    # Retail roles never leak into the logistics decision input.
    assert all(role["resourceUID"] == R for role in retail.resource_roles)


# ---------------------------------------------------------------------------
# The five subjects against the real seed policies


def test_subject_matrix_view_and_manage_on_ontology():
    service, _backend = _service_with_backend()
    active = {"namespaceStatus": "ACTIVE"}
    archived = {"namespaceStatus": "ARCHIVED"}
    cases = {
        # Owner: full manage in an ACTIVE domain, denied in the other.
        "alice": {"view_R": True, "view_L": False, "manage_R_active": True, "manage_R_archived": False},
        # data-steward (via group): same shape as the owner for ontology.
        "bob": {"view_R": True, "view_L": False, "manage_R_active": True, "manage_R_archived": False},
        # platform-viewer: reads everywhere, manages nowhere.
        "eve": {"view_R": True, "view_L": True, "manage_R_active": False, "manage_R_archived": False},
        # data-analyst: schema-blind — no ontology reads, no ontology writes.
        "carol": {"view_R": False, "view_L": False, "manage_R_active": False, "manage_R_archived": False},
        # no role at all: early deny without policy evaluation.
        "frank": {"view_R": False, "view_L": False, "manage_R_active": False, "manage_R_archived": False},
    }
    for alias, expected in cases.items():
        identity = _identity(alias)
        view_r = service.require_on_resource(identity, "viewOntology", R, resource_type="Ontology")
        view_l = service.require_on_resource(identity, "viewOntology", L, resource_type="Ontology")
        manage_active = service.require_on_resource(
            identity, "manageOntology", R, resource_type="Ontology", context=active
        )
        manage_archived = service.require_on_resource(
            identity, "manageOntology", R, resource_type="Ontology", context=archived
        )
        assert view_r.allowed is expected["view_R"], alias
        assert view_l.allowed is expected["view_L"], alias
        assert manage_active.allowed is expected["manage_R_active"], alias
        assert manage_archived.allowed is expected["manage_R_archived"], alias


def test_no_role_subject_is_denied_with_no_roles_projected():
    service, _backend = _service_with_backend()
    frank = _identity("frank")
    decision = service.require_on_resource(frank, "viewOntology", R, resource_type="Ontology")
    assert decision.allowed is False and decision.code == DENIED
    assert decision.global_roles == [] and decision.resource_roles == []


# ---------------------------------------------------------------------------
# Parity with the MCP Namespace judgment


def test_resource_typed_decision_matches_mcp_namespace_judgment():
    service, _backend = _service_with_backend()
    for alias in ("admin", "eve", "alice", "bob", "carol", "david", "multi", "frank"):
        identity = _identity(alias)
        for domain in (R, L):
            mcp_view = service.require(identity, "viewOntology", domain)
            onto_view = service.require_on_resource(identity, "viewOntology", domain, resource_type="Ontology")
            assert (onto_view.code, onto_view.allowed) == (mcp_view.code, mcp_view.allowed), alias
            assert onto_view.global_roles == mcp_view.global_roles, alias
            assert onto_view.resource_roles == mcp_view.resource_roles, alias
            assert onto_view.candidate_count == mcp_view.candidate_count, alias


def test_manage_judgment_matches_with_identical_context():
    service, _backend = _service_with_backend()
    for alias in ("alice", "bob", "eve", "admin"):
        identity = _identity(alias)
        for status in ("ACTIVE", "ARCHIVED"):
            context = {"namespaceStatus": status}
            mcp = service.require(identity, "manageOntology", R, context=context)
            onto = service.require_on_resource(identity, "manageOntology", R, resource_type="Ontology", context=context)
            assert (onto.code, onto.allowed) == (mcp.code, mcp.allowed), (alias, status)


def test_fail_closed_parity_when_the_grant_table_is_unreadable():
    service, backend = _service_with_backend()
    backend.grant_table_missing = True
    alice = _identity("alice")
    decision = service.require_on_resource(alice, "viewOntology", R, resource_type="Ontology")
    assert decision.code == SERVICE_UNAVAILABLE and decision.allowed is False
    mcp_decision = service.require(alice, "viewOntology", R)
    assert mcp_decision.code == SERVICE_UNAVAILABLE


def test_missing_policy_snapshot_fails_closed():
    service, backend = _service_with_backend()
    backend.policy_table_missing = True
    alice = _identity("alice")
    decision = service.require_on_resource(alice, "viewOntology", R, resource_type="Ontology")
    assert decision.code == SERVICE_UNAVAILABLE and decision.allowed is False
