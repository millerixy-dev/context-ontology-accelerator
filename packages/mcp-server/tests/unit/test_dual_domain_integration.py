# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Group 5 dual-domain integration on a real control state and one shared graph store.

Two business domains (retail, logistics) share one SQLite control directory and
one SPARQL dataset: their named graphs coexist, distinguished only by graph IRI.
Every request runs the real authorization service (native Cedar, grant review,
policy snapshot) through the authorized stdio tool contract, and the test
counts every LocalControl discovery pass and every graph ``select`` so denials
provably never touch the graph layer.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from coa_mcp import authorized_stdio
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.service import DENIED, SERVICE_UNAVAILABLE, AuthorizationService
from coa_ontology.local import LocalArtifacts, LocalControl, initialize_state
from coa_ontology.local.artifacts import GraphEntry
from coa_ontology.local.control import ReleaseGraphRecord
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.jena import JenaGraphAdapter, SlotEndpoint
from rdflib import Dataset, URIRef

OPERATOR = "vs-auth01"
RETAIL = "retail"
LOGISTICS = "logistics"
COLD = "cold"
# The dual-domain state binds the same public UUIDs as the POC matrix so grant
# resource IDs, Cedar conditions and namespace bindings all agree.
R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID
COLD_UUID = "4c7a1e92-8b3d-4f0a-9c15-2e6d7a4b1c08"
READ_ENDPOINT = "http://127.0.0.1:3031/coa/query"
EX = "https://example.org/sales#"

_PREFIXES = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

"""

RETAIL_CUSTOMER = (
    _PREFIXES
    + """\
<https://coa.local/retail/customer> a owl:Ontology .
ex:Customer a owl:Class ;
    rdfs:label "Customer"@en .
ex:placed a owl:ObjectProperty ;
    rdfs:label "placed"@en ;
    rdfs:domain ex:Customer ;
    rdfs:range ex:Order .
ex:tier a owl:DatatypeProperty ;
    rdfs:label "tier"@en ;
    rdfs:domain ex:Customer ;
    rdfs:range xsd:string .
"""
)

RETAIL_SALES = (
    _PREFIXES
    + """\
<https://coa.local/retail/sales> a owl:Ontology .
ex:Order a owl:Class ;
    rdfs:label "SalesOrder"@en .
ex:Line a owl:Class ;
    rdfs:label "OrderLine"@en .
ex:hasLine a owl:ObjectProperty ;
    rdfs:label "hasLine"@en ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Line .
ex:amount a owl:DatatypeProperty ;
    rdfs:label "amount"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:integer .
ex:orderId a owl:DatatypeProperty ;
    rdfs:label "orderId"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .
"""
)

RETAIL_PRODUCT = (
    _PREFIXES
    + """\
<https://coa.local/retail/product> a owl:Ontology .
ex:Product a owl:Class ;
    rdfs:label "Product"@en .
ex:suppliedBy a owl:ObjectProperty ;
    rdfs:label "suppliedBy"@en ;
    rdfs:domain ex:Product ;
    rdfs:range ex:Supplier .
ex:productId a owl:DatatypeProperty ;
    rdfs:label "productId"@en ;
    rdfs:domain ex:Product ;
    rdfs:range xsd:string .
"""
)

LOGISTICS_SHIPPING = (
    _PREFIXES
    + """\
<https://coa.local/logistics/shipping> a owl:Ontology .
ex:Order a owl:Class ;
    rdfs:label "ShipmentOrder"@en .
ex:Shipment a owl:Class ;
    rdfs:label "Shipment"@en .
ex:hasConsignment a owl:ObjectProperty ;
    rdfs:label "hasConsignment"@en ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Shipment .
ex:shipmentId a owl:DatatypeProperty ;
    rdfs:label "shipmentId"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .
ex:route a owl:DatatypeProperty ;
    rdfs:label "route"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .
"""
)

LOGISTICS_CUSTOMER = (
    _PREFIXES
    + """\
<https://coa.local/logistics/customer> a owl:Ontology .
ex:Customer a owl:Class ;
    rdfs:label "LogisticsCustomer"@en .
ex:region a owl:DatatypeProperty ;
    rdfs:label "region"@en ;
    rdfs:domain ex:Customer ;
    rdfs:range xsd:string .
"""
)

RETAIL_SOURCES = {"customer": RETAIL_CUSTOMER, "sales": RETAIL_SALES, "product": RETAIL_PRODUCT}
LOGISTICS_SOURCES = {"shipping": LOGISTICS_SHIPPING, "customer": LOGISTICS_CUSTOMER}


class SharedTransport:
    """One SPARQL dataset holding both domains' named graphs, counting selects."""

    def __init__(self) -> None:
        self.dataset = Dataset()
        self.calls: list[str] = []

    def load(self, domain: str, sources: dict[str, str]) -> None:
        for name, turtle in sources.items():
            self.dataset.graph(URIRef(graph_iri_for(domain, name))).parse(data=turtle, format="turtle")

    def drop(self, domain: str, name: str) -> None:
        self.dataset.remove_graph(URIRef(graph_iri_for(domain, name)))

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        self.calls.append(url)
        return [{str(key): str(value) for key, value in row.asdict().items()} for row in self.dataset.query(query)]


class GrantStore:
    """One logical grant table shared by every service instance (multi-process stand-in).

    ``delete`` records the item in ``deleted``: the base-table view stops
    returning it immediately while the index view keeps surfacing it until the
    caller marks the index converged. That mirrors the real C07 window where a
    GSI still lists the deleted grant and only the strong base read rejects it.
    """

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.deleted: dict[tuple[str, str], dict[str, Any]] = {}
        for spec in fixtures.GRANTS:
            item = fixtures.build_grant_item(spec)
            self.items[(item["PK"], item["SK"])] = dict(item)
        # Group 5 acceptance fixtures beyond the POC matrix: Bob's overlapping
        # direct grant (C07) and Alice's logistics analyst role (Cedar denial).
        for spec in (
            fixtures.GrantSpec("User", "bob", "data-steward", "Namespace", fixtures.RETAIL_UUID),
            fixtures.GrantSpec("User", "alice", "data-analyst", "Namespace", fixtures.LOGISTICS_UUID),
        ):
            item = fixtures.build_grant_item(spec)
            self.items[(item["PK"], item["SK"])] = item

    def delete(self, spec: fixtures.GrantSpec) -> None:
        item = fixtures.build_grant_item(spec)
        key = (item["PK"], item["SK"])
        record = self.items.pop(key, None)
        if record is not None:
            self.deleted[key] = record


class CandidateDAO:
    """PrincipalIndex view over the shared store, with staleness controls."""

    def __init__(self, store: GrantStore) -> None:
        self.store = store
        self.stale_extra: list[dict[str, Any]] = []
        self.hidden: set[tuple[str, str]] = set()
        self.fail = False
        self.converged = False

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("principal index failure")
        key = params.expression_values.get(":pk")
        rows = []
        for (pk, sk), item in self.store.items.items():
            if item.get("principalKey") == key and (pk, sk) not in self.hidden:
                rows.append(dict(item))
        if not self.converged:
            rows.extend(dict(item) for (pk, _), item in self.store.deleted.items() if item.get("principalKey") == key)
        return rows + [dict(item) for item in self.stale_extra if item.get("principalKey") == key]


class BaseDAO:
    """Strongly consistent base-table view, counting reads."""

    def __init__(self, store: GrantStore) -> None:
        self.store = store
        self.reads = 0
        self.fail = False

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        self.reads += 1
        if self.fail:
            raise RuntimeError("base table failure")
        if (key["PK"], key["SK"]) in self.store.deleted:
            return None
        return self.store.items.get((key["PK"], key["SK"]))


class PolicyDAO:
    """Trusted seed policies served by primary key."""

    def __init__(self) -> None:
        from coa_authorization.policy_evaluator import load_seed_policy

        self.texts: dict[tuple[str, str], str] = {}
        for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
            self.texts[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        text = self.texts.get((key["PK"], key["SK"]))
        return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": text} if text is not None else None


def _seed_domain(
    artifacts: LocalArtifacts, control: LocalControl, domain: str, release: str, sources: dict[str, str]
) -> list[str]:
    entries: list[ReleaseGraphRecord] = []
    for ontology_id, turtle in sources.items():
        control.register_ontology(domain, ontology_id, graph_iri_for(domain, ontology_id), operator=OPERATOR)
        artifacts.save_revision(domain, ontology_id, "v1", {"ontology.ttl": turtle})
        entries.append(
            ReleaseGraphRecord(
                domain_key=domain,
                release="",
                ontology_id=ontology_id,
                graph_iri=graph_iri_for(domain, ontology_id),
                revision="v1",
            )
        )
    graph_entries = [GraphEntry(ontology_id=e.ontology_id, graph_iri=e.graph_iri, revision=e.revision) for e in entries]
    artifacts.write_release(domain, release, graph_entries)
    digest = artifacts.manifest_sha256(domain, release)
    assert digest is not None
    control.register_release(domain, release, digest, operator=OPERATOR, graphs=entries)
    return [e.graph_iri for e in entries]


@pytest.fixture
def env(tmp_path: Path) -> Any:
    state_dir = tmp_path / "state"
    initialize_state(state_dir, R, RETAIL, operator=OPERATOR)
    initialize_state(state_dir, L, LOGISTICS, operator=OPERATOR)
    # A registered but never-deployed third domain for the "no active release" case.
    initialize_state(state_dir, COLD_UUID, COLD, operator=OPERATOR)
    control = LocalControl(state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
    transport = SharedTransport()
    transport.load(RETAIL, RETAIL_SOURCES)
    transport.load(LOGISTICS, LOGISTICS_SOURCES)
    artifacts = LocalArtifacts(state_dir)
    retail_graphs = _seed_domain(artifacts, control, RETAIL, "A", RETAIL_SOURCES)
    logistics_graphs = _seed_domain(artifacts, control, LOGISTICS, "A", LOGISTICS_SOURCES)
    control.set_active(
        RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-retail", read_endpoint=READ_ENDPOINT
    )
    control.set_active(
        LOGISTICS, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-logistics", read_endpoint=READ_ENDPOINT
    )

    def trust() -> TrustConfig:
        principals = {
            p.alias: PrincipalRecord(
                user_id=p.user_id,
                email=p.email,
                email_verified=bool(p.email),
                enabled=True,
            )
            for p in fixtures.PRINCIPALS
        }
        groups = {"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))}
        return TrustConfig(principals=principals, groups=groups)

    yield SimpleNamespace(
        state=state_dir,
        control=control,
        transport=transport,
        store=GrantStore(),
        trust=trust(),
        retail_graphs=retail_graphs,
        logistics_graphs=logistics_graphs,
    )
    control.close()


@pytest.fixture
def discovery_counter(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count authorized-stdio discovery passes (one per allowed graph read)."""
    calls = {"count": 0}
    real = authorized_stdio.resolve_schema

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls["count"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(authorized_stdio, "resolve_schema", counting)
    return calls


def _pair(env: Any) -> tuple[CandidateDAO, BaseDAO, PolicyDAO]:
    candidate = CandidateDAO(env.store)
    base = BaseDAO(env.store)
    return candidate, base, PolicyDAO()


def _service(env: Any) -> tuple[AuthorizationService, CandidateDAO, BaseDAO]:
    candidate, base, policy = _pair(env)
    return AuthorizationService(candidate_dao=candidate, base_dao=base, policy_dao=policy), candidate, base


def _server(env: Any, *, subject: str, namespace_id: str, candidate: CandidateDAO, base: BaseDAO) -> Any:
    _, _, policy = _pair(env)
    service = AuthorizationService(candidate_dao=candidate, base_dao=base, policy_dao=policy)
    provider = InMemoryIdentityProvider(env.trust, subject)
    return authorized_stdio.build_server(
        env.state,
        namespace_id,
        "reader",
        "pw",
        identity_provider=provider,
        auth_service=service,
        adapter_factory=lambda slot, domain: JenaGraphAdapter(
            SlotEndpoint("http://127.0.0.1:3031"), domain, transport=env.transport
        ),
    )


async def _call(server: Any, namespace_id: str = R, **params: Any) -> dict[str, Any]:
    result = await server.call_tool("describe_schema", {"namespaceId": namespace_id, **params})
    return result.structuredContent["result"]


def _property_uris(classes: list[dict[str, Any]], class_uri: str) -> set[str]:
    item = next(c for c in classes if c["uri"] == class_uri)
    return {p["uri"] for p in item["properties"]}


GROUP_RETAIL = fixtures.GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", fixtures.RETAIL_UUID)


@pytest.mark.asyncio
async def test_two_domains_record_versions_and_graph_sets(env: Any) -> None:
    """5.1: an allowed request per domain records its version and exact graph set."""
    candidate, base = _pair(env)[:2]
    bob_retail = _server(env, subject="bob", namespace_id=R, candidate=candidate, base=base)
    david_logistics = _server(env, subject="david", namespace_id=L, candidate=candidate, base=base)
    retail = await _call(bob_retail, R)
    logistics = await _call(david_logistics, L)
    assert retail["state"] == "OK" and retail["ontologyVersion"] == "A"
    assert logistics["state"] == "OK" and logistics["ontologyVersion"] == "A"
    assert set(env.retail_graphs) == {graph_iri_for(RETAIL, name) for name in RETAIL_SOURCES}
    assert set(env.logistics_graphs) == {graph_iri_for(LOGISTICS, name) for name in LOGISTICS_SOURCES}


@pytest.mark.asyncio
async def test_same_iri_returns_only_domain_properties(env: Any) -> None:
    """5.1: identical class IRIs return only the requesting domain's properties."""
    candidate, base = _pair(env)[:2]
    bob_retail = _server(env, subject="bob", namespace_id=R, candidate=candidate, base=base)
    david_logistics = _server(env, subject="david", namespace_id=L, candidate=candidate, base=base)
    retail = await _call(bob_retail, R)
    logistics = await _call(david_logistics, L)
    retail_order = _property_uris(retail["classes"], EX + "Order")
    logistics_order = _property_uris(logistics["classes"], EX + "Order")
    assert {u.rsplit("#", 1)[1] for u in retail_order} == {"amount", "orderId", "hasLine"}
    assert {u.rsplit("#", 1)[1] for u in logistics_order} == {"shipmentId", "route", "hasConsignment"}
    assert "shipmentId" not in {u for u in retail_order} and "amount" not in {u for u in logistics_order}
    retail_customer = {u.rsplit("#", 1)[1] for u in _property_uris(retail["classes"], EX + "Customer")}
    logistics_customer = {u.rsplit("#", 1)[1] for u in _property_uris(logistics["classes"], EX + "Customer")}
    assert retail_customer == {"placed", "tier"}
    assert logistics_customer == {"region"}


@pytest.mark.asyncio
async def test_missing_graph_fails_closed_without_partial_results(env: Any) -> None:
    """5.1: a missing domain graph yields SERVICE_UNAVAILABLE with no partial schema."""
    candidate, base = _pair(env)[:2]
    server = _server(env, subject="bob", namespace_id=R, candidate=candidate, base=base)
    env.transport.drop(RETAIL, "sales")
    result = await _call(server, R)
    assert result["code"] == SERVICE_UNAVAILABLE
    assert "classes" not in result
    raw = result
    assert "SalesOrder" not in str(raw)


@pytest.mark.asyncio
async def test_bob_session_retail_allowed_logistics_denied(env: Any, discovery_counter: dict[str, int]) -> None:
    """5.2: Bob's retail session succeeds; the logistics-bound session denies with zero reads."""
    candidate, base = _pair(env)[:2]
    bob_retail = _server(env, subject="bob", namespace_id=R, candidate=candidate, base=base)
    bob_logistics = _server(env, subject="bob", namespace_id=L, candidate=candidate, base=base)
    allowed = await _call(bob_retail, R)
    assert allowed["state"] == "OK"
    reads_after_allow = len(env.transport.calls)
    denied = await _call(bob_logistics, L)
    assert denied["code"] == "NAMESPACE_UNAVAILABLE"
    assert discovery_counter["count"] == 1  # only the allowed retail request
    assert len(env.transport.calls) == reads_after_allow


@pytest.mark.asyncio
async def test_alice_logistics_analyst_cedar_denial(env: Any) -> None:
    """5.2: Alice's logistics analyst role reaches Cedar and is still denied, zero probes."""
    service, candidate, base = _service(env)
    identity = InMemoryIdentityProvider(env.trust, "alice").resolve()
    decision = service.require(identity, "viewOntology", L)
    assert decision.allowed is False and decision.code == DENIED
    assert decision.resource_roles == [{"role": "data-analyst", "resourceUID": L}]
    assert decision.probe_calls == 0
    assert env.transport.calls == []


@pytest.mark.asyncio
async def test_overlap_revocation_keeps_remaining_grant(env: Any) -> None:
    """5.3: revoking one of two overlapping grants keeps the remaining one authoritative."""
    candidate, base = _pair(env)[:2]
    env.store.delete(GROUP_RETAIL)
    service = AuthorizationService(candidate_dao=candidate, base_dao=base, policy_dao=PolicyDAO())
    identity = InMemoryIdentityProvider(env.trust, "bob").resolve()
    decision = service.require(identity, "viewOntology", R)
    assert decision.allowed and decision.resource_roles == [{"role": "data-steward", "resourceUID": R}]


@pytest.mark.asyncio
async def test_c07_dual_process_revocation(env: Any, discovery_counter: dict[str, int]) -> None:
    """5.3 (C07): with the last grant revoked, two prepared processes deny on their first retry."""
    candidate_a, base_a = _pair(env)[:2]
    candidate_b, base_b = _pair(env)[:2]
    server_a = _server(env, subject="bob", namespace_id=R, candidate=candidate_a, base=base_a)
    server_b = _server(env, subject="bob", namespace_id=R, candidate=candidate_b, base=base_b)
    # Process B is ready (warmed) before the delete, like the POC pre-started watcher.
    warm = await _call(server_b, R)
    assert warm["state"] == "OK"
    discovery_after_warm = discovery_counter["count"]
    reads_after_warm = len(env.transport.calls)
    env.store.delete(GROUP_RETAIL)
    env.store.delete(fixtures.GrantSpec("User", "bob", "data-steward", "Namespace", fixtures.RETAIL_UUID))
    # Immediate first retry: the index still lists the deleted grants; the strong
    # base read rejects them and both processes deny without any graph read.
    first_a = await _call(server_a, R)
    first_b = await _call(server_b, R)
    assert first_a["code"] == "NAMESPACE_UNAVAILABLE"
    assert first_b["code"] == "NAMESPACE_UNAVAILABLE"
    assert base_a.reads >= 1 and base_b.reads >= 1  # both re-read the grant base table
    assert discovery_counter["count"] == discovery_after_warm  # zero new discovery passes
    assert len(env.transport.calls) == reads_after_warm  # and no Fuseki read at all
    # Once the index converges the candidates disappear; the denial persists.
    candidate_a.converged = True
    candidate_b.converged = True
    assert (await _call(server_a, R))["code"] == "NAMESPACE_UNAVAILABLE"
    assert (await _call(server_b, R))["code"] == "NAMESPACE_UNAVAILABLE"
    assert discovery_counter["count"] == discovery_after_warm


@pytest.mark.asyncio
async def test_stale_index_skips_deleted_candidate(env: Any) -> None:
    """5.3: a stale index entry for a deleted grant is re-checked and skipped, never trusted."""
    service, candidate, base = _service(env)
    stale_item = fixtures.build_grant_item(fixtures.GrantSpec("User", "carol", "data-analyst", "Namespace", R))
    env.store.delete(fixtures.GrantSpec("User", "carol", "data-analyst", "Namespace", R))
    candidate.stale_extra.append(stale_item)
    identity = InMemoryIdentityProvider(env.trust, "carol").resolve()
    decision = service.require(identity, "viewOntology", R)
    assert not decision.allowed and decision.code == DENIED
    assert decision.skipped_deleted == 1
    assert decision.base_reads == 1


@pytest.mark.asyncio
async def test_new_grant_becomes_visible_and_converges(env: Any) -> None:
    """5.4: a new grant denied while the index hides it, allowed once visible, inside the deadline."""
    service, candidate, base = _service(env)
    identity = InMemoryIdentityProvider(env.trust, "frank").resolve()
    spec = fixtures.GrantSpec("User", "frank", "data-steward", "Namespace", R)
    first = service.require(identity, "viewOntology", R)
    assert not first.allowed
    started = time.monotonic()
    item = fixtures.build_grant_item(spec)
    env.store.items[(item["PK"], item["SK"])] = item
    candidate.hidden.add((item["PK"], item["SK"]))
    hidden = service.require(identity, "viewOntology", R)
    assert not hidden.allowed
    candidate.hidden.clear()
    stable = service.require(identity, "viewOntology", R)
    elapsed = time.monotonic() - started
    assert stable.allowed and stable.code == "ALLOWED"
    assert elapsed < 0.5


@pytest.mark.asyncio
async def test_disabled_principal_fails_before_grant_read(env: Any, discovery_counter: dict[str, int]) -> None:
    """5.4: a disabled principal is rejected before any grant or graph read."""
    candidate, base = _pair(env)[:2]
    trust = env.trust
    principals = dict(trust.principals)
    alice = principals["alice"]
    principals["alice"] = PrincipalRecord(
        user_id=alice.user_id, email=alice.email, email_verified=alice.email_verified, enabled=False
    )
    disabled = TrustConfig(principals=principals, groups=trust.groups)
    server = _server(env, subject="alice", namespace_id=R, candidate=candidate, base=base)
    server_with_disabled = authorized_stdio.build_server(
        env.state,
        R,
        "reader",
        "pw",
        identity_provider=InMemoryIdentityProvider(disabled, "alice"),
        auth_service=AuthorizationService(candidate_dao=candidate, base_dao=base, policy_dao=PolicyDAO()),
        adapter_factory=lambda slot, domain: JenaGraphAdapter(
            SlotEndpoint("http://127.0.0.1:3031"), domain, transport=env.transport
        ),
    )
    assert (await _call(server_with_disabled, R))["code"] == "NAMESPACE_UNAVAILABLE"
    assert base.reads == 0
    assert discovery_counter["count"] == 0
    assert env.transport.calls == []
    del server  # unused; keeps the warmed candidate construction explicit


@pytest.mark.asyncio
async def test_undeployed_namespace_denies_with_zero_graph_reads(env: Any, discovery_counter: dict[str, int]) -> None:
    """5.4: an allowed principal on a never-deployed domain gets NAMESPACE_UNAVAILABLE, no graph read."""
    candidate, base = _pair(env)[:2]
    server = _server(env, subject="eve", namespace_id=COLD_UUID, candidate=candidate, base=base)
    result = await _call(server, COLD_UUID)
    assert result["code"] == "NAMESPACE_UNAVAILABLE"
    assert discovery_counter["count"] == 1  # LocalControl read once after authorization
    assert env.transport.calls == []


@pytest.mark.asyncio
async def test_service_fault_fails_closed(env: Any, discovery_counter: dict[str, int]) -> None:
    """5.4: an index failure maps to SERVICE_UNAVAILABLE with zero graph reads."""
    candidate, base = _pair(env)[:2]
    candidate.fail = True
    server = _server(env, subject="eve", namespace_id=R, candidate=candidate, base=base)
    result = await _call(server, R)
    assert result["code"] == SERVICE_UNAVAILABLE
    assert discovery_counter["count"] == 0
    assert env.transport.calls == []


@pytest.mark.asyncio
async def test_alice_david_interleaved_contexts(env: Any) -> None:
    """5.4: interleaved Alice/David requests keep identities, groups and roles separate."""
    service, _, _ = _service(env)
    alice = InMemoryIdentityProvider(env.trust, "alice").resolve()
    david = InMemoryIdentityProvider(env.trust, "david").resolve()
    for _ in range(3):
        a = service.require(alice, "viewOntology", R)
        d = service.require(david, "viewOntology", L)
        assert a.allowed and a.resource_roles == [{"role": "namespace-owner", "resourceUID": R}]
        assert d.allowed and d.resource_roles == [{"role": "data-steward", "resourceUID": L}]
    assert service.require(alice, "viewOntology", L).resource_roles == [{"role": "data-analyst", "resourceUID": L}]
    assert service.require(david, "viewOntology", R).allowed is False
