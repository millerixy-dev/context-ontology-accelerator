# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Key-evidence validation tests (VS-SDM-03 task 1.1).

What is pinned here: the composite ``(id, materials_id)`` candidate is
accepted on the two-materials evidence and mints two distinct subjects with
the version, granularity and evidence source recorded; a Hub-only candidate,
an empty or blank key cell, duplicate tuples, an unapproved key column and
unverifiable evidence are each refused with their reason — and the refusal
never substitutes a fallback column. All reasons are collected, so one bad
candidate reports everything an approver needs to fix.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

# isort: off

from vs_sdm_03_harness import GRANULARITY, MATERIAL_ROWS, MODEL_VERSION, VISIBLE_COLUMNS  # noqa: E402

# isort: on

from sdm_connector.binding_evidence import (  # noqa: E402
    AUTHORIZED_RESULT_SCAN,
    SDM_KEY_ATTESTATION,
    KeyEvidence,
    verify_keys,
)


def _verify(
    candidate: tuple[str, ...], rows=MATERIAL_ROWS, *, source: str = SDM_KEY_ATTESTATION, **overrides
) -> KeyEvidence:
    values = {
        "visible_columns": VISIBLE_COLUMNS,
        "hub_field": "id",
        "model_version": MODEL_VERSION,
        "granularity": GRANULARITY,
        "evidence_source": source,
    }
    values.update(overrides)
    return verify_keys(candidate, rows, **values)


def test_composite_candidate_mints_two_subjects_for_two_materials() -> None:
    """One matter, two materials: the pair identifies both rows, none merged."""
    evidence = _verify(("id", "materials_id"))
    assert evidence.accepted, evidence.reasons
    assert evidence.reasons == ()
    assert evidence.candidate_columns == ("id", "materials_id")
    assert evidence.row_count == 2
    assert evidence.distinct_keys == 2


def test_the_evidence_record_is_traceable_to_the_model_version() -> None:
    evidence = _verify(("id", "materials_id"), source=AUTHORIZED_RESULT_SCAN)
    assert evidence.model_version == MODEL_VERSION
    assert evidence.granularity == GRANULARITY
    assert evidence.evidence_source == AUTHORIZED_RESULT_SCAN
    assert evidence.hub_field == "id"


def test_a_hub_only_candidate_is_refused_without_a_fallback() -> None:
    """The platform-declared Hub cannot carry material identity, even when the
    sample happens to be unique — and no other column is picked instead."""
    evidence = _verify(("id",))
    assert not evidence.accepted
    assert any(r.startswith("hub-only:") for r in evidence.reasons)
    assert evidence.candidate_columns == ("id",)


def test_a_material_id_only_candidate_is_acceptable_when_it_is_unique() -> None:
    """Only the Hub is structurally disqualified; a non-hub column stands or
    falls on its own evidence."""
    evidence = _verify(("materials_id",))
    assert evidence.accepted, evidence.reasons
    assert evidence.distinct_keys == 2


def test_an_empty_key_value_refuses_the_candidate() -> None:
    rows = MATERIAL_ROWS[:-1] + ({"id": 9001, "materials_id": None},)
    evidence = _verify(("id", "materials_id"), rows=rows)
    assert not evidence.accepted
    assert any(r.startswith("empty-key-value:") and "materials_id" in r for r in evidence.reasons)


def test_a_blank_string_key_value_refuses_the_candidate() -> None:
    rows = (dict(MATERIAL_ROWS[0], materials_id="   "), MATERIAL_ROWS[1])
    evidence = _verify(("id", "materials_id"), rows=rows)
    assert not evidence.accepted
    assert any(r.startswith("empty-key-value:") for r in evidence.reasons)


def test_duplicate_tuples_refuse_the_candidate() -> None:
    rows = (MATERIAL_ROWS[0], dict(MATERIAL_ROWS[1], materials_id="M-0001"))
    evidence = _verify(("id", "materials_id"), rows=rows)
    assert not evidence.accepted
    assert any(r.startswith("duplicate-key:") and "M-0001" in r for r in evidence.reasons)
    assert evidence.distinct_keys == 1


def test_a_hidden_key_column_refuses_the_candidate() -> None:
    """A key column outside the approved projection can never carry identity."""
    visible = tuple(c for c in VISIBLE_COLUMNS if c != "materials_id")
    evidence = _verify(("id", "materials_id"), visible_columns=visible)
    assert not evidence.accepted
    assert any(r == "hidden-key-column: materials_id is not in the approved projection" for r in evidence.reasons)


def test_empty_evidence_is_unverifiable() -> None:
    evidence = _verify(("id", "materials_id"), rows=())
    assert not evidence.accepted
    assert any(r == "unverifiable: no result rows were provided" for r in evidence.reasons)


def test_the_declared_hub_relation_is_not_key_evidence() -> None:
    """`platform-declared` (the relations doc's Hub status) is not one of the
    two guarantees a key candidate may rest on."""
    evidence = _verify(("id", "materials_id"), source="platform-declared")
    assert not evidence.accepted
    assert any(r.startswith("unverifiable:") and "platform-declared" in r for r in evidence.reasons)


def test_rows_lacking_a_key_column_are_unverifiable() -> None:
    rows = (MATERIAL_ROWS[0], {"id": 9001})
    evidence = _verify(("id", "materials_id"), rows=rows)
    assert not evidence.accepted
    assert any(r.startswith("unverifiable:") and "materials_id" in r for r in evidence.reasons)


def test_a_columnless_candidate_is_unverifiable() -> None:
    evidence = _verify((), rows=MATERIAL_ROWS)
    assert not evidence.accepted
    assert any("names no columns" in r for r in evidence.reasons)


def test_duplicate_candidate_columns_are_collapsed_like_the_native_key_editor() -> None:
    """The native PATCH dedupes key columns preserving order; the validator
    mirrors that instead of rejecting a repeated name outright."""
    evidence = _verify(("id", "materials_id", "id"))
    assert evidence.accepted, evidence.reasons
    assert evidence.candidate_columns == ("id", "materials_id")


def test_all_failures_are_collected_not_just_the_first() -> None:
    """One bad candidate reports hidden column, empty value and duplicate at
    once, so the approver fixes everything in a single round."""
    rows = (
        {"id": "", "materials_id": "M-0001"},
        {"id": 9001, "materials_id": "M-0001"},
        {"id": 9001, "materials_id": "M-0001"},
    )
    evidence = _verify(("id", "materials_id"), rows=rows, visible_columns=("id", "materials_name"))
    kinds = {r.split(":")[0] for r in evidence.reasons}
    assert {"hidden-key-column", "empty-key-value", "duplicate-key"} <= kinds


def test_zero_is_a_valid_key_cell() -> None:
    """BIGINT 0 is a value, not a missing one."""
    rows = ({"id": 0, "materials_id": "M-0009"}, {"id": 9001, "materials_id": "M-0001"})
    evidence = _verify(("id", "materials_id"), rows=rows)
    assert evidence.accepted, evidence.reasons
