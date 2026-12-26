# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04A tasks 1.2/1.3 — the approval chain cites the exact discovery snapshot.

A binding candidate is only a verified record when it names the immutable
discovery snapshot its approval was made against. Recording refuses a
candidate without the digest reference; republishing refuses a snapshot the
recorded digest does not match or a projection the snapshot does not cover;
and key evidence that disagrees with the snapshot's version or granularity
refuses before induction touches anything. Every refusal leaves the current
deployment, the manifest and the proposal store untouched.
"""

from __future__ import annotations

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
    CODE,
    GRANULARITY,
    MATERIAL_ROWS,
    MODEL_VERSION,
    NS,
    ONTOLOGY_PREFIX,
    SRC,
    TABLE_ID,
    TABLE_NAME,
    TARGET_TABLE,
    VISIBLE_COLUMNS,
)

# isort: on

from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, BindingRefused, verify_keys  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest, BindingManifestError  # noqa: E402
from sdm_connector.binding_workflow import BindingWorkflow, NativeSources, plan_foreign_keys  # noqa: E402

MATTER_TABLE_ID = f"{harness.DATABASE}.{TARGET_TABLE}"
OUTBOUND_VERIFIED = {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "status": "VERIFIED"}
KNOWN_TARGETS = {TARGET_TABLE: ("id", "name")}

SEED_TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://coa.local/sdm/> a owl:Ontology ; rdfs:label "sdm seed baseline" .
<http://coa.local/sdm/SeedPlaceHolder> a owl:Class ; rdfs:label "SeedPlaceHolder" .
"""


def _evidence(model_version: str = MODEL_VERSION, granularity: str = GRANULARITY) -> Any:
    return verify_keys(
        ("id", "materials_id"),
        MATERIAL_ROWS,
        visible_columns=VISIBLE_COLUMNS,
        hub_field="id",
        model_version=model_version,
        granularity=granularity,
        evidence_source=SDM_KEY_ATTESTATION,
    )


def _approved_workflow(stack: Any, evidence: Any) -> Any:
    """Stage the composite key, register the relation and approve both tables."""
    workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
    workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=evidence)
    workflow.register_foreign_keys(
        namespace_id=NS,
        source_id=SRC,
        table_id=TABLE_ID,
        plan=plan_foreign_keys(
            {"outbound": [OUTBOUND_VERIFIED], "inbound": []}, table_name=TABLE_NAME, known_targets=KNOWN_TARGETS
        ),
    )
    harness.approve_table(stack, TABLE_ID)
    harness.approve_table(stack, MATTER_TABLE_ID)
    return workflow


def _acceptance_domain(tmp_path: Any) -> Any:
    domain = harness.AcceptanceDomain(tmp_path / "acceptance")
    domain.seed_active_release("baseline", SEED_TURTLE)
    return domain


def _publish(
    stack: Any,
    workflow: Any,
    tmp_path: Any,
    evidence: Any,
    manifest: Any,
    domain: Any,
    snapshot: Any | None = None,
) -> Any:
    return workflow.publish_candidate(
        namespace_id=NS,
        source_id=SRC,
        code=CODE,
        table_name=TABLE_NAME,
        evidence=evidence,
        rows=MATERIAL_ROWS,
        ontology_prefix=ONTOLOGY_PREFIX,
        catalog_reader=harness.ApprovedCatalogReader(stack),
        inducer=harness.InProcessInducer(),
        deployer=domain,
        manifest=manifest,
        snapshot=snapshot or harness.discovery_snapshot(tmp_path / "manifest.json"),
    )


def test_a_candidate_without_a_discovery_digest_is_not_a_verified_record(tmp_path: Any) -> None:
    """Recording refuses a candidate that names no discovery snapshot."""
    manifest = BindingManifest(tmp_path / "binding-manifest.json")
    entry: dict[str, Any] = {
        "namespaceId": NS,
        "sourceId": SRC,
        "code": CODE,
        "modelVersion": MODEL_VERSION,
        "tableId": TABLE_ID,
        "primaryKey": ["id", "materials_id"],
        "foreignKeys": [{"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id"}],
        "proposalId": "proposal-1",
        "structuralFingerprint": "0123456789abcdef",
        "ontologyPrefix": ONTOLOGY_PREFIX,
        "subjectTemplate": f'{ONTOLOGY_PREFIX}{TABLE_NAME}/{{"id","materials_id"}}',
        "approvedColumns": list(VISIBLE_COLUMNS),
        "release": f"{CODE}-{MODEL_VERSION}",
    }
    with pytest.raises(BindingManifestError, match="discoveryDigest"):
        manifest.record_candidate(entry)
    assert manifest.candidate(NS, SRC, CODE) is None
    entry["discoveryDigest"] = "a" * 64
    stored = manifest.record_candidate(entry)
    assert stored["discoveryDigest"] == "a" * 64
    assert manifest.candidate(NS, SRC, CODE)["discoveryDigest"] == "a" * 64  # type: ignore[index]


def test_a_republish_citing_a_drifted_snapshot_refuses_and_changes_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same model version with a changed checksum cannot reuse the approval."""
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        evidence = _evidence()
        workflow = _approved_workflow(stack, evidence)
        domain = _acceptance_domain(tmp_path)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        candidate = _publish(stack, workflow, tmp_path, evidence, manifest, domain)
        snapshot = harness.discovery_snapshot(tmp_path / "manifest.json")
        assert candidate.model_version == MODEL_VERSION
        drifted = {**snapshot, "contractDigest": "e" * 64}
        with pytest.raises(BindingRefused, match="recorded approval references a different discovery snapshot"):
            _publish(stack, workflow, tmp_path, evidence, manifest, domain, snapshot=drifted)
        assert domain.current_release() == "seed-baseline"
        entry = manifest.candidate(NS, SRC, CODE)
        assert entry is not None
        assert entry["discoveryDigest"] == snapshot["contractDigest"]
        assert entry["reused"] is False


def test_a_republish_with_a_wider_snapshot_refuses_before_induction(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A snapshot carrying columns the approval never saw is not the approved contract."""
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        evidence = _evidence()
        workflow = _approved_workflow(stack, evidence)
        domain = _acceptance_domain(tmp_path)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        _publish(stack, workflow, tmp_path, evidence, manifest, domain)
        recorded = manifest.candidate(NS, SRC, CODE)
        assert recorded is not None
        snapshot = harness.discovery_snapshot(tmp_path / "manifest.json")
        widened = {
            **snapshot,
            "columns": [
                *snapshot["columns"],
                {"ordinal": 99, "name": "s3cret_internal", "dataType": "VARCHAR", "role": "attribute"},
            ],
        }
        with pytest.raises(BindingRefused, match="approved projection does not match the discovery snapshot"):
            _publish(stack, workflow, tmp_path, evidence, manifest, domain, snapshot=widened)
        assert domain.current_release() == "seed-baseline"
        assert manifest.candidate(NS, SRC, CODE) == recorded


def test_evidence_disagreeing_with_the_snapshot_version_refuses(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Key evidence verified against another version cannot bind this snapshot."""
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = _approved_workflow(stack, _evidence(model_version="v4"))
        domain = _acceptance_domain(tmp_path)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        with pytest.raises(
            BindingRefused, match="key evidence does not match the discovery snapshot's published version"
        ):
            _publish(stack, workflow, tmp_path, _evidence(model_version="v4"), manifest, domain)
        assert domain.current_release() == "seed-baseline"
        assert manifest.candidate(NS, SRC, CODE) is None


def test_evidence_disagreeing_with_the_snapshot_granularity_refuses(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Key evidence for another granularity cannot bind this snapshot."""
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = _approved_workflow(stack, _evidence(granularity="每行一条记录"))
        domain = _acceptance_domain(tmp_path)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        with pytest.raises(BindingRefused, match="key evidence does not match the discovery snapshot's granularity"):
            _publish(stack, workflow, tmp_path, _evidence(granularity="每行一条记录"), manifest, domain)
        assert domain.current_release() == "seed-baseline"
        assert manifest.candidate(NS, SRC, CODE) is None
