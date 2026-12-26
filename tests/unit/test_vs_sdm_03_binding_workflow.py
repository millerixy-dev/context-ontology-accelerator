# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Key staging and relation registration tests (VS-SDM-03 task 1.2).

Two layers are pinned. The relation policy is pure: a verified outbound
registers once on the referencing side, a confirmed inbound never registers a
second copy, an unconfirmed target or steward conflict defers to review, and
empty declarations leave the plan empty. On top of it, the workflow drives the
UNMODIFIED native sources handler over moto and an in-memory DataZone store:
the accepted ``(id, materials_id)`` pair is staged through the real PATCH route
and read back in order with STEWARD_SPECIFIED provenance, refused evidence and
read-back mismatches never reach or never trust the editor, and a registration
step that has nothing to register sends no patch at all — manual relationships
survive an SDM document with empty declarations.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "vs")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")

# isort: off

import vs_sdm_03_harness as harness  # noqa: E402
from vs_sdm_03_harness import (  # noqa: E402
    DATABASE,
    NS,
    SRC,
    TABLE_ID,
    TARGET_TABLE,
    MATERIAL_ROWS,
    MODEL_VERSION,
    VISIBLE_COLUMNS,
    GRANULARITY,
)

# isort: on

from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, verify_keys  # noqa: E402
from sdm_connector.binding_workflow import (  # noqa: E402
    BindingRefused,
    BindingWorkflow,
    ForeignKeyEntry,
    ForeignKeyPlan,
    NativeSources,
    plan_foreign_keys,
)

OUTBOUND_VERIFIED = {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "status": "VERIFIED"}
KNOWN_TARGETS = {TARGET_TABLE: ("id", "name")}


@pytest.fixture()
def stack(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    with harness.binding_stack(monkeypatch, tmp_path) as bundle:
        yield bundle


def _evidence() -> Any:
    return verify_keys(
        ("id", "materials_id"),
        MATERIAL_ROWS,
        visible_columns=VISIBLE_COLUMNS,
        hub_field="id",
        model_version=MODEL_VERSION,
        granularity=GRANULARITY,
        evidence_source=SDM_KEY_ATTESTATION,
    )


def _workflow(stack: Any, recorder: harness.RecordingHandler | None = None) -> BindingWorkflow:
    handler = recorder if recorder is not None else stack.sources_handler.handler
    return BindingWorkflow(NativeSources(handler))


def test_verified_outbound_registers_on_the_referencing_side() -> None:
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
    )
    assert plan.pending == ()
    assert plan.register == (ForeignKeyEntry("matter_id", TARGET_TABLE, "id"),)


def test_one_verified_relation_is_registered_once_across_both_sides() -> None:
    """A's outbound and B's inbound describe the same edge: A registers it, B
    registers nothing."""
    referrer = harness.TABLE_NAME
    a_plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=referrer,
        known_targets=KNOWN_TARGETS,
    )
    b_plan = plan_foreign_keys(
        {
            "outbound": [],
            "inbound": [{"column": "id", "targetTable": referrer, "targetColumn": "matter_id", "status": "VERIFIED"}],
        },
        table_name=TARGET_TABLE,
        known_targets={referrer: tuple(VISIBLE_COLUMNS)},
        counterpart_outbounds={("matter_id", TARGET_TABLE, "id")},
    )
    assert len(a_plan.register) == 1
    assert b_plan.register == ()
    assert b_plan.pending == ()


def test_inbound_without_an_outbound_declaration_stays_pending() -> None:
    """The referencing side never declared the edge, so it cannot be restored
    reliably — the relation waits for review instead of being dropped."""
    plan = plan_foreign_keys(
        {
            "outbound": [],
            "inbound": [
                {"column": "id", "targetTable": harness.TABLE_NAME, "targetColumn": "matter_id", "status": "VERIFIED"}
            ],
        },
        table_name=TARGET_TABLE,
        known_targets={harness.TABLE_NAME: tuple(VISIBLE_COLUMNS)},
    )
    assert plan.register == ()
    assert len(plan.pending) == 1
    assert plan.pending[0].reason.startswith("unconfirmed-referencing-side")


def test_an_unconfirmed_target_does_not_register() -> None:
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets={},
    )
    assert plan.register == ()
    assert plan.pending[0].reason == "unconfirmed-target"


def test_an_invisible_target_column_does_not_register() -> None:
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets={TARGET_TABLE: ("name",)},
    )
    assert plan.register == ()
    assert plan.pending[0].reason == "target-column-not-visible"


def test_a_manual_conflict_defers_to_the_steward() -> None:
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
        existing_foreign_keys=[
            {
                "column": "matter_id",
                "targetTable": "matter_legacy",
                "targetColumn": "legacy_id",
                "source": "STEWARD_SPECIFIED",
            }
        ],
    )
    assert plan.register == ()
    assert plan.pending[0].reason == "manual-conflict"


def test_an_already_registered_relation_is_not_registered_again() -> None:
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
        existing_foreign_keys=[
            {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "source": "STEWARD_SPECIFIED"}
        ],
    )
    assert plan.register == ()
    assert plan.pending == ()


def test_declared_but_unverified_relations_never_register() -> None:
    plan = plan_foreign_keys(
        {"outbound": [dict(OUTBOUND_VERIFIED, status="DECLARED")], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
    )
    assert plan.register == ()
    assert plan.pending == ()


def test_empty_declarations_produce_an_empty_plan() -> None:
    plan = plan_foreign_keys(
        {"outbound": [], "inbound": []}, table_name=harness.TABLE_NAME, known_targets=KNOWN_TARGETS
    )
    assert plan.register == ()
    assert plan.pending == ()


def test_accepted_evidence_stages_the_ordered_pair_and_reads_it_back(stack: Any) -> None:
    workflow = _workflow(stack)
    keys = workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
    assert keys.primary_key == ("id", "materials_id")
    assert keys.primary_key_source is not None and "STEWARD_SPECIFIED" in str(keys.primary_key_source)


def test_refused_evidence_never_reaches_the_key_editor(stack: Any) -> None:
    recorder = harness.RecordingHandler(stack.sources_handler.handler)
    workflow = _workflow(stack, recorder)
    hub_only = verify_keys(
        ("id",),
        MATERIAL_ROWS,
        visible_columns=VISIBLE_COLUMNS,
        hub_field="id",
        model_version=MODEL_VERSION,
        granularity=GRANULARITY,
        evidence_source=SDM_KEY_ATTESTATION,
    )
    with pytest.raises(BindingRefused, match="key evidence does not support publication"):
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=hub_only)
    assert all(method != "PATCH" for method, _path in recorder.events)


def test_a_read_back_that_disagrees_with_the_candidate_stops_the_binding(stack: Any) -> None:
    """A stored pair that does not match — here a reordered read-back — is a
    steward decision, never something the workflow adjusts around."""
    inner = stack.sources_handler.handler
    state = {"reads": 0}

    def lying(event: dict[str, Any], context: Any) -> dict[str, Any]:
        response = inner(event, context)
        if event["httpMethod"] == "GET":
            state["reads"] += 1
            body = json.loads(response["body"])
            if body.get("primaryKey", {}).get("columns") == ["id", "materials_id"]:
                body["primaryKey"]["columns"] = ["materials_id", "id"]
                response["body"] = json.dumps(body)
        return response

    workflow = BindingWorkflow(NativeSources(lying))
    with pytest.raises(BindingRefused, match="does not match the verified candidate"):
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())


def test_a_conflicting_relation_sends_no_registration_patch(stack: Any) -> None:
    workflow = _workflow(stack)
    workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
    recorder = harness.RecordingHandler(stack.sources_handler.handler)
    conflicting = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
        existing_foreign_keys=[
            {
                "column": "matter_id",
                "targetTable": "matter_legacy",
                "targetColumn": "legacy_id",
                "source": "STEWARD_SPECIFIED",
            }
        ],
    )
    with pytest.raises(BindingRefused, match="deferred to steward review"):
        workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=conflicting)
    assert all(method != "PATCH" for method, _path in recorder.events)
    after = BindingWorkflow(NativeSources(stack.sources_handler.handler))._sources.get_table(NS, SRC, TABLE_ID)
    assert (after.get("foreignKeys") or None) is None


def test_verified_relations_register_and_read_back_with_provenance(stack: Any) -> None:
    workflow = _workflow(stack)
    workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
    )
    keys = workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=plan)
    assert len(keys.foreign_keys) == 1
    fk = keys.foreign_keys[0]
    assert fk["column"] == "matter_id" and fk["targetTable"] == TARGET_TABLE and fk["targetColumn"] == "id"
    assert "STEWARD_SPECIFIED" in str(fk.get("source"))


def test_nothing_to_register_sends_no_patch_and_keeps_manual_relations(stack: Any) -> None:
    """Empty SDM declarations plus an existing steward relationship: the
    registration step is a no-op at the wire level, so the manual relation
    survives verbatim."""
    workflow = _workflow(stack)
    keys = workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
    steward = NativeSources(stack.sources_handler.handler)
    steward.patch_table_keys(
        NS,
        SRC,
        TABLE_ID,
        {"foreignKeys": [{"column": "materials_id", "targetTable": harness.TABLE_NAME, "targetColumn": "id"}]},
    )
    recorder = harness.RecordingHandler(stack.sources_handler.handler)
    empty = plan_foreign_keys(
        {"outbound": [], "inbound": []}, table_name=harness.TABLE_NAME, known_targets=KNOWN_TARGETS
    )
    keys = workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=empty)
    assert all(method != "PATCH" for method, _path in recorder.events)
    assert len(keys.foreign_keys) == 1
    assert keys.foreign_keys[0]["column"] == "materials_id"
    assert keys.primary_key == ("id", "materials_id")


def test_a_registered_relation_is_not_stamped_twice_on_a_second_run(stack: Any) -> None:
    workflow = _workflow(stack)
    workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
    plan = plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=harness.TABLE_NAME,
        known_targets=KNOWN_TARGETS,
    )
    first = workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=plan)
    recorder = harness.RecordingHandler(stack.sources_handler.handler)
    second = workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=plan)
    assert all(method != "PATCH" for method, _path in recorder.events)
    assert second.foreign_keys == first.foreign_keys


def test_native_refusals_surface_as_binding_refusals(stack: Any) -> None:
    workflow = _workflow(stack)
    unknown_table = f"{DATABASE}.no_such_table"
    with pytest.raises(BindingRefused, match="native sources API returned"):
        workflow.register_foreign_keys(
            namespace_id=NS,
            source_id=SRC,
            table_id=unknown_table,
            plan=ForeignKeyPlan(register=(ForeignKeyEntry("matter_id", TARGET_TABLE, "id"),), pending=()),
        )
