# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Refusal-path and rollback drills for the publish chain (VS-SDM-03 task 2.2).

Every drill asks one question: does the refusal leave the active mapping, the
acceptance domain and the binding manifest exactly as they were — so no query
candidate can be issued for an unverified deployment? An unavailable catalog,
a steward key change under review, a different model version, a reused
proposal that lost a property or carries the wrong subject column, and a
deployment made directly through the domain control (bypassing the chain) all
stop before any record is written. Rollback only switches the pointer to a
still-registered release and refuses a stale sequence instead of overwriting
a moved pointer. With binding unused, the native review route and plain
catalog induction keep working for every other model.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from rdflib import Graph, Literal, Namespace

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "vs")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")

# isort: off

import vs_sdm_03_harness as harness  # noqa: E402
from vs_sdm_03_harness import (  # noqa: E402
    ACCEPTANCE_DOMAIN,
    CODE,
    DATABASE,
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

from coa_common import sql_ident  # noqa: E402
from coa_ontology.inducer.strategies.base import to_camel  # noqa: E402
from coa_ontology.local.control import ControlConflictError  # noqa: E402
from sdm_connector.binding_candidate import extract_subject_template  # noqa: E402
from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, BindingRefused, verify_keys  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.binding_workflow import BindingWorkflow, NativeSources, plan_foreign_keys  # noqa: E402

MATTER_TABLE_ID = f"{DATABASE}.{TARGET_TABLE}"
OUTBOUND_VERIFIED = {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "status": "VERIFIED"}
KNOWN_TARGETS = {TARGET_TABLE: ("id", "name")}
RR = Namespace("http://www.w3.org/ns/r2rml#")

SEED_TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://coa.local/sdm/> a owl:Ontology ; rdfs:label "sdm seed baseline" .
<http://coa.local/sdm/SeedPlaceHolder> a owl:Class ; rdfs:label "SeedPlaceHolder" .
"""


class PublishedRun:
    """What one completed publish run hands its drill."""

    _stack: Any
    workflow: Any
    evidence: Any
    domain: Any
    manifest: Any
    inducer: Any
    candidate: Any
    snapshot: Any

    def __init__(self, **kwargs: Any) -> None:
        for name, value in kwargs.items():
            setattr(self, name, value)


def _evidence(model_version: str = MODEL_VERSION) -> Any:
    return verify_keys(
        ("id", "materials_id"),
        MATERIAL_ROWS,
        visible_columns=VISIBLE_COLUMNS,
        hub_field="id",
        model_version=model_version,
        granularity=GRANULARITY,
        evidence_source=SDM_KEY_ATTESTATION,
    )


def _publish_once(stack: Any, tmp_path: Any) -> PublishedRun:
    """Stage the keys, approve the tables and run the chain once."""
    workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
    evidence = _evidence()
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
    domain = harness.AcceptanceDomain(tmp_path / "acceptance")
    domain.seed_active_release("baseline", SEED_TURTLE)
    manifest = BindingManifest(tmp_path / "binding-manifest.json")
    inducer = harness.InProcessInducer()
    reader = harness.ApprovedCatalogReader(stack)
    candidate = workflow.publish_candidate(
        namespace_id=NS,
        source_id=SRC,
        code=CODE,
        table_name=TABLE_NAME,
        evidence=evidence,
        rows=MATERIAL_ROWS,
        ontology_prefix=ONTOLOGY_PREFIX,
        catalog_reader=reader,
        inducer=inducer,
        deployer=domain,
        manifest=manifest,
        snapshot=harness.discovery_snapshot(tmp_path / "manifest.json"),
    )
    return PublishedRun(
        _stack=stack,
        workflow=workflow,
        evidence=evidence,
        domain=domain,
        manifest=manifest,
        inducer=inducer,
        candidate=candidate,
        snapshot=harness.discovery_snapshot(tmp_path / "manifest.json"),
    )


def _publish(run: PublishedRun, evidence: Any) -> Any:
    return run.workflow.publish_candidate(
        namespace_id=NS,
        source_id=SRC,
        code=CODE,
        table_name=TABLE_NAME,
        evidence=evidence,
        rows=MATERIAL_ROWS,
        ontology_prefix=ONTOLOGY_PREFIX,
        catalog_reader=harness.ApprovedCatalogReader(run._stack),
        inducer=run.inducer,
        deployer=run.domain,
        manifest=run.manifest,
        snapshot=run.snapshot,
    )


def _republish_refused(run: PublishedRun, match: str) -> None:
    with pytest.raises(BindingRefused, match=match):
        _publish(run, run.evidence)
    assert run.domain.current_release() == "seed-baseline"
    entry = run.manifest.candidate(NS, SRC, CODE)
    assert entry is not None
    assert entry["reused"] is False


def _hub_only_template() -> str:
    """The plain-induction template: no staged key, first supported column."""
    return f'{ONTOLOGY_PREFIX}{TABLE_NAME}/{{"id"}}'


def test_an_unavailable_catalog_stops_the_publish_and_changes_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
        harness.approve_table(stack, TABLE_ID)
        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        inducer = harness.InProcessInducer()

        class Unavailable:
            def read_approved(self, *, namespace_id: str, source_id: str) -> dict[str, Any]:
                raise BindingRefused("approved catalog is unavailable", ["catalog storage read failed"])

        with pytest.raises(BindingRefused, match="approved catalog is unavailable"):
            workflow.publish_candidate(
                namespace_id=NS,
                source_id=SRC,
                code=CODE,
                table_name=TABLE_NAME,
                evidence=_evidence(),
                rows=MATERIAL_ROWS,
                ontology_prefix=ONTOLOGY_PREFIX,
                catalog_reader=Unavailable(),
                inducer=inducer,
                deployer=domain,
                manifest=manifest,
                snapshot=harness.discovery_snapshot(tmp_path / "manifest.json"),
            )
        assert inducer.proposals == {}
        assert domain.current_release() == "seed-baseline"
        assert manifest.candidate(NS, SRC, CODE) is None


def test_a_pending_key_change_blocks_republish(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A steward key edit between approval and publish is a pending change."""
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        evidence = _evidence()
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=evidence)
        harness.approve_table(stack, TABLE_ID)
        harness.approve_table(stack, MATTER_TABLE_ID)
        # The steward re-opens the key editor and stores a different pair; the
        # native editor stamps provenance WITHOUT changing the review status,
        # so the table stays in the approved projection with the new pair.
        NativeSources(stack.sources_handler.handler).patch_table_keys(
            NS, SRC, TABLE_ID, {"primaryKey": {"columns": ["materials_id", "id"]}}
        )
        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        inducer = harness.InProcessInducer()
        with pytest.raises(BindingRefused, match="approved primary key does not match the verified candidate"):
            workflow.publish_candidate(
                namespace_id=NS,
                source_id=SRC,
                code=CODE,
                table_name=TABLE_NAME,
                evidence=evidence,
                rows=MATERIAL_ROWS,
                ontology_prefix=ONTOLOGY_PREFIX,
                catalog_reader=harness.ApprovedCatalogReader(stack),
                inducer=inducer,
                deployer=domain,
                manifest=manifest,
                snapshot=harness.discovery_snapshot(tmp_path / "manifest.json"),
            )
        assert inducer.proposals == {}
        assert domain.current_release() == "seed-baseline"
        assert manifest.candidate(NS, SRC, CODE) is None


def test_a_new_model_version_cannot_reuse_the_recorded_candidate(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        run = _publish_once(stack, tmp_path)
        with pytest.raises(BindingRefused, match="binding manifest records a different model version"):
            _publish(run, _evidence(model_version="v4"))
        assert run.domain.current_release() == "seed-baseline"
        entry = run.manifest.candidate(NS, SRC, CODE)
        assert entry is not None
        assert entry["modelVersion"] == MODEL_VERSION


def _stale_artifacts(run: PublishedRun) -> tuple[str, str]:
    """The verified release's real turtles, for tampered reuse seeding."""
    ontology = next(iter(run.domain.release_turtles(run.candidate.release).values()))
    r2rml = run.domain.artifacts.read_revision_file(ACCEPTANCE_DOMAIN, CODE, "v1", "r2rml-mappings.ttl")
    assert r2rml is not None
    return ontology, r2rml


def _seed_reuse(run: PublishedRun, ontology_turtle: str, r2rml_turtle: str) -> None:
    run.inducer.proposals[run.candidate.structural_fingerprint] = {
        "proposalId": "proposal-stale",
        "ontology.ttl": ontology_turtle,
        "r2rml.ttl": r2rml_turtle,
    }


def test_a_reused_proposal_missing_a_property_cannot_publish(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        run = _publish_once(stack, tmp_path)
        ontology, r2rml = _stale_artifacts(run)
        graph = Graph()
        graph.parse(data=ontology, format="turtle")
        victim = Namespace(ONTOLOGY_PREFIX)[f"{to_camel(TABLE_NAME)}_copyCnt"]
        graph.remove((victim, None, None))
        _seed_reuse(run, graph.serialize(format="turtle"), r2rml)
        _republish_refused(run, "does not map every approved column")


def test_a_reused_proposal_with_the_wrong_subject_column_cannot_publish(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        run = _publish_once(stack, tmp_path)
        ontology, r2rml = _stale_artifacts(run)
        graph = Graph()
        graph.parse(data=r2rml, format="turtle")
        for tmap in set(graph.subjects(RR.logicalTable, None)):
            names = [str(n) for lt in graph.objects(tmap, RR.logicalTable) for n in graph.objects(lt, RR.tableName)]
            if names and sql_ident(TABLE_NAME) not in names:
                continue
            for subject_map in graph.objects(tmap, RR.subjectMap):
                graph.remove((subject_map, RR.template, None))
                graph.add((subject_map, RR.template, Literal(_hub_only_template())))
        _seed_reuse(run, ontology, graph.serialize(format="turtle"))
        _republish_refused(run, "subject template does not mint subjects from the verified composite key")


def test_rollback_restores_the_previous_service_contract(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        run = _publish_once(stack, tmp_path)
        run.domain.activate(run.candidate.release, expected_seq=1)
        payload = harness.describe_schema_schema(run.domain)
        assert payload["ontologyVersion"] == run.candidate.release
        # The old release is still registered and verified, so the rollback is legal.
        run.domain.activate("seed-baseline", expected_seq=2)
        payload = harness.describe_schema_schema(run.domain)
        assert payload["ontologyVersion"] == "seed-baseline"
        class_uris = {c["uri"] for c in payload["classes"]}
        assert f"{ONTOLOGY_PREFIX}ItemMaterialRequirement" not in class_uris


def test_rollback_with_a_stale_sequence_never_overwrites_the_pointer(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        run = _publish_once(stack, tmp_path)
        run.domain.activate(run.candidate.release, expected_seq=1)
        with pytest.raises(ControlConflictError):
            run.domain.activate("seed-baseline", expected_seq=1)
        assert run.domain.current_release() == run.candidate.release


def test_without_binding_the_native_review_and_plain_induction_still_work(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        harness.approve_table(stack, TABLE_ID)
        harness.approve_table(stack, MATTER_TABLE_ID)
        catalog = harness.ApprovedCatalogReader(stack).read_approved(namespace_id=NS, source_id=SRC)
        table = next(t for db in catalog["databases"] for t in db["tables"] if t["name"] == TABLE_NAME)
        assert table["primaryKey"] is None
        inducer = harness.InProcessInducer()
        artifacts = inducer.induce(catalog=catalog, ontology_prefix=ONTOLOGY_PREFIX, code=CODE)
        r2rml = Graph()
        r2rml.parse(data=artifacts.r2rml_turtle, format="turtle")
        template = extract_subject_template(r2rml, table_name=TABLE_NAME)
        assert template == _hub_only_template()
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        assert manifest.candidate(NS, SRC, CODE) is None


def test_a_deployment_that_bypasses_the_chain_records_no_candidate(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=_evidence())
        harness.approve_table(stack, TABLE_ID)
        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        # A deployment made directly through the domain control, review bypassed.
        release = domain.deploy(code=CODE, model_version=MODEL_VERSION, ontology_turtle=SEED_TURTLE, r2rml_turtle="")
        domain.activate(release, expected_seq=1)
        payload = harness.describe_schema_schema(domain)
        assert payload["ontologyVersion"] == release
        assert manifest.candidate(NS, SRC, CODE) is None
