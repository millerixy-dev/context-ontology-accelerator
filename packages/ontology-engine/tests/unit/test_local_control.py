# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local control library and the controlled initialization step.

Covers task 1.6 of openspec/changes/vs01-neo4j-model-discovery: the public UUID ↔
local domain-key pair is one-to-one, initialization is controlled and idempotent,
conflicts fail without touching existing records, and a restart reads the same
registration back.

Everything runs offline against a temporary state directory: no network, no login,
no cloud authorization.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_model_runtime.control import ReleaseGraphRecord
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
    initialize_fixture_state,
    initialize_state,
    validate_public_uuid,
)

OPERATOR = "vs01-local"
ADMINS = frozenset({OPERATOR})


@pytest.fixture
def state_dir(tmp_path):
    """A state directory outside the source tree, as the design requires."""
    return tmp_path / "state"


def open_control(state_dir, *, admins=ADMINS):
    return LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=admins)


# ── initialization registers the pair ────────────────────────────────────────


def test_initialize_registers_the_pair(state_dir):
    result = initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    assert result.namespace.uuid == FIXTURE_NAMESPACE_UUID
    assert result.namespace.domain_key == FIXTURE_DOMAIN_KEY
    assert result.created is True
    assert result.already_registered is False
    assert result.control_path == state_dir / CONTROL_DB_NAME
    assert result.ontologies_dir == state_dir / "ontologies" / FIXTURE_DOMAIN_KEY
    assert result.control_path.exists()


def test_initialize_fixture_uses_the_fixed_offline_pair(state_dir):
    result = initialize_fixture_state(state_dir, operator=OPERATOR)

    assert result.namespace.uuid == FIXTURE_NAMESPACE_UUID
    assert result.namespace.domain_key == FIXTURE_DOMAIN_KEY


# ── repeated registration is idempotent ──────────────────────────────────────


def test_repeated_initialization_keeps_the_original_record(state_dir):
    first = initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
    second = initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    assert second.already_registered is True
    assert second.created is False
    assert second.namespace == first.namespace


def test_repeated_registration_does_not_duplicate_rows(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_namespace(FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
        control.register_namespace(FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
        rows = control._db.execute("SELECT COUNT(*) AS n FROM namespaces").fetchone()

    assert rows["n"] == 1


# ── conflicts in either direction fail and change nothing ────────────────────


def test_same_uuid_with_another_domain_key_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with pytest.raises(ControlConflictError):
        initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, "logistics", operator=OPERATOR)

    with open_control(state_dir) as control:
        assert control.resolve_namespace(FIXTURE_NAMESPACE_UUID).domain_key == FIXTURE_DOMAIN_KEY


def test_another_uuid_with_the_taken_domain_key_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with pytest.raises(ControlConflictError):
        initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        assert control.resolve_namespace(FIXTURE_NAMESPACE_UUID).domain_key == FIXTURE_DOMAIN_KEY
        assert control.resolve_namespace(FIXTURE_ALT_NAMESPACE_UUID) is None


def test_conflict_leaves_the_deployment_pointer_untouched(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_release(FIXTURE_DOMAIN_KEY, "A", "a" * 64, operator=OPERATOR)
        control.set_active(FIXTURE_DOMAIN_KEY, "A", expected_seq=0, operator=OPERATOR)
        before = control.active(FIXTURE_DOMAIN_KEY)

        with pytest.raises(ControlConflictError):
            control.register_namespace(FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

        after = control.active(FIXTURE_DOMAIN_KEY)

    assert after == before
    assert after.active_release == "A"


# ── illegal path segments are refused before anything is created ─────────────


@pytest.mark.parametrize("bad_key", [".", "..", "a/b", "../escape", "a\\b", "", "retail/../other"])
def test_illegal_domain_key_is_rejected(state_dir, bad_key):
    with pytest.raises(ValueError):
        initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, bad_key, operator=OPERATOR)

    # Nothing may be left behind by a rejected initialization.
    assert not (state_dir / CONTROL_DB_NAME).exists()


@pytest.mark.parametrize(
    "bad_uuid",
    [
        "not-a-uuid",
        "7D3C5B10-6B94-4A3D-8B6F-1B6BE970D2B1",  # uppercase is not the Smithy Uuid shape
        "7d3c5b10-6b94-1a3d-8b6f-1b6be970d2b1",  # version 1, not v4
        "7d3c5b10-6b94-4a3d-1b6f-1b6be970d2b1",  # variant nibble outside 8/9/a/b
        "",
    ],
)
def test_malformed_uuid_is_rejected(state_dir, bad_uuid):
    with pytest.raises(ValueError):
        initialize_state(state_dir, bad_uuid, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    assert not (state_dir / CONTROL_DB_NAME).exists()


def test_validate_public_uuid_accepts_the_fixture():
    validate_public_uuid(FIXTURE_NAMESPACE_UUID)
    validate_public_uuid(FIXTURE_ALT_NAMESPACE_UUID)


# ── cross-domain isolation ───────────────────────────────────────────────────


def test_two_domains_stay_independent(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_ontology(FIXTURE_DOMAIN_KEY, "sales", "https://coa.local/retail/sales", operator=OPERATOR)
        control.register_ontology(
            FIXTURE_ALT_DOMAIN_KEY, "sales", "https://coa.local/logistics/sales", operator=OPERATOR
        )

        retail = control.ontologies(FIXTURE_DOMAIN_KEY)
        logistics = control.ontologies(FIXTURE_ALT_DOMAIN_KEY)

    assert [o.graph_iri for o in retail] == ["https://coa.local/retail/sales"]
    assert [o.graph_iri for o in logistics] == ["https://coa.local/logistics/sales"]


def test_the_same_graph_iri_may_exist_in_two_domains(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator=OPERATOR)
    shared = "https://coa.local/shared/sales"

    with open_control(state_dir) as control:
        control.register_ontology(FIXTURE_DOMAIN_KEY, "sales", shared, operator=OPERATOR)
        control.register_ontology(FIXTURE_ALT_DOMAIN_KEY, "sales", shared, operator=OPERATOR)

        assert control.ontologies(FIXTURE_DOMAIN_KEY)[0].graph_iri == shared
        assert control.ontologies(FIXTURE_ALT_DOMAIN_KEY)[0].graph_iri == shared


def test_release_entry_accepts_urn_ontology_id(state_dir):
    """A URN is a business ontology ID, not a namespace/domain key."""
    ontology_id = "urn:sales:order:live"
    graph_iri = "https://coa.local/graphs/urn%3Asales%3Aorder%3Alive"
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)
    with open_control(state_dir) as control:
        control.register_ontology(FIXTURE_DOMAIN_KEY, ontology_id, graph_iri, operator=OPERATOR)
        control.register_release(
            FIXTURE_DOMAIN_KEY,
            "r-urn",
            "a" * 64,
            operator=OPERATOR,
            graphs=[
                ReleaseGraphRecord(
                    domain_key=FIXTURE_DOMAIN_KEY,
                    release="r-urn",
                    ontology_id=ontology_id,
                    graph_iri=graph_iri,
                    revision="v1",
                )
            ],
        )
        assert [entry.ontology_id for entry in control.release_graphs(FIXTURE_DOMAIN_KEY, "r-urn")] == [ontology_id]


def test_ontology_for_an_unregistered_domain_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control, pytest.raises(UnknownNamespaceError):
        control.register_ontology("unregistered", "sales", "https://coa.local/x/sales", operator=OPERATOR)


def test_graph_iri_conflict_inside_one_domain_is_rejected(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_ontology(FIXTURE_DOMAIN_KEY, "sales", "https://coa.local/retail/sales", operator=OPERATOR)

        with pytest.raises(ControlConflictError):
            control.register_ontology(FIXTURE_DOMAIN_KEY, "orders", "https://coa.local/retail/sales", operator=OPERATOR)

        assert [o.ontology_id for o in control.ontologies(FIXTURE_DOMAIN_KEY)] == ["sales"]


# ── restart reads the registration back ──────────────────────────────────────


def test_registration_survives_a_restart(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_ontology(FIXTURE_DOMAIN_KEY, "sales", "https://coa.local/retail/sales", operator=OPERATOR)
        control.register_release(FIXTURE_DOMAIN_KEY, "A", "a" * 64, operator=OPERATOR)
        control.set_active(FIXTURE_DOMAIN_KEY, "A", expected_seq=0, operator=OPERATOR)

    # A fresh connection is what a restarted process sees.
    with open_control(state_dir) as control:
        record = control.resolve_namespace(FIXTURE_NAMESPACE_UUID)
        pointer = control.active(FIXTURE_DOMAIN_KEY)
        ontologies = control.ontologies(FIXTURE_DOMAIN_KEY)

    assert record.domain_key == FIXTURE_DOMAIN_KEY
    assert pointer.active_release == "A"
    assert pointer.update_seq == 1
    assert [o.graph_iri for o in ontologies] == ["https://coa.local/retail/sales"]


def test_unknown_uuid_resolves_to_none(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        assert control.resolve_namespace(FIXTURE_ALT_NAMESPACE_UUID) is None


# ── conditional pointer update ───────────────────────────────────────────────


def test_conditional_switch_requires_the_expected_sequence(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        control.register_release(FIXTURE_DOMAIN_KEY, "A", "a" * 64, operator=OPERATOR)
        control.register_release(FIXTURE_DOMAIN_KEY, "B", "b" * 64, operator=OPERATOR)

        assert control.set_active(FIXTURE_DOMAIN_KEY, "A", expected_seq=0, operator=OPERATOR) == 1

        # A stale expectation must fail and keep the current pointer.
        with pytest.raises(ControlConflictError):
            control.set_active(FIXTURE_DOMAIN_KEY, "B", expected_seq=0, operator=OPERATOR)

        pointer = control.active(FIXTURE_DOMAIN_KEY)

    assert pointer.active_release == "A"
    assert pointer.update_seq == 1


# ── authorization ────────────────────────────────────────────────────────────


def test_unauthorized_operator_cannot_register(state_dir):
    with pytest.raises(UnauthorizedOperatorError):
        initialize_state(
            state_dir,
            FIXTURE_NAMESPACE_UUID,
            FIXTURE_DOMAIN_KEY,
            operator="intruder",
            admin_operators=ADMINS,
        )

    assert not (state_dir / CONTROL_DB_NAME).exists()


def test_unauthorized_operator_cannot_mutate_an_existing_store(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    with open_control(state_dir) as control:
        with pytest.raises(UnauthorizedOperatorError):
            control.register_namespace(FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator="intruder")

        assert control.resolve_namespace(FIXTURE_ALT_NAMESPACE_UUID) is None


def test_empty_operator_is_rejected(state_dir):
    with pytest.raises(ValueError):
        initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator="")

    assert not (state_dir / CONTROL_DB_NAME).exists()


def test_reads_do_not_require_an_operator(state_dir):
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, FIXTURE_DOMAIN_KEY, operator=OPERATOR)

    # A store opened with no administrators still answers reads.
    with LocalControl(state_dir / CONTROL_DB_NAME) as control:
        assert control.resolve_namespace(FIXTURE_NAMESPACE_UUID).domain_key == FIXTURE_DOMAIN_KEY
