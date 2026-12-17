# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for release loading, candidate verification and the conditional switch.

Covers task 2.7 of openspec/changes/vs01-neo4j-model-discovery: a release's whole
manifest is loaded into an empty isolated candidate slot, the default graph must
stay empty, the named-graph set must equal the manifest's, and every graph must
read back isomorphic to its snapshot. Serialization differences pass; a missing
graph, a residual extra graph, a dropped property, and a merged triple set whose
triples sit in the wrong graph all block the switch.

The tests run against an in-memory fake slot, so no container, network or
credential is involved.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local import (
    CONTROL_DB_NAME,
    FIXTURE_DOMAIN_KEY,
    FIXTURE_NAMESPACE_UUID,
    LocalArtifacts,
    LocalControl,
    UnauthorizedOperatorError,
    UnknownReleaseError,
    initialize_state,
)
from coa_ontology.local.artifacts import ManifestTamperedError
from coa_ontology.local.control import ReleaseGraphRecord
from coa_ontology.local.deploy import (
    DeploymentConflictError,
    DeploymentVerificationError,
    ReleaseDeployer,
    resolve_read_endpoint,
)
from coa_ontology.local.graphs import graph_iri_for, parse_single_graph
from coa_ontology.local.jena import SlotEndpoint, build_jena_adapter

from .vs01_fixtures import (
    CUSTOMER_V1,
    ONTOLOGY_IDS,
    PRODUCT_V1,
    RELEASE_A_REVISIONS,
    RELEASE_B_REVISIONS,
    RELEASE_C_SOURCES,
    SALES_V1,
    SALES_V2,
    SUPPLIER_V1,
)

OPERATOR = "vs01-local"
ADMINS = frozenset({OPERATOR})
DOMAIN = FIXTURE_DOMAIN_KEY
ONTOLOGIES = ONTOLOGY_IDS
REVISIONS_V1 = RELEASE_A_REVISIONS
REVISIONS_B = RELEASE_B_REVISIONS


class FakeSlot:
    """An in-memory slot that keeps named graphs and an empty default graph."""

    def __init__(self) -> None:
        self.graphs: dict[str, str] = {}
        self.default_triples: list[tuple[str, str, str]] = []
        self.sealed = False

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        self.graphs[graph_iri] = turtle

    def get_graph(self, url: str, graph_iri: str) -> str | None:
        return self.graphs.get(graph_iri)

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        return [{"g": iri} for iri in sorted(self.graphs)]

    def ask(self, url: str, query: str) -> bool:
        return bool(self.default_triples)


class DroppingSlot(FakeSlot):
    """A slot that silently loses one graph during loading, as a faulty write would."""

    def __init__(self, *, drop: str) -> None:
        super().__init__()
        self._drop = drop

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        if graph_iri == self._drop:
            return
        super().put_graph(url, graph_iri, turtle)


@pytest.fixture
def state(tmp_path):
    """A state directory with the four sample ontologies registered."""
    state_dir = tmp_path / "state"
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, DOMAIN, operator=OPERATOR)
    artifacts = LocalArtifacts(state_dir)
    control = LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=ADMINS)
    for ontology_id in ONTOLOGIES:
        control.register_ontology(DOMAIN, ontology_id, graph_iri_for(DOMAIN, ontology_id), operator=OPERATOR)
    yield state_dir, artifacts, control
    control.close()


def entries(revisions: dict[str, str]) -> list[ReleaseGraphRecord]:
    return [
        ReleaseGraphRecord(
            domain_key=DOMAIN,
            release="",
            ontology_id=ontology_id,
            graph_iri=graph_iri_for(DOMAIN, ontology_id),
            revision=revisions[ontology_id],
        )
        for ontology_id in ONTOLOGIES
    ]


def _digest(artifacts: LocalArtifacts, release: str) -> str:
    digest = artifacts.manifest_sha256(DOMAIN, release)
    assert digest is not None
    return digest


def seed_release_a(artifacts: LocalArtifacts, control: LocalControl) -> None:
    sources = {"customer": CUSTOMER_V1, "sales": SALES_V1, "product": PRODUCT_V1, "supplier": SUPPLIER_V1}
    for ontology_id, turtle in sources.items():
        artifacts.save_revision(DOMAIN, ontology_id, "v1", {"ontology.ttl": turtle})
    artifacts.write_release(DOMAIN, "A", [_entry(e) for e in entries(REVISIONS_V1)])
    control.register_release(DOMAIN, "A", _digest(artifacts, "A"), operator=OPERATOR, graphs=entries(REVISIONS_V1))


def _entry(record: ReleaseGraphRecord):
    from coa_ontology.local.artifacts import GraphEntry

    return GraphEntry(ontology_id=record.ontology_id, graph_iri=record.graph_iri, revision=record.revision)


def seed_release_b(artifacts: LocalArtifacts, control: LocalControl) -> None:
    artifacts.save_revision(DOMAIN, "sales", "v2", {"ontology.ttl": SALES_V2})
    artifacts.write_release(DOMAIN, "B", [_entry(e) for e in entries(REVISIONS_B)])
    control.register_release(DOMAIN, "B", _digest(artifacts, "B"), operator=OPERATOR, graphs=entries(REVISIONS_B))


def adapter_for(slot: FakeSlot):
    return build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=slot)


# ── loading the whole manifest ───────────────────────────────────────────────


def test_load_puts_every_graph_of_the_manifest(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()

    loaded = ReleaseDeployer(control, artifacts).load_release(DOMAIN, "A", adapter_for(slot))

    assert set(loaded) == {graph_iri_for(DOMAIN, oid) for oid in ONTOLOGIES}
    assert sorted(slot.graphs) == sorted(loaded)


def test_load_includes_the_graphs_a_new_release_did_not_change(state):
    """Design step 3: the candidate must hold the complete release on its own."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    slot = FakeSlot()

    ReleaseDeployer(control, artifacts).load_release(DOMAIN, "B", adapter_for(slot))

    assert len(slot.graphs) == 4
    # The unchanged graphs carry the same content they had in A.
    assert slot.graphs[graph_iri_for(DOMAIN, "customer")] == CUSTOMER_V1
    assert slot.graphs[graph_iri_for(DOMAIN, "sales")] == SALES_V2


def test_load_refuses_a_tampered_release(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    path = artifacts._root / DOMAIN / "definitions" / "sales" / "v1" / "ontology.ttl"
    path.write_text("tampered", encoding="utf-8")
    slot = FakeSlot()

    with pytest.raises(ManifestTamperedError):
        ReleaseDeployer(control, artifacts).load_release(DOMAIN, "A", adapter_for(slot))

    assert slot.graphs == {}


# ── verification passes for a faithful candidate ─────────────────────────────


def test_a_faithful_candidate_verifies(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert report.passed
    assert report.failures == []
    assert report.default_graph_empty is True
    assert all(report.isomorphic.values())


def test_serialization_differences_still_pass(state):
    """Spec: 仅改变 Turtle 序列化顺序可通过."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))

    # Re-serialize one graph so the byte order differs but the triples do not.
    original = parse_single_graph(slot.graphs[graph_iri_for(DOMAIN, "sales")])
    slot.graphs[graph_iri_for(DOMAIN, "sales")] = original.serialize(format="turtle")

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert report.passed
    assert report.isomorphic[graph_iri_for(DOMAIN, "sales")] is True


# ── verification failures block the switch ───────────────────────────────────


def test_a_missing_graph_blocks_the_switch(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))
    del slot.graphs[graph_iri_for(DOMAIN, "supplier")]

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert not report.passed
    assert any("supplier" in f and "missing" in f for f in report.failures)


def test_a_residual_extra_graph_blocks_the_switch(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))
    slot.graphs["https://coa.local/retail/leftover"] = CUSTOMER_V1

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert not report.passed
    assert any("leftover" in f and "not in the manifest" in f for f in report.failures)


def test_a_dropped_property_blocks_the_switch(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))
    # Same graph, one property fewer.
    status_block = (
        "ex:status a owl:DatatypeProperty ;\n"
        '    rdfs:label "status"@en ;\n'
        "    rdfs:domain ex:Order ;\n"
        "    rdfs:range xsd:string .\n"
    )
    slot.graphs[graph_iri_for(DOMAIN, "sales")] = SALES_V1.replace(status_block, "")

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert not report.passed
    assert report.isomorphic[graph_iri_for(DOMAIN, "sales")] is False


def test_triples_in_the_wrong_graph_block_the_switch(state):
    """Spec: 合并内容相同但三元组放错图均阻止切换.

    Moving one relationship declaration from the customer graph into the sales
    graph leaves the union of all graphs identical, so only a per-graph check
    can catch it.
    """
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))

    placed = (
        "ex:placed a owl:ObjectProperty ;\n"
        '    rdfs:label "placed"@en ;\n'
        "    rdfs:domain ex:Customer ;\n"
        "    rdfs:range ex:Order .\n"
    )
    customer_iri = graph_iri_for(DOMAIN, "customer")
    sales_iri = graph_iri_for(DOMAIN, "sales")
    slot.graphs[customer_iri] = slot.graphs[customer_iri].replace(placed, "")
    slot.graphs[sales_iri] = slot.graphs[sales_iri] + "\n" + placed

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert not report.passed
    assert report.isomorphic[customer_iri] is False
    assert report.isomorphic[sales_iri] is False
    # Both graphs are reported, so the operator can locate the move.
    assert sum(1 for f in report.failures if "does not read back isomorphic" in f) == 2


def test_a_non_empty_default_graph_blocks_the_switch(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))
    slot.default_triples.append(("s", "p", "o"))

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert not report.passed
    assert report.default_graph_empty is False
    assert any("default graph" in f for f in report.failures)


def test_every_failure_is_collected(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    deployer = ReleaseDeployer(control, artifacts)
    deployer.load_release(DOMAIN, "A", adapter_for(slot))
    del slot.graphs[graph_iri_for(DOMAIN, "supplier")]
    slot.graphs["https://coa.local/retail/leftover"] = CUSTOMER_V1
    slot.default_triples.append(("s", "p", "o"))

    report = deployer.verify_candidate(DOMAIN, "A", adapter_for(slot))

    assert len(report.failures) >= 3


# ── the switch ───────────────────────────────────────────────────────────────


def test_deploy_switches_the_pointer_after_verification(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()

    result = ReleaseDeployer(control, artifacts).deploy(
        DOMAIN,
        "A",
        adapter_for(slot),
        operator=OPERATOR,
        dataset="tdb-b",
        read_endpoint=resolve_read_endpoint("http://127.0.0.1:3032"),
        expected_seq=0,
    )

    assert result.release == "A"
    assert result.update_seq == 1
    assert result.dataset == "tdb-b"
    assert control.active(DOMAIN).active_release == "A"


def test_a_failed_verification_leaves_the_pointer_untouched(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)

    # A is deployed first.
    deployer.deploy(
        DOMAIN, "A", adapter_for(FakeSlot()), operator=OPERATOR, dataset="tdb-a", read_endpoint="x", expected_seq=0
    )
    before = control.active(DOMAIN)

    # B's candidate drops one graph while loading, so verification must fail.
    slot = DroppingSlot(drop=graph_iri_for(DOMAIN, "product"))

    with pytest.raises(DeploymentVerificationError):
        deployer.deploy(
            DOMAIN,
            "B",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-b",
            read_endpoint="y",
            expected_seq=before.update_seq,
        )

    after = control.active(DOMAIN)
    assert after == before
    assert after.active_release == "A"
    assert len(control.deployment_history(DOMAIN)) == 1


def test_a_stale_sequence_leaves_the_previous_deployment_in_place(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)

    deployer.deploy(
        DOMAIN, "A", adapter_for(FakeSlot()), operator=OPERATOR, dataset="tdb-a", read_endpoint="x", expected_seq=0
    )

    with pytest.raises(DeploymentConflictError):
        deployer.deploy(
            DOMAIN,
            "B",
            adapter_for(FakeSlot()),
            operator=OPERATOR,
            dataset="tdb-b",
            read_endpoint="y",
            expected_seq=0,  # stale: the pointer is already at 1
        )

    assert control.active(DOMAIN).active_release == "A"
    assert control.active(DOMAIN).update_seq == 1
    assert len(control.deployment_history(DOMAIN)) == 1


def test_an_unregistered_release_cannot_be_deployed(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()

    with pytest.raises(UnknownReleaseError):
        ReleaseDeployer(control, artifacts).deploy(
            DOMAIN,
            "C",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-b",
            read_endpoint="x",
            expected_seq=0,
        )

    assert control.active(DOMAIN).active_release is None
    # The refusal happens before the first write, so the slot stays untouched.
    assert slot.graphs == {}


def test_deploy_records_the_dataset_and_read_endpoint(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)

    ReleaseDeployer(control, artifacts).deploy(
        DOMAIN,
        "A",
        adapter_for(FakeSlot()),
        operator=OPERATOR,
        dataset="tdb-b",
        read_endpoint="http://127.0.0.1:3032/coa/query",
        expected_seq=0,
    )

    current = control.current_deployment(DOMAIN)
    assert current.dataset == "tdb-b"
    assert current.read_endpoint == "http://127.0.0.1:3032/coa/query"


def test_an_unauthorized_operator_cannot_deploy(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()

    with pytest.raises(UnauthorizedOperatorError):
        ReleaseDeployer(control, artifacts).deploy(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator="intruder",
            dataset="tdb-b",
            read_endpoint="x",
            expected_seq=0,
        )

    assert control.active(DOMAIN).active_release is None
    # An unauthorized operator is refused before the first write.
    assert slot.graphs == {}


def test_deploying_b_after_a_advances_the_sequence(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)

    deployer.deploy(
        DOMAIN, "A", adapter_for(FakeSlot()), operator=OPERATOR, dataset="tdb-a", read_endpoint="x", expected_seq=0
    )
    result = deployer.deploy(
        DOMAIN, "B", adapter_for(FakeSlot()), operator=OPERATOR, dataset="tdb-b", read_endpoint="y", expected_seq=1
    )

    assert result.update_seq == 2
    assert control.active(DOMAIN).active_release == "B"
    assert [h.release for h in control.deployment_history(DOMAIN)] == ["A", "B"]


def test_a_second_deploy_into_the_same_slot_still_verifies(state):
    """A slot that already holds a release must be replaced, not appended to."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    slot = FakeSlot()

    deployer.deploy(
        DOMAIN, "A", adapter_for(slot), operator=OPERATOR, dataset="tdb-b", read_endpoint="x", expected_seq=0
    )
    # Reusing the slot: B's load must fully replace A's graphs.
    result = deployer.deploy(
        DOMAIN, "B", adapter_for(slot), operator=OPERATOR, dataset="tdb-b", read_endpoint="x", expected_seq=1
    )

    assert result.release == "B"
    assert len(slot.graphs) == 4
    assert slot.graphs[graph_iri_for(DOMAIN, "sales")] == SALES_V2


def test_resolve_read_endpoint_builds_the_query_url():
    assert resolve_read_endpoint("http://127.0.0.1:3031") == "http://127.0.0.1:3031/coa/query"
    assert resolve_read_endpoint("http://127.0.0.1:3031/") == "http://127.0.0.1:3031/coa/query"


def test_the_invalid_candidate_c_is_refused_before_it_can_be_published(state):
    """C removes ex:Order while ex:placed still points at it.

    The guard is release-time term validation, not the artifact store: a release
    whose terms do not resolve must never be written, so it can never be loaded
    into a slot.
    """
    from coa_ontology.local.terms import TermValidationError, collect_terms, validate_release_terms

    _, _, _ = state
    collected = [
        collect_terms(ontology_id, graph_iri_for(DOMAIN, ontology_id), parse_single_graph(turtle))
        for ontology_id, turtle in RELEASE_C_SOURCES.items()
    ]

    with pytest.raises(TermValidationError):
        validate_release_terms(collected)
