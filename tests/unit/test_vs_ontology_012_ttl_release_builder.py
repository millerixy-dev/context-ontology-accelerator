# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The engine-injected TTL release builder over the real manifest and prepare chain."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

# isort: off
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.ttl_release_builder import (  # noqa: E402
    BINDING_MANIFEST_ENV,
    TtlReleaseBuilderError,
    build_engine_release,
)
# isort: on

NS = "11111111-1111-4111-8111-111111111111"
SRC = "12345678-1234-4123-8123-123456789abc"
CODE = "S00017H"
CLASS = "https://example.com/coa#Patient"
PROPERTY = "https://example.com/coa#hasId"
ONTOLOGY_TTL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <https://example.com/coa#> .

ex:Patient a owl:Class ; rdfs:label "Patient" .
ex:hasId a owl:DatatypeProperty ; rdfs:domain ex:Patient ; rdfs:label "has id" .
"""
R2RML = f"""@prefix rr: <http://www.w3.org/ns/r2rml#> .
@prefix coa: <http://coa.amazon.com/vocab/coa#> .
@prefix ex: <https://example.com/coa#> .

<urn:map:{CODE}> a rr:TriplesMap ;
    rr:logicalTable [ rr:tableName "{CODE}" ] ;
    coa:datasourceId "{SRC}" ;
    coa:sourceSchema "sdm_gz" ;
    rr:subjectMap [ rr:class ex:Patient ] ;
    rr:predicateObjectMap [
        rr:objectMap [ rr:column "id" ] ;
        rr:predicate ex:hasId
    ] .
"""


def _candidate(**overrides):
    entry = {
        "namespaceId": NS,
        "sourceId": SRC,
        "code": CODE,
        "modelVersion": "v7",
        "tableId": f"sdm_gz.{CODE}",
        "primaryKey": ["id"],
        "foreignKeys": [],
        "proposalId": "p-1",
        "structuralFingerprint": "fp-1",
        "ontologyPrefix": "https://example.com/coa#",
        "subjectTemplate": f"https://example.com/coa/{CODE}/{{id}}",
        "approvedColumns": ["id"],
        "release": "r-7",
        "discoveryDigest": "dd-1",
    }
    entry.update(overrides)
    return entry


def _stage(tmp_path: Path, *, r2rml: str = R2RML) -> Path:
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "ontology.ttl").write_text(ONTOLOGY_TTL, encoding="utf-8")
    (staged / "mappings.r2rml").write_text(r2rml, encoding="utf-8")
    return staged


def _record(tmp_path: Path, *entries) -> Path:
    manifest_path = tmp_path / "bindings.json"
    manifest = BindingManifest(manifest_path)
    for entry in entries:
        manifest.record_candidate(entry)
    return manifest_path


def _build(tmp_path: Path, manifest_path: Path) -> Path:
    artifact_dir = tmp_path / "releases" / NS / "d-1"
    artifact_dir.mkdir(parents=True)
    build_engine_release(
        namespace=NS,
        version=2,
        deployment_id="d-1",
        staged_dir=_stage(tmp_path),
        artifact_dir=artifact_dir,
    )
    return artifact_dir


def test_the_single_candidate_builds_a_self_contained_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BINDING_MANIFEST_ENV, str(_record(tmp_path, _candidate())))
    artifact_dir = _build(tmp_path, tmp_path / "bindings.json")

    r2rml = (artifact_dir / "r2rml-mappings.ttl").read_text(encoding="utf-8")
    assert r2rml == (tmp_path / "staged" / "mappings.r2rml").read_text(encoding="utf-8")
    doc = json.loads((artifact_dir / "release.json").read_text(encoding="utf-8"))
    assert doc["namespaceId"] == NS and doc["domainKey"] == NS and doc["release"] == "r-7"
    assert doc["model"]["code"] == CODE and doc["model"]["classIri"] == CLASS
    entry = doc["graphs"][0]
    assert entry["file"] == "ontology.ttl"
    assert entry["sha256"] == hashlib.sha256((artifact_dir / "ontology.ttl").read_bytes()).hexdigest()
    assert entry["graphIri"] == f"https://coa.local/{NS}/{CODE}"


def test_an_unset_manifest_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BINDING_MANIFEST_ENV, raising=False)
    with pytest.raises(TtlReleaseBuilderError, match=BINDING_MANIFEST_ENV):
        _build(tmp_path, tmp_path / "bindings.json")


def test_a_namespace_without_a_candidate_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = _candidate(namespaceId="22222222-2222-4222-8222-222222222222")
    monkeypatch.setenv(BINDING_MANIFEST_ENV, str(_record(tmp_path, other)))
    with pytest.raises(TtlReleaseBuilderError, match="no reviewed SDM candidate"):
        _build(tmp_path, tmp_path / "bindings.json")


def test_multiple_candidates_refuse_the_single_model_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    second = _candidate(code="S00018J", sourceId="22345678-1234-4123-8123-123456789abc", tableId="sdm_gz.S00018J")
    monkeypatch.setenv(BINDING_MANIFEST_ENV, str(_record(tmp_path, _candidate(), second)))
    with pytest.raises(TtlReleaseBuilderError, match="2 reviewed candidates"):
        _build(tmp_path, tmp_path / "bindings.json")


def test_a_mapping_that_differs_from_the_approval_fails_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BINDING_MANIFEST_ENV, str(_record(tmp_path, _candidate(approvedColumns=["id", "name"]))))
    with pytest.raises(ValueError, match="approval"):
        _build(tmp_path, tmp_path / "bindings.json")
    assert not (tmp_path / "releases" / NS / "d-1" / "release.json").exists()
