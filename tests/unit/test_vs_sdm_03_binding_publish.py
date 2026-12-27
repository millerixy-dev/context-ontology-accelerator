# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Publish-chain tests over the real native and engine code (VS-SDM-03 task 2.1).

The publish path runs end to end with the code it will run in production: the
steward's native review route approves the scanned tables over moto and the
in-memory DataZone store, the catalog adapter serves the REAL approved-only
projection (``build_catalog``), induction runs the engine's actual
``TableToOntologyStrategy`` (offline build — every table novel, zero matches)
and its structural-fingerprint reuse, and the deployer is the REAL
LocalControl + LocalArtifacts pair over one acceptance state directory. Two
surfaces are stand-ins by design: the Fuseki schema adapter behind
``resolve_schema`` (a controlled turtle parser in the real adapter's response
shape) and the HTTP wires themselves.

Pinned behavior: the subject template is the verified composite in order, the
material rows mint one subject per key, every approved column the vocabulary
needs has a property bound to the induced class (the FK join included), a
structurally identical proposal is REUSED while the key, projection and
version gates still run, a recorded version drift refuses before induction
touches anything, the candidate deploys WITHOUT activating (describe_schema
keeps reporting the seed release) and activation switches the discovery answer
to the candidate release with its properties, and neither publish nor
discovery issues a single SDM read.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Namespace

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "vs")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")

# isort: off

import vs_sdm_03_harness as harness  # noqa: E402
from vs_sdm_03_harness import (  # noqa: E402
    ACCEPTANCE_DOMAIN,
    BUSINESS_COLUMNS,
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
from coa_ontology.inducer.strategies.base import to_camel, to_pascal  # noqa: E402
from sdm_connector.binding_candidate import mint_subjects  # noqa: E402
from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, BindingRefused, verify_keys  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest, BindingManifestError  # noqa: E402
from sdm_connector.binding_workflow import (  # noqa: E402
    BindingWorkflow,
    NativeSources,
    plan_foreign_keys,
)

OUTBOUND_VERIFIED = {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "status": "VERIFIED"}
KNOWN_TARGETS = {TARGET_TABLE: ("id", "name")}
MATTER_TABLE_ID = f"{DATABASE}.{TARGET_TABLE}"

SEED_TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://coa.local/sdm/> a owl:Ontology ; rdfs:label "sdm seed baseline" .
<http://coa.local/sdm/SeedPlaceHolder> a owl:Class ; rdfs:label "SeedPlaceHolder" .
"""


class Published:
    """What one publish test works with after the chain has run once."""

    def __init__(self, **kwargs: Any) -> None:
        for name, value in kwargs.items():
            setattr(self, name, value)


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


def _verified_plan() -> Any:
    return plan_foreign_keys(
        {"outbound": [OUTBOUND_VERIFIED], "inbound": []},
        table_name=TABLE_NAME,
        known_targets=KNOWN_TARGETS,
    )


@pytest.fixture()
def published(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The steward-approved stack, the acceptance domain and one publish run.

    Keys are staged and relations registered BEFORE approval (the native editor
    stamps steward provenance), the steward approves both tables through the
    real review route, and the acceptance domain starts from an ACTIVATED seed
    release so "deployed but not active" is observable.
    """
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        evidence = _evidence()
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=evidence)
        workflow.register_foreign_keys(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, plan=_verified_plan())
        harness.approve_table(stack, TABLE_ID)
        harness.approve_table(stack, MATTER_TABLE_ID)

        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        inducer = harness.InProcessInducer()
        reader = harness.ApprovedCatalogReader(stack)
        reads_before_publish = stack.server.served_paths()
        snapshot = harness.discovery_snapshot(tmp_path / "manifest.json")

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
            snapshot=snapshot,
        )
        yield Published(
            stack=stack,
            workflow=workflow,
            evidence=evidence,
            domain=domain,
            manifest=manifest,
            inducer=inducer,
            reader=reader,
            snapshot=snapshot,
            candidate=candidate,
            reads_before_publish=reads_before_publish,
        )


def _expected_template() -> str:
    tail = "/".join(f'{{"{column}"}}' for column in ("id", "materials_id"))
    return f"{ONTOLOGY_PREFIX}{TABLE_NAME}/{tail}"


def test_the_approved_publish_mints_the_verified_composite_template(published: Any) -> None:
    expected = _expected_template()
    assert published.candidate.subject_template == expected
    subjects = mint_subjects(expected, MATERIAL_ROWS)
    assert len(set(subjects)) == 2  # one subject per material under one Hub id
    assert published.candidate.release == f"{CODE}-{MODEL_VERSION}"
    entry = published.manifest.candidate(NS, SRC, CODE)
    assert entry is not None
    assert entry["primaryKey"] == ["id", "materials_id"]
    assert entry["tableId"] == TABLE_ID
    assert entry["release"] == f"{CODE}-{MODEL_VERSION}"
    assert entry["reused"] is False
    assert entry["duplicateOf"] is None
    assert entry["proposalId"] == "proposal-1"
    assert entry["subjectTemplate"] == expected
    assert entry["structuralFingerprint"] == published.candidate.structural_fingerprint


def test_the_steward_pk_survives_approval_into_the_approved_projection(published: Any) -> None:
    """The catalog the inducer consumed holds the staged pair with its provenance."""
    catalog = published.reader.read_approved(namespace_id=NS, source_id=SRC)
    table = next(t for db in catalog["databases"] for t in db["tables"] if t["name"] == TABLE_NAME)
    assert table["primaryKey"]["columns"] == ["id", "materials_id"]
    assert "STEWARD_SPECIFIED" in str(table["primaryKey"]["source"])
    assert table["foreignKeys"][0]["source"] == "STEWARD_SPECIFIED"
    approved_columns = tuple(column["name"] for column in table["columns"])
    assert set(BUSINESS_COLUMNS) <= set(approved_columns)


def test_the_induced_ontology_maps_every_column_and_joins_the_fk(published: Any) -> None:
    candidate = published.candidate
    turtle = next(iter(published.domain.release_turtles(candidate.release).values()))
    graph = Graph()
    graph.parse(data=turtle, format="turtle")
    ns = Namespace(ONTOLOGY_PREFIX)
    class_iri = ns[to_pascal(TABLE_NAME)]
    assert (class_iri, RDF.type, OWL.Class) in graph
    camel_table = to_camel(TABLE_NAME)
    for column in BUSINESS_COLUMNS:
        prop = ns[f"{camel_table}_{to_camel(column)}"]
        assert (prop, RDF.type, OWL.DatatypeProperty) in graph, column
        assert (prop, RDFS.domain, class_iri) in graph, column
    # The verified relation is authoritative (steward), so it becomes an edge.
    fk_prop = ns[f"{camel_table}_matterId"]
    assert (fk_prop, RDF.type, OWL.ObjectProperty) in graph
    assert (fk_prop, RDFS.domain, class_iri) in graph


def test_the_r2rml_join_targets_the_matter_triples_map(published: Any) -> None:

    rr = Namespace("http://www.w3.org/ns/r2rml#")
    r2rml_turtle = published.domain.artifacts.read_revision_file(ACCEPTANCE_DOMAIN, CODE, "v1", "r2rml-mappings.ttl")
    assert r2rml_turtle is not None
    r2rml = Graph()
    r2rml.parse(data=r2rml_turtle, format="turtle")
    matter_tmap = Namespace(ONTOLOGY_PREFIX)[f"TriplesMap_{to_pascal(TARGET_TABLE)}"]
    join_maps = list(r2rml.subjects(rr.parentTriplesMap, matter_tmap))
    assert join_maps, "the verified FK must join to the target TriplesMap"
    children: list[str] = []
    parents: list[str] = []
    for object_map in join_maps:
        for condition in r2rml.objects(object_map, rr.joinCondition):
            children.append(str(next(r2rml.objects(condition, rr.child))))
            parents.append(str(next(r2rml.objects(condition, rr.parent))))
    assert children == [sql_ident("matter_id")]
    assert parents == [sql_ident("id")]


def test_a_structurally_identical_proposal_is_reused_with_all_gates_run(published: Any) -> None:
    first = published.candidate
    second = published.workflow.publish_candidate(
        namespace_id=NS,
        source_id=SRC,
        code=CODE,
        table_name=TABLE_NAME,
        evidence=published.evidence,
        rows=MATERIAL_ROWS,
        ontology_prefix=ONTOLOGY_PREFIX,
        catalog_reader=published.reader,
        inducer=published.inducer,
        deployer=published.domain,
        manifest=published.manifest,
        snapshot=published.snapshot,
    )
    assert second.reused is True
    assert second.proposal_id == first.proposal_id
    assert second.subject_template == first.subject_template
    assert second.structural_fingerprint == first.structural_fingerprint
    entry = published.manifest.candidate(NS, SRC, CODE)
    assert entry["reused"] is True
    assert entry["duplicateOf"] == first.proposal_id
    # The same gates re-ran against the reused artifacts and the manifest version.
    assert second.model_version == MODEL_VERSION


def test_a_recorded_version_drift_refuses_before_induction_or_deployment(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        evidence = _evidence()
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=evidence)
        harness.approve_table(stack, TABLE_ID)
        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = BindingManifest(tmp_path / "binding-manifest.json")
        manifest.record_candidate(
            {
                "namespaceId": NS,
                "sourceId": SRC,
                "code": CODE,
                "modelVersion": "v2",
                "tableId": TABLE_ID,
                "primaryKey": ["id", "materials_id"],
                "foreignKeys": [{"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id"}],
                "proposalId": "proposal-old",
                "structuralFingerprint": "0123456789abcdef",
                "ontologyPrefix": ONTOLOGY_PREFIX,
                "subjectTemplate": _expected_template(),
                "approvedColumns": list(VISIBLE_COLUMNS),
                "release": f"{CODE}-v2",
                "discoveryDigest": "d" * 64,
            }
        )
        inducer = harness.InProcessInducer()
        with pytest.raises(BindingRefused, match="binding manifest records a different model version"):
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
        assert inducer.proposals == {}  # induction never ran
        assert domain.current_release() == "seed-baseline"  # deployment untouched
        entry = manifest.candidate(NS, SRC, CODE)
        assert entry is not None
        assert entry["modelVersion"] == "v2"  # manifest untouched


def test_the_candidate_deploys_without_activating_the_query_path(published: Any) -> None:
    domain = published.domain
    assert domain.current_release() == "seed-baseline"
    payload = harness.describe_schema_schema(domain)
    assert payload is not None
    assert payload["ontologyVersion"] == "seed-baseline"
    class_uris = {c["uri"] for c in payload["classes"]}
    assert f"{ONTOLOGY_PREFIX}ItemMaterialRequirement" not in class_uris
    assert f"{ONTOLOGY_PREFIX}SeedPlaceHolder" in class_uris


def test_activation_switches_describe_schema_to_the_candidate_release(published: Any) -> None:
    domain = published.domain
    domain.activate(published.candidate.release, expected_seq=1)
    payload = harness.describe_schema_schema(domain)
    assert payload is not None
    assert payload["ontologyVersion"] == f"{CODE}-{MODEL_VERSION}"
    classes = {c["uri"]: c for c in payload["classes"]}
    material = classes[f"{ONTOLOGY_PREFIX}ItemMaterialRequirement"]
    camel_table = to_camel(TABLE_NAME)
    props = {p["uri"] for p in material["properties"]}
    for column in BUSINESS_COLUMNS:
        assert f"{ONTOLOGY_PREFIX}{camel_table}_{to_camel(column)}" in props, column


def test_publish_and_discovery_issue_no_sdm_reads(published: Any) -> None:
    harness.describe_schema_schema(published.domain)
    assert published.stack.server.served_paths() == published.reads_before_publish


def _candidate_entry(**overrides: Any) -> dict[str, Any]:
    entry = {
        "namespaceId": NS,
        "sourceId": SRC,
        "code": CODE,
        "modelVersion": MODEL_VERSION,
        "tableId": TABLE_ID,
        "primaryKey": ["id", "materials_id"],
        "foreignKeys": [],
        "proposalId": "proposal-zero-fk",
        "structuralFingerprint": "0123456789abcdef",
        "ontologyPrefix": ONTOLOGY_PREFIX,
        "subjectTemplate": _expected_template(),
        "approvedColumns": list(VISIBLE_COLUMNS),
        "release": f"{CODE}-{MODEL_VERSION}",
        "discoveryDigest": "d" * 64,
    }
    entry.update(overrides)
    return entry


def test_an_explicitly_empty_relations_list_records_as_a_verified_zero_fk_candidate(tmp_path: Any) -> None:
    """The real contracts' relations gate can verify zero foreign keys.

    An explicitly EMPTY value is a verified fact, not a gap: rejecting it would
    force a fabricated FK onto every zero-relation model before it may be
    recorded. Absence (the key left out, or held as None) stays the
    unverifiable signature and still refuses.
    """
    manifest = BindingManifest(tmp_path / "binding-manifest.json")
    stored = manifest.record_candidate(_candidate_entry())
    assert stored["foreignKeys"] == []
    round_tripped = manifest.candidate(NS, SRC, CODE)
    assert round_tripped is not None
    assert round_tripped["foreignKeys"] == []


def test_a_candidate_missing_a_required_verification_field_still_refuses(tmp_path: Any) -> None:
    manifest = BindingManifest(tmp_path / "binding-manifest.json")
    for field in ("primaryKey", "foreignKeys", "proposalId", "release"):
        with pytest.raises(BindingManifestError, match="missing required verification fields"):
            manifest.record_candidate(_candidate_entry(**{field: None}))
