# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading the effective model for an explicit Cypher query.

Every read is verified against what the active binding recorded: the release's
artifacts must match their manifest digests, the schema and mapping must be the
very bytes the verification report pinned, and the deployment pointer must not
move during the read. A missing, conflicting or superseded input ends the read —
never a fallback to a draft, a same-named older revision or an earlier answer.
"""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest
from coa_model_runtime import (
    GraphRegistry,
    GraphTarget,
    LocalArtifacts,
    LocalControl,
    VerificationFacts,
    VerificationRecord,
    activate,
    save_verification,
    sha256,
    validate_mapping,
)
from coa_model_runtime.artifacts import GraphEntry
from coa_model_runtime.control import ReleaseGraphRecord
from coa_model_runtime.graphs import graph_iri_for
from coa_model_runtime.lpg import GraphSchema, OntologyMapping
from coa_serve.tier2.cypher.model_reader import (
    LEXICON_ARTIFACT,
    MAPPING_ARTIFACT,
    SCHEMA_ARTIFACT,
    ModelReader,
    ModelUnavailableError,
)

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_S2 = _REPO / "deploy" / "vs01" / "s2"
_FIXTURES = _REPO / "packages" / "ontology-engine" / "tests" / "unit" / "vs01_fixtures.py"
_NAMESPACE_ID = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"
_DOMAIN = "retail"
_SOURCE = "s2-neo4j"
_GENERATION = "s2-batch-001"
_OPERATOR = "vs02-test"
_RELEASE = "B"
_READ_ENDPOINT = "http://127.0.0.1:3031/coa/query"

# The lexicon travels with the release: it names business terms, never physical
# fields, and records the domain and release it belongs to.
_LEXICON_TERMS = {
    "订单": {"kind": "class", "iri": "https://example.org/sales#Order"},
    "订单号": {"kind": "property", "iri": "https://example.org/sales#orderId"},
    "金额": {"kind": "property", "iri": "https://example.org/sales#amount"},
    "支付状态": {"kind": "property", "iri": "https://example.org/sales#status"},
}


def _target(**overrides) -> GraphTarget:
    base = {
        "domain": _DOMAIN,
        "graph_source": _SOURCE,
        "database": "neo4j",
        "generation": _GENERATION,
        "uri": "bolt://127.0.0.1:7687",
        "username": "vs01_reader",
        "password_env": "COA_VS01_GRAPH_PASSWORD",
        "timeout": 10,
        "enabled": True,
    }
    return GraphTarget(**{**base, **overrides})


def _build_state(tmp_path: Path, *, with_lexicon: bool = True) -> dict:
    """A state directory with release B published and deployed."""
    from coa_ontology.local import CONTROL_DB_NAME, initialize_state

    state_dir = tmp_path / "state"
    initialize_state(state_dir, _NAMESPACE_ID, _DOMAIN, operator=_OPERATOR)
    artifacts = LocalArtifacts(state_dir)
    database = state_dir / CONTROL_DB_NAME
    fixtures = runpy.run_path(str(_FIXTURES))
    revisions, sources = fixtures["RELEASE_B_REVISIONS"], fixtures["RELEASE_B_SOURCES"]

    schema_bytes = (_S2 / "lpg-schema.json").read_bytes()
    mapping_bytes = (_S2 / "lpg-mapping.json").read_bytes()
    release_files: dict[str, bytes] = {SCHEMA_ARTIFACT: schema_bytes, MAPPING_ARTIFACT: mapping_bytes}
    if with_lexicon:
        lexicon = {"domain": _DOMAIN, "release": _RELEASE, "terms": _LEXICON_TERMS}
        release_files[LEXICON_ARTIFACT] = json.dumps(lexicon, ensure_ascii=False).encode()

    entries = []
    with LocalControl(database, admin_operators=frozenset({_OPERATOR})) as control:
        for ontology_id, turtle in sources.items():
            iri = graph_iri_for(_DOMAIN, ontology_id)
            control.register_ontology(_DOMAIN, ontology_id, iri, operator=_OPERATOR)
            artifacts.save_revision(_DOMAIN, ontology_id, revisions[ontology_id], {"ontology.ttl": turtle})
            entries.append(GraphEntry(ontology_id, iri, revisions[ontology_id]))
        artifacts.write_release(_DOMAIN, _RELEASE, entries, release_files=release_files)
        digest = artifacts.manifest_sha256(_DOMAIN, _RELEASE)
        assert digest is not None
        rows = [ReleaseGraphRecord(_DOMAIN, _RELEASE, e.ontology_id, e.graph_iri, e.revision) for e in entries]
        control.register_release(_DOMAIN, _RELEASE, digest, operator=_OPERATOR, graphs=rows)
        control.set_active(
            _DOMAIN,
            _RELEASE,
            expected_seq=0,
            operator=_OPERATOR,
            dataset="vs02-slot",
            read_endpoint=_READ_ENDPOINT,
        )

    return {"state": state_dir, "database": database, "schema": schema_bytes, "mapping": mapping_bytes}


def _bind(state: dict, *, generation: str = _GENERATION) -> str:
    """Save and activate a passing verification report for the deployed release."""
    artifacts = LocalArtifacts(state["state"])
    schema = GraphSchema.model_validate_json(state["schema"])
    mapping = OntologyMapping.model_validate_json(state["mapping"])
    with LocalControl(state["database"], read_only=True) as control:
        evidence = validate_mapping(control, artifacts, _DOMAIN, _SOURCE, schema, mapping)
    record = VerificationRecord(
        mapping=evidence,
        facts=VerificationFacts(nodes=19, edges=20, findings=(), facts_sha256=sha256(b"facts")),
        schema_sha256=sha256(state["schema"]),
        mapping_sha256=sha256(state["mapping"]),
        import_mapping_version="s2-import-v1",
        import_mapping_sha256=sha256(b"import"),
        snapshot="s2",
        snapshot_sha256=sha256(b"snapshot"),
        generation=generation,
        batch="batch-001",
        proof_sha256=sha256(b"test-only: database read-only"),
        seal_sha256=sha256(b"seal"),
    )
    report = save_verification(state["database"], record)
    activate(state["database"], report, record, expected=None)
    return report


@pytest.fixture
def bound(tmp_path):
    """A state directory whose release is deployed and bound."""
    state = _build_state(tmp_path)
    _bind(state)
    return state


def _reader(state: dict, *, sources: dict[str, str] | None = None, target: GraphTarget | None = None) -> ModelReader:
    return ModelReader(
        state_dir=state["state"],
        query_sources={_DOMAIN: _SOURCE} if sources is None else sources,
        registry=GraphRegistry(targets=(target or _target(),)),
    )


class TestDomainResolution:
    def test_a_registered_uuid_resolves_to_its_domain_key(self, bound):
        assert _reader(bound).resolve_domain(_NAMESPACE_ID) == _DOMAIN

    def test_an_unregistered_uuid_is_unavailable(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(bound).resolve_domain("11111111-1111-4111-8111-111111111111")
        assert caught.value.reason == "namespace_unregistered"

    def test_a_malformed_uuid_is_unavailable(self, bound):
        with pytest.raises(ModelUnavailableError):
            _reader(bound).resolve_domain("not-a-uuid")


class TestEffectiveModel:
    def test_a_bound_deployment_reads_its_verified_model(self, bound):
        model = _reader(bound).read(_NAMESPACE_ID)

        assert (model.domain, model.graph_source, model.release) == (_DOMAIN, _SOURCE, _RELEASE)
        assert model.generation == _GENERATION
        assert model.target.database == "neo4j"
        assert model.read_endpoint == _READ_ENDPOINT
        assert model.schema.nodes["SalesOrder"].fields["amount_cents"].unit == "cent"
        assert set(model.lexicon["terms"]) == set(_LEXICON_TERMS)

    def test_a_domain_without_a_configured_source_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(bound, sources={}).read(_NAMESPACE_ID)
        assert caught.value.reason == "source_not_configured"

    def test_an_inactive_binding_is_refused(self, tmp_path):
        state = _build_state(tmp_path)
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(state).read(_NAMESPACE_ID)
        assert caught.value.reason.startswith("binding:")

    def test_a_binding_for_another_source_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError):
            _reader(bound, sources={_DOMAIN: "other-source"}).read(_NAMESPACE_ID)

    def test_a_disabled_graph_target_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(bound, target=_target(enabled=False)).read(_NAMESPACE_ID)
        assert caught.value.reason.startswith("target:")

    def test_a_target_for_another_generation_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError):
            _reader(bound, target=_target(generation="other-generation")).read(_NAMESPACE_ID)

    def test_a_tampered_release_artifact_is_refused(self, bound):
        path = bound["state"] / "ontologies" / _DOMAIN / "releases" / _RELEASE / MAPPING_ARTIFACT
        path.write_bytes(path.read_bytes() + b" ")
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(bound).read(_NAMESPACE_ID)
        assert caught.value.reason.startswith("release_verify:")

    def test_a_missing_lexicon_is_refused(self, tmp_path):
        state = _build_state(tmp_path, with_lexicon=False)
        _bind(state)
        with pytest.raises(ModelUnavailableError) as caught:
            _reader(state).read(_NAMESPACE_ID)
        assert caught.value.reason.startswith("release_missing_artifact:")

    def test_a_lexicon_from_another_release_is_refused(self, bound):
        path = bound["state"] / "ontologies" / _DOMAIN / "releases" / _RELEASE / LEXICON_ARTIFACT
        lexicon = json.loads(path.read_bytes())
        lexicon["release"] = "A"
        path.write_bytes(json.dumps(lexicon, ensure_ascii=False).encode())
        # Rewriting the file breaks the manifest digest first, which is itself a refusal.
        with pytest.raises(ModelUnavailableError):
            _reader(bound).read(_NAMESPACE_ID)

    def test_a_deployment_that_moved_after_the_binding_is_refused(self, bound, tmp_path):
        with LocalControl(bound["database"], admin_operators=frozenset({_OPERATOR})) as control:
            seq = control.active(_DOMAIN).update_seq
            control.set_active(_DOMAIN, _RELEASE, expected_seq=seq, operator=_OPERATOR, read_endpoint=_READ_ENDPOINT)
        # Re-binding is what a new deployment would require; without it the read stops.
        with pytest.raises(ModelUnavailableError):
            _reader(bound).read(_NAMESPACE_ID)

    def test_reading_never_writes_the_control_library(self, bound):
        before = bound["database"].read_bytes()
        _reader(bound).read(_NAMESPACE_ID)
        assert bound["database"].read_bytes() == before


class TestIsolation:
    def test_a_second_domain_cannot_read_the_first_domains_model(self, bound):
        with pytest.raises(ModelUnavailableError):
            _reader(bound).read("22222222-2222-4222-8222-222222222222")


def test_the_reader_needs_no_modelling_engine() -> None:
    """Serve must read a model without importing the ontology engine."""
    source = Path(ModelReader.__module__.replace(".", "/")).name
    text = (Path(__file__).resolve().parents[2] / "src" / "coa_serve" / "tier2" / "cypher" / f"{source}.py").read_text()
    assert "coa_ontology" not in text
