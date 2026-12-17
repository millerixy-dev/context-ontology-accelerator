# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for release-graph registration and deployment identity in the control store.

Covers task 2.3 of openspec/changes/vs01-neo4j-model-discovery: the control library
records each release's named-graph entries (ontology ID, graph IRI, revision), the
deployment history with its dataset identity and read-only endpoint reference, the
effective version and the update sequence. Two registered domains keep their
directories and graph IRIs apart, a restart reads everything back, publishing does
not switch the pointer, and a stale conditional update never overwrites the current
record.

Everything runs offline against a temporary state directory: no network, no login,
no cloud authorization.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local import (
    CONTROL_DB_NAME,
    FIXTURE_ALT_DOMAIN_KEY,
    FIXTURE_ALT_NAMESPACE_UUID,
    FIXTURE_DOMAIN_KEY,
    FIXTURE_NAMESPACE_UUID,
    ControlConflictError,
    LocalControl,
    UnauthorizedOperatorError,
    UnknownNamespaceError,
    initialize_state,
)
from coa_ontology.local.control import (
    DeploymentRecord,
    ReleaseGraphRecord,
    UnknownOntologyError,
    UnknownReleaseError,
    validate_revision_name,
)
from coa_ontology.local.graphs import graph_iri_for

OPERATOR = "vs01-local"
ADMINS = frozenset({OPERATOR})
RETAIL = FIXTURE_DOMAIN_KEY
LOGISTICS = FIXTURE_ALT_DOMAIN_KEY
ONTOLOGIES = ("customer", "sales", "product", "supplier")


@pytest.fixture
def state_dir(tmp_path):
    """A state directory outside the source tree, as the design requires."""
    return tmp_path / "state"


def open_control(state_dir, *, admins=ADMINS):
    return LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=admins)


def register_domain_ontologies(control: LocalControl, domain_key: str, revisions: dict[str, str]):
    """Register the four sample ontologies of one domain and return their graph entries."""
    for ontology_id in ONTOLOGIES:
        control.register_ontology(domain_key, ontology_id, graph_iri_for(domain_key, ontology_id), operator=OPERATOR)
    return [
        ReleaseGraphRecord(
            domain_key=domain_key,
            release="",
            ontology_id=ontology_id,
            graph_iri=graph_iri_for(domain_key, ontology_id),
            revision=revisions[ontology_id],
        )
        for ontology_id in ONTOLOGIES
    ]


def entries(domain_key: str, release: str, revisions: dict[str, str]) -> list[ReleaseGraphRecord]:
    return [
        ReleaseGraphRecord(
            domain_key=domain_key,
            release=release,
            ontology_id=ontology_id,
            graph_iri=graph_iri_for(domain_key, ontology_id),
            revision=revisions[ontology_id],
        )
        for ontology_id in ONTOLOGIES
    ]


RELEASE_A = {"customer": "v1", "sales": "v1", "product": "v1", "supplier": "v1"}
RELEASE_B = {"customer": "v1", "sales": "v2", "product": "v1", "supplier": "v1"}


# ── graph entries are registered with the release ────────────────────────────


def test_release_registers_its_graph_entries(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        recorded = control.release_graphs(RETAIL, "A")

    assert [g.ontology_id for g in recorded] == sorted(ONTOLOGIES)
    assert [g.revision for g in recorded] == ["v1", "v1", "v1", "v1"]
    assert [g.graph_iri for g in recorded] == [graph_iri_for(RETAIL, oid) for oid in sorted(ONTOLOGIES)]


def test_release_b_records_only_the_sales_revision_change(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))

        a = {g.ontology_id: g.revision for g in control.release_graphs(RETAIL, "A")}
        b = {g.ontology_id: g.revision for g in control.release_graphs(RETAIL, "B")}

    assert a == RELEASE_A
    assert b == RELEASE_B
    assert a["sales"] == "v1"
    assert b["sales"] == "v2"


def test_graph_iri_stays_stable_across_revisions(state_dir):
    """Design: the graph IRI carries no version, so a new revision keeps the name."""
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))

        a = {g.ontology_id: g.graph_iri for g in control.release_graphs(RETAIL, "A")}
        b = {g.ontology_id: g.graph_iri for g in control.release_graphs(RETAIL, "B")}

    assert a == b


def test_release_entry_for_an_unregistered_ontology_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_ontology(RETAIL, "sales", graph_iri_for(RETAIL, "sales"), operator=OPERATOR)

        with pytest.raises(UnknownOntologyError):
            control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        # The failed registration left nothing behind.
        assert control.release_digest(RETAIL, "A") is None


def test_release_entry_may_not_rebind_a_graph_iri(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        tampered = entries(RETAIL, "A", RELEASE_A)
        tampered[1] = ReleaseGraphRecord(
            domain_key=RETAIL,
            release="A",
            ontology_id="sales",
            graph_iri="https://coa.local/retail/sales-v2",
            revision="v1",
        )

        with pytest.raises(UnknownOntologyError):
            control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=tampered)

        assert control.release_digest(RETAIL, "A") is None


def test_two_ontologies_may_not_share_a_graph_inside_one_release(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        colliding = entries(RETAIL, "A", RELEASE_A)
        colliding[2] = ReleaseGraphRecord(
            domain_key=RETAIL,
            release="A",
            ontology_id="product",
            graph_iri=graph_iri_for(RETAIL, "sales"),
            revision="v1",
        )

        # The product ontology is registered with its own IRI, so this is a rebind.
        with pytest.raises(UnknownOntologyError):
            control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=colliding)


@pytest.mark.parametrize("bad", ["v", "1", "v1.2", "latest", "v-1", ""])
def test_illegal_revision_in_an_entry_is_rejected(state_dir, bad):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        bad_entries = entries(RETAIL, "A", RELEASE_A)
        bad_entries[1] = ReleaseGraphRecord(
            domain_key=RETAIL,
            release="A",
            ontology_id="sales",
            graph_iri=graph_iri_for(RETAIL, "sales"),
            revision=bad,
        )

        with pytest.raises(ValueError):
            control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=bad_entries)


def test_validate_revision_name_accepts_the_fixture_forms():
    for good in ("v1", "v2", "v10", "v999"):
        validate_revision_name(good)


def test_re_registering_the_same_release_is_idempotent(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        assert control.releases(RETAIL) == ["A"]
        assert len(control.release_graphs(RETAIL, "A")) == 4


def test_re_registering_with_a_different_manifest_is_a_conflict(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        with pytest.raises(ControlConflictError):
            control.register_release(RETAIL, "A", "c" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        assert control.release_digest(RETAIL, "A") == "a" * 64


def test_re_registering_with_different_graph_entries_is_a_conflict(state_dir):
    """Same digest, different graph set: a release's shape may not change."""
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        with pytest.raises(ControlConflictError):
            control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_B))

        assert {g.revision for g in control.release_graphs(RETAIL, "A")} == {"v1"}


def test_release_graphs_for_an_unregistered_release_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control, pytest.raises(UnknownReleaseError):
        control.release_graphs(RETAIL, "A")


def test_release_for_an_unregistered_domain_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control, pytest.raises(UnknownNamespaceError):
        control.register_release("unregistered", "A", "a" * 64, operator=OPERATOR)


def test_unauthorized_operator_cannot_register_a_release(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)

        with pytest.raises(UnauthorizedOperatorError):
            control.register_release(RETAIL, "A", "a" * 64, operator="intruder", graphs=entries(RETAIL, "A", RELEASE_A))

        assert control.release_digest(RETAIL, "A") is None


# ── two domains stay isolated ────────────────────────────────────────────────


def test_two_domains_keep_separate_graph_iris_and_releases(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, LOGISTICS, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        register_domain_ontologies(control, LOGISTICS, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(LOGISTICS, "A", "d" * 64, operator=OPERATOR, graphs=entries(LOGISTICS, "A", RELEASE_A))

        retail = control.release_graphs(RETAIL, "A")
        logistics = control.release_graphs(LOGISTICS, "A")

    assert all(g.graph_iri.startswith("https://coa.local/retail/") for g in retail)
    assert all(g.graph_iri.startswith("https://coa.local/logistics/") for g in logistics)
    assert control_digest_isolated(state_dir)


def control_digest_isolated(state_dir) -> bool:
    """The same release name in two domains keeps two independent digests."""
    with open_control(state_dir) as control:
        return control.release_digest(RETAIL, "A") != control.release_digest(LOGISTICS, "A")


def test_the_same_ontology_id_in_two_domains_maps_to_two_graphs(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, LOGISTICS, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        register_domain_ontologies(control, LOGISTICS, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(LOGISTICS, "A", "d" * 64, operator=OPERATOR, graphs=entries(LOGISTICS, "A", RELEASE_A))

        retail_sales = next(g for g in control.release_graphs(RETAIL, "A") if g.ontology_id == "sales")
        logistics_sales = next(g for g in control.release_graphs(LOGISTICS, "A") if g.ontology_id == "sales")

    assert retail_sales.graph_iri == "https://coa.local/retail/sales"
    assert logistics_sales.graph_iri == "https://coa.local/logistics/sales"


def test_switching_one_domain_leaves_the_other_untouched(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, LOGISTICS, operator=OPERATOR)

    with open_control(state_dir) as control:
        for domain in (RETAIL, LOGISTICS):
            register_domain_ontologies(control, domain, RELEASE_A)
            control.register_release(domain, "A", "a" * 64, operator=OPERATOR, graphs=entries(domain, "A", RELEASE_A))
            control.register_release(domain, "B", "b" * 64, operator=OPERATOR, graphs=entries(domain, "B", RELEASE_B))

        control.set_active(RETAIL, "B", expected_seq=0, operator=OPERATOR)

        retail = control.active(RETAIL)
        logistics = control.active(LOGISTICS)

    assert retail.active_release == "B"
    assert retail.update_seq == 1
    assert logistics.active_release is None
    assert logistics.update_seq == 0


# ── publishing does not switch the pointer ───────────────────────────────────


def test_publishing_b_leaves_a_active(state_dir):
    """Spec: 发布本身不得改变在线版本."""
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR)
        before = control.active(RETAIL)

        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))
        after = control.active(RETAIL)

    assert after == before
    assert after.active_release == "A"
    assert after.update_seq == 1
    assert control_release_count(state_dir) == 2


def control_release_count(state_dir) -> int:
    with open_control(state_dir) as control:
        return len(control.releases(RETAIL))


def test_an_unregistered_release_cannot_become_active(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        with pytest.raises(ControlConflictError):
            control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR)

        pointer = control.active(RETAIL)

    assert pointer.active_release is None
    assert pointer.update_seq == 0


# ── deployment identity and history ──────────────────────────────────────────


def test_deployment_records_dataset_and_read_endpoint(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.set_active(
            RETAIL,
            "A",
            expected_seq=0,
            operator=OPERATOR,
            dataset="tdb-a",
            read_endpoint="http://127.0.0.1:3031/coa/query",
        )

        current = control.current_deployment(RETAIL)

    assert isinstance(current, DeploymentRecord)
    assert current.release == "A"
    assert current.update_seq == 1
    assert current.dataset == "tdb-a"
    assert current.read_endpoint == "http://127.0.0.1:3031/coa/query"


def test_deployment_history_keeps_every_switch(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))

        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")
        control.set_active(RETAIL, "B", expected_seq=1, operator=OPERATOR, dataset="tdb-b")
        control.set_active(RETAIL, "A", expected_seq=2, operator=OPERATOR, dataset="tdb-a")

        history = control.deployment_history(RETAIL)

    assert [(h.release, h.update_seq, h.dataset) for h in history] == [
        ("A", 1, "tdb-a"),
        ("B", 2, "tdb-b"),
        ("A", 3, "tdb-a"),
    ]


def test_current_deployment_is_none_before_the_first_deploy(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        assert control.current_deployment(RETAIL) is None
        assert control.deployment_history(RETAIL) == []


def test_current_deployment_follows_the_pointer(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")
        control.set_active(RETAIL, "B", expected_seq=1, operator=OPERATOR, dataset="tdb-b")

        current = control.current_deployment(RETAIL)

    assert current.release == "B"
    assert current.dataset == "tdb-b"
    assert current.update_seq == 2


# ── conditional updates never overwrite the current record ───────────────────


def test_stale_conditional_switch_keeps_the_current_record(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")

        with pytest.raises(ControlConflictError):
            control.set_active(RETAIL, "B", expected_seq=0, operator=OPERATOR, dataset="tdb-b")

        pointer = control.active(RETAIL)
        current = control.current_deployment(RETAIL)
        history = control.deployment_history(RETAIL)

    assert pointer.active_release == "A"
    assert pointer.update_seq == 1
    assert current.dataset == "tdb-a"
    # The failed switch appended no history row.
    assert len(history) == 1


def test_a_failed_switch_does_not_advance_the_sequence(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR)

        for stale in (0, 5, 99):
            with pytest.raises(ControlConflictError):
                control.set_active(RETAIL, "B", expected_seq=stale, operator=OPERATOR)

        assert control.active(RETAIL).update_seq == 1


def test_two_operators_racing_on_the_same_sequence(state_dir):
    """The second writer sees a stale sequence and leaves the first one's record intact."""
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))

        first = control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")
        with pytest.raises(ControlConflictError):
            control.set_active(RETAIL, "B", expected_seq=0, operator=OPERATOR, dataset="tdb-b")

        assert first == 1
        assert control.current_deployment(RETAIL).dataset == "tdb-a"


def test_unauthorized_operator_cannot_switch_the_pointer(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))

        with pytest.raises(UnauthorizedOperatorError):
            control.set_active(RETAIL, "A", expected_seq=0, operator="intruder")

        assert control.active(RETAIL).active_release is None


# ── restart reads everything back ────────────────────────────────────────────


def test_restart_reads_graph_entries_and_history_back(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)

    with open_control(state_dir) as control:
        register_domain_ontologies(control, RETAIL, RELEASE_A)
        control.register_release(RETAIL, "A", "a" * 64, operator=OPERATOR, graphs=entries(RETAIL, "A", RELEASE_A))
        control.register_release(RETAIL, "B", "b" * 64, operator=OPERATOR, graphs=entries(RETAIL, "B", RELEASE_B))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")
        control.set_active(RETAIL, "B", expected_seq=1, operator=OPERATOR, dataset="tdb-b")

    # A fresh connection is what a restarted process sees.
    with open_control(state_dir) as control:
        record = control.resolve_namespace(FIXTURE_NAMESPACE_UUID)
        pointer = control.active(RETAIL)
        graphs_b = control.release_graphs(RETAIL, "B")
        history = control.deployment_history(RETAIL)
        current = control.current_deployment(RETAIL)

    assert record.domain_key == RETAIL
    assert pointer.active_release == "B"
    assert pointer.update_seq == 2
    assert next(g for g in graphs_b if g.ontology_id == "sales").revision == "v2"
    assert [(h.release, h.dataset) for h in history] == [("A", "tdb-a"), ("B", "tdb-b")]
    assert current.dataset == "tdb-b"


def test_restart_preserves_the_domain_isolation(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, LOGISTICS, operator=OPERATOR)

    with open_control(state_dir) as control:
        for domain in (RETAIL, LOGISTICS):
            register_domain_ontologies(control, domain, RELEASE_A)
            digest = f"{domain[0]}" * 64
            control.register_release(domain, "A", digest, operator=OPERATOR, graphs=entries(domain, "A", RELEASE_A))
        control.set_active(RETAIL, "A", expected_seq=0, operator=OPERATOR, dataset="tdb-a")

    with open_control(state_dir) as control:
        retail = control.active(RETAIL)
        logistics = control.active(LOGISTICS)
        retail_graphs = control.release_graphs(RETAIL, "A")
        logistics_graphs = control.release_graphs(LOGISTICS, "A")

    assert retail.active_release == "A"
    assert logistics.active_release is None
    assert all("retail" in g.graph_iri for g in retail_graphs)
    assert all("logistics" in g.graph_iri for g in logistics_graphs)


# ── an older control file migrates in place ──────────────────────────────────


def test_an_older_control_file_gains_the_new_columns(state_dir):
    """A state directory written before task 2.3 keeps its rows and gains the columns."""
    import sqlite3

    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, RETAIL, operator=OPERATOR)
    db_path = state_dir / CONTROL_DB_NAME

    # Recreate the pre-2.3 deployments table without dataset / read_endpoint.
    with sqlite3.connect(str(db_path)) as db:
        db.execute("DROP TABLE deployments")
        db.execute(
            "CREATE TABLE deployments ("
            "domain_key TEXT NOT NULL, release TEXT NOT NULL, update_seq INTEGER NOT NULL, "
            "deployed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')))"
        )
        db.commit()

    with open_control(state_dir) as control:
        columns = {row["name"] for row in control._db.execute("PRAGMA table_info(deployments)").fetchall()}

    assert {"dataset", "read_endpoint"} <= columns
