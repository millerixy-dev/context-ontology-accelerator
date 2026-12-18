# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared assembly for VS02 Cypher tests: a temporary state directory whose
release B carries the S2 schema, mapping and the zh-CN query lexicon through
``release_files``, deployed and bound by a verification report.

The lexicon is read from the real delivered artifact under ``deploy/vs01/s2``,
not re-typed here, so the tests verify the bytes a deployment would ship.
"""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from typing import Any

import httpx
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
)

REPO = Path(__file__).resolve().parents[4]
S2_DIR = REPO / "deploy" / "vs01" / "s2"
FIXTURES_PATH = REPO / "packages" / "ontology-engine" / "tests" / "unit" / "vs01_fixtures.py"

NAMESPACE_ID = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"
DOMAIN = "retail"
SOURCE = "s2-neo4j"
GENERATION = "s2-batch-001"
OPERATOR = "vs02-test"
RELEASE = "B"
READ_ENDPOINT = "http://127.0.0.1:3031/coa/query"


def lexicon_bytes() -> bytes:
    """The delivered zh-CN lexicon artifact, as a release would carry it."""
    return (S2_DIR / LEXICON_ARTIFACT).read_bytes()


def lexicon_terms() -> dict[str, dict[str, str]]:
    """The delivered lexicon's term entries: business words to full IRIs."""
    return json.loads(lexicon_bytes())["terms"]


def graph_target(**overrides: Any) -> GraphTarget:
    """The operator-approved Neo4j target for the S2 graph source."""
    base = {
        "domain": DOMAIN,
        "graph_source": SOURCE,
        "database": "neo4j",
        "generation": GENERATION,
        "uri": "bolt://127.0.0.1:7687",
        "username": "vs01_reader",
        "password_env": "COA_VS01_GRAPH_PASSWORD",
        "timeout": 10,
        "enabled": True,
    }
    return GraphTarget(**{**base, **overrides})


def build_state(
    tmp_path: Path,
    *,
    with_lexicon: bool = True,
    omit: tuple[str, ...] = (),
) -> dict[str, Any]:
    """A temporary state directory with release B published and deployed.

    The release carries the S2 schema and mapping plus (optionally) the zh-CN
    lexicon through ``release_files``; every graph revision the manifest lists
    is a real saved revision, never a bare record. ``omit`` drops named
    release-local artifacts at build time, so the manifest stays atomic and the
    registered digest still matches — the gap is only caught when the model is
    read, never by a stale pointer.
    """
    from coa_ontology.local import CONTROL_DB_NAME, initialize_state

    state_dir = tmp_path / "state"
    initialize_state(state_dir, NAMESPACE_ID, DOMAIN, operator=OPERATOR)
    artifacts = LocalArtifacts(state_dir)
    database = state_dir / CONTROL_DB_NAME
    fixtures = runpy.run_path(str(FIXTURES_PATH))
    revisions, sources = fixtures["RELEASE_B_REVISIONS"], fixtures["RELEASE_B_SOURCES"]

    schema_bytes = (S2_DIR / SCHEMA_ARTIFACT).read_bytes()
    mapping_bytes = (S2_DIR / MAPPING_ARTIFACT).read_bytes()
    release_files: dict[str, bytes] = {SCHEMA_ARTIFACT: schema_bytes, MAPPING_ARTIFACT: mapping_bytes}
    if with_lexicon:
        release_files[LEXICON_ARTIFACT] = lexicon_bytes()
    for name in omit:
        release_files.pop(name, None)

    entries = []
    with LocalControl(database, admin_operators=frozenset({OPERATOR})) as control:
        for ontology_id, turtle in sources.items():
            iri = graph_iri_for(DOMAIN, ontology_id)
            control.register_ontology(DOMAIN, ontology_id, iri, operator=OPERATOR)
            artifacts.save_revision(DOMAIN, ontology_id, revisions[ontology_id], {"ontology.ttl": turtle})
            entries.append(GraphEntry(ontology_id, iri, revisions[ontology_id]))
        artifacts.write_release(DOMAIN, RELEASE, entries, release_files=release_files)
        digest = artifacts.manifest_sha256(DOMAIN, RELEASE)
        assert digest is not None
        rows = [ReleaseGraphRecord(DOMAIN, RELEASE, e.ontology_id, e.graph_iri, e.revision) for e in entries]
        control.register_release(DOMAIN, RELEASE, digest, operator=OPERATOR, graphs=rows)
        control.set_active(
            DOMAIN,
            RELEASE,
            expected_seq=0,
            operator=OPERATOR,
            dataset="vs02-slot",
            read_endpoint=READ_ENDPOINT,
        )

    return {
        "state": state_dir,
        "database": database,
        "schema": schema_bytes,
        "mapping": mapping_bytes,
        "entries": entries,
    }


def bind(state: dict[str, Any], *, generation: str = GENERATION) -> str:
    """Save and activate a passing verification report for the deployed release."""
    artifacts = LocalArtifacts(state["state"])
    schema = GraphSchema.model_validate_json(state["schema"])
    mapping = OntologyMapping.model_validate_json(state["mapping"])
    with LocalControl(state["database"], read_only=True) as control:
        evidence = validate_mapping(control, artifacts, DOMAIN, SOURCE, schema, mapping)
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


def probe_transport(
    *,
    fail_iris: tuple[str, ...] = (),
    status: int = 200,
    redirect: bool = False,
) -> httpx.MockTransport:
    """A fake Fuseki query endpoint for the online declaration probe.

    Answers ``boolean: true`` for every ASK unless the request touches a
    ``fail_iris`` IRI, in which case that declaration is answered ``false`` —
    the probe must refuse on it. ``redirect`` and ``status`` exercise the
    transport-level refusals instead.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if redirect:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:9/coa/query"})
        if status != 200:
            return httpx.Response(status)
        # The probe URL-encodes the ASK, so decode before matching an IRI.
        from urllib.parse import unquote

        body = unquote(request.content.decode("utf-8"))
        return httpx.Response(200, json={"boolean": all(iri not in body for iri in fail_iris)})

    return httpx.MockTransport(handler)


def reader(
    state: dict[str, Any],
    *,
    sources: dict[str, str] | None = None,
    target: GraphTarget | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ModelReader:
    """A ModelReader wired to the assembled state.

    The declaration probe is faked by default so unit tests never leave the
    process; pass ``transport`` to exercise probe refusals.
    """
    return ModelReader(
        state_dir=state["state"],
        query_sources={DOMAIN: SOURCE} if sources is None else sources,
        registry=GraphRegistry(targets=(target or graph_target(),)),
        probe_transport=transport if transport is not None else probe_transport(),
    )


def manifest_of(state: dict[str, Any]) -> dict[str, Any]:
    """The release manifest of release B as a plain dict."""
    artifacts = LocalArtifacts(state["state"])
    manifest = artifacts.read_release_manifest(DOMAIN, RELEASE)
    assert manifest is not None
    return manifest
