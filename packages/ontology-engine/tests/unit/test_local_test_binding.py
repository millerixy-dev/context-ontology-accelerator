# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable-test bindings and the formal entries' refusal of test evidence.

Group 3.4 (VS02): the formal ``resolve-graph`` / ``activate-graph`` entries
derive the expected proof digest from a validated operator ``ReadOnlyProof``
and compare it against the report's ``proof_sha256``. A report written with
the VS02 disposable-test sentinel can never satisfy that comparison — with
or without the test-binding marker, and even when the marker row is deleted
outright, which is exactly why deleting the marker cannot bypass formal
validation.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from coa_ontology.local import cli
from coa_ontology.local.control import LocalControl
from coa_ontology.local.graph_binding import (
    VerificationFacts,
    VerificationRecord,
    activate,
    save_verification,
)
from coa_ontology.local.graph_source import GraphRegistry, proof_digest
from coa_ontology.local.graph_verification import sha256
from coa_ontology.local.initialize import CONTROL_DB_NAME
from coa_ontology.local.lpg import GraphSchema, OntologyMapping, validate_mapping
from coa_ontology.local.test_binding import (
    TEST_PROOF_SHA256,
    TEST_SCOPE,
    TestBindingError,
    TestBindingRecord,
    TestRunContext,
    is_test_evidence,
    resolve_test_binding,
    save_test_binding,
)

from .test_local_deploy import DOMAIN
from .test_local_deploy import state as state
from .test_local_graph_verification import proof as proof
from .test_local_graph_verification import target as target
from .test_local_lpg import S2
from .test_local_lpg import active as active


def _report_for(active, target, proof_sha256: str) -> VerificationRecord:
    """A passing verification report for the active release, under the given proof."""
    root, artifacts, control = active
    schema = GraphSchema.model_validate_json((S2 / "lpg-schema.json").read_bytes())
    mapping = OntologyMapping.model_validate_json((S2 / "lpg-mapping.json").read_bytes())
    with LocalControl(root / CONTROL_DB_NAME, read_only=True) as reader:
        evidence = validate_mapping(reader, artifacts, DOMAIN, target.graph_source, schema, mapping)
    return VerificationRecord(
        mapping=evidence,
        facts=VerificationFacts(nodes=19, edges=20, findings=(), facts_sha256=sha256(b"facts")),
        schema_sha256=sha256((S2 / "lpg-schema.json").read_bytes()),
        mapping_sha256=sha256((S2 / "lpg-mapping.json").read_bytes()),
        import_mapping_version="s2-import-v1",
        import_mapping_sha256=sha256(b"import"),
        snapshot="s2",
        snapshot_sha256=sha256(b"snapshot"),
        generation=target.generation,
        batch="b1",
        proof_sha256=proof_sha256,
        seal_sha256=sha256(b"seal"),
    )


def _binding(report_digest: str) -> TestBindingRecord:
    return TestBindingRecord(
        report_digest=report_digest,
        scope=TEST_SCOPE,
        run_id="coa-vs02-run",
        container="coa-vs02-neo4j",
        volume="coa-vs02-data",
        database="neo4j",
        generation="g1",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def test_formal_resolve_rejects_test_evidence_with_or_without_the_marker(active, target, proof, tmp_path, capsys):
    """The formal entry compares proof digests; the test sentinel never matches."""
    root, _, _ = active
    database = root / CONTROL_DB_NAME
    record = _report_for(active, target, TEST_PROOF_SHA256)
    assert is_test_evidence(record)
    report = save_verification(database, record)
    activate(database, report, record, expected=None)
    save_test_binding(database, _binding(report))

    registry = tmp_path / "registry.json"
    registry.write_text(GraphRegistry(targets=(target,)).model_dump_json())
    proof_file = tmp_path / "proof.json"
    proof_file.write_text(proof.model_dump_json())
    scope = [
        "--domain",
        target.domain,
        "--graph-source",
        target.graph_source,
        "--generation",
        target.generation,
        "--registry",
        str(registry),
        "--proof",
        str(proof_file),
    ]

    # A valid formal proof still cannot resolve a test-evidence binding.
    assert cli.main(["--state", str(root), "resolve-graph", *scope]) == 2
    assert "proof_or_generation_changed" in capsys.readouterr().err

    # Deleting the marker does not help: the formal gate never read the marker.
    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM lpg_test_bindings")
    assert cli.main(["--state", str(root), "resolve-graph", *scope]) == 2
    assert "proof_or_generation_changed" in capsys.readouterr().err


def test_formal_resolve_accepts_the_report_of_its_own_proof(active, target, proof, tmp_path, capsys):
    """The control: the same entry resolves a report activated under this very proof."""
    root, _, _ = active
    database = root / CONTROL_DB_NAME
    record = _report_for(active, target, proof_digest(proof))
    assert not is_test_evidence(record)
    report = save_verification(database, record)
    activate(database, report, record, expected=None)

    registry = tmp_path / "registry.json"
    registry.write_text(GraphRegistry(targets=(target,)).model_dump_json())
    proof_file = tmp_path / "proof.json"
    proof_file.write_text(proof.model_dump_json())
    scope = [
        "--domain",
        target.domain,
        "--graph-source",
        target.graph_source,
        "--generation",
        target.generation,
        "--registry",
        str(registry),
        "--proof",
        str(proof_file),
    ]
    capsys.readouterr()
    assert cli.main(["--state", str(root), "resolve-graph", *scope]) == 0
    assert json.loads(capsys.readouterr().out)["report"] == report


def test_resolve_test_binding_matches_only_the_pinned_run(active, target, proof, tmp_path):
    """The marker table itself: item-by-item context matching, expiry, tamper."""
    root, _, _ = active
    database = root / CONTROL_DB_NAME
    binding = _binding(sha256(b"r"))
    save_test_binding(database, binding)
    context = TestRunContext(
        run_id="coa-vs02-run", container="coa-vs02-neo4j", volume="coa-vs02-data", database="neo4j", generation="g1"
    )
    assert resolve_test_binding(database, binding.report_digest, context) == binding

    with pytest.raises(TestBindingError, match="missing"):
        resolve_test_binding(database, sha256(b"other"), context)
    with pytest.raises(TestBindingError, match="run_mismatch"):
        resolve_test_binding(
            database,
            binding.report_digest,
            context.model_copy(update={"run_id": "coa-vs02-other-run"}),
        )
    with sqlite3.connect(database) as connection:
        row = connection.execute("SELECT record FROM lpg_test_bindings").fetchone()
        connection.execute("UPDATE lpg_test_bindings SET record = ?", (row[0].replace("coa-vs02-run", "intruder"),))
    with pytest.raises(TestBindingError, match="tampered"):
        resolve_test_binding(database, binding.report_digest, context)
