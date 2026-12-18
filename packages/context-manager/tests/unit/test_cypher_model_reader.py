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
from pathlib import Path

import pytest
from coa_model_runtime import LocalControl
from coa_serve.tier2.cypher.model_reader import (
    LEXICON_ARTIFACT,
    MAPPING_ARTIFACT,
    ModelReader,
    ModelUnavailableError,
)

from .vs02_fixtures import (
    DOMAIN,
    GENERATION,
    NAMESPACE_ID,
    READ_ENDPOINT,
    RELEASE,
    SOURCE,
    bind,
    build_state,
    graph_target,
    lexicon_terms,
    reader,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch):
    """The server-side reader identity the online probe requires."""
    monkeypatch.setenv("COA_VS01_READER_USER", "coa-reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "unit-test-reader")


@pytest.fixture
def bound(tmp_path):
    """A state directory whose release is deployed and bound."""
    state = build_state(tmp_path)
    bind(state)
    return state


class TestDomainResolution:
    def test_a_registered_uuid_resolves_to_its_domain_key(self, bound):
        assert reader(bound).resolve_domain(NAMESPACE_ID) == DOMAIN

    def test_an_unregistered_uuid_is_unavailable(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).resolve_domain("11111111-1111-4111-8111-111111111111")
        assert caught.value.reason == "namespace_unregistered"

    def test_a_malformed_uuid_is_unavailable(self, bound):
        with pytest.raises(ModelUnavailableError):
            reader(bound).resolve_domain("not-a-uuid")


class TestEffectiveModel:
    def test_a_bound_deployment_reads_its_verified_model(self, bound):
        model = reader(bound).read(NAMESPACE_ID)

        assert (model.domain, model.graph_source, model.release) == (DOMAIN, SOURCE, RELEASE)
        assert model.generation == GENERATION
        assert model.target.database == "neo4j"
        assert model.read_endpoint == READ_ENDPOINT
        assert model.schema.nodes["SalesOrder"].fields["amount_cents"].unit == "cent"
        assert set(model.lexicon["terms"]) == set(lexicon_terms())

    def test_a_domain_without_a_configured_source_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound, sources={}).read(NAMESPACE_ID)
        assert caught.value.reason == "source_not_configured"

    def test_an_inactive_binding_is_refused(self, tmp_path):
        state = build_state(tmp_path)
        with pytest.raises(ModelUnavailableError) as caught:
            reader(state).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("binding:")

    def test_a_binding_for_another_source_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError):
            reader(bound, sources={DOMAIN: "other-source"}).read(NAMESPACE_ID)

    def test_a_disabled_graph_target_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound, target=graph_target(enabled=False)).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("target:")

    def test_a_target_for_another_generation_is_refused(self, bound):
        with pytest.raises(ModelUnavailableError):
            reader(bound, target=graph_target(generation="other-generation")).read(NAMESPACE_ID)

    def test_a_tampered_release_artifact_is_refused(self, bound):
        path = bound["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / MAPPING_ARTIFACT
        path.write_bytes(path.read_bytes() + b" ")
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_verify:")

    def test_a_missing_lexicon_is_refused(self, tmp_path):
        state = build_state(tmp_path, with_lexicon=False)
        bind(state)
        with pytest.raises(ModelUnavailableError) as caught:
            reader(state).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_missing_artifact:")

    def test_a_lexicon_from_another_release_is_refused(self, bound):
        path = bound["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / LEXICON_ARTIFACT
        lexicon = json.loads(path.read_bytes())
        lexicon["release"] = "A"
        path.write_bytes(json.dumps(lexicon, ensure_ascii=False).encode())
        # Rewriting the file breaks the manifest digest first, which is itself a refusal.
        with pytest.raises(ModelUnavailableError):
            reader(bound).read(NAMESPACE_ID)

    def test_a_deployment_that_moved_after_the_binding_is_refused(self, bound):
        with LocalControl(bound["database"], admin_operators=frozenset({"vs02-test"})) as control:
            seq = control.active(DOMAIN).update_seq
            control.set_active(DOMAIN, RELEASE, expected_seq=seq, operator="vs02-test", read_endpoint=READ_ENDPOINT)
        # Re-binding is what a new deployment would require; without it the read stops.
        with pytest.raises(ModelUnavailableError):
            reader(bound).read(NAMESPACE_ID)

    def test_reading_never_writes_the_control_library(self, bound):
        before = bound["database"].read_bytes()
        reader(bound).read(NAMESPACE_ID)
        assert bound["database"].read_bytes() == before


class TestIsolation:
    def test_a_second_domain_cannot_read_the_first_domains_model(self, bound):
        with pytest.raises(ModelUnavailableError):
            reader(bound).read("22222222-2222-4222-8222-222222222222")


def test_the_reader_needs_no_modelling_engine() -> None:
    """Serve must read a model without importing the ontology engine."""
    source = Path(ModelReader.__module__.replace(".", "/")).name
    text = Path(__file__).resolve().parents[2] / "src" / "coa_serve" / "tier2" / "cypher" / f"{source}.py"
    assert "coa_ontology" not in text.read_text()
