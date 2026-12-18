# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable-test bindings in the control store: test evidence, never formal.

Group 3.4: the binding pins the run identifier, container, volume, database
and generation to the verification report's digest, with a fixed
``disposable-test-state`` scope. A missing binding, a copied state directory,
a tampered row or an expired run is a refusal — and formal evidence checks
(the proof-digest comparison of ``resolve-graph`` / ``activate-graph``) never
consult the marker, so deleting it cannot turn test evidence formal either.
"""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from coa_model_runtime import (
    TEST_PROOF_SHA256,
    TEST_SCOPE,
    TestBindingError,
    TestBindingRecord,
    is_test_evidence,
    resolve_test_binding,
    save_test_binding,
    sha256,
)

from .vs02_fixtures import RUN_ID, disposable_binding, run_context

REPORT = sha256(b"report-of-this-run")


@pytest.fixture
def control(tmp_path):
    return tmp_path / "control.sqlite3"


@pytest.fixture
def saved(control):
    record = disposable_binding(REPORT)
    save_test_binding(control, record)
    return record


def test_roundtrip_returns_the_bound_record(control, saved):
    assert resolve_test_binding(control, REPORT, run_context()) == saved


def test_saving_is_idempotent_but_refuses_conflicts(control, saved):
    save_test_binding(control, saved)
    changed = disposable_binding(REPORT, run_context(run_id="coa-vs02-other-run"))
    with pytest.raises(TestBindingError, match="report_conflict"):
        save_test_binding(control, changed)


def test_the_scope_marker_is_fixed(control):
    """Only ``disposable-test-state`` parses — the scope cannot be edited into anything else."""
    for scope in ("production", "formal", ""):
        with pytest.raises(Exception):  # noqa: B017 - pydantic refuses any other scope
            TestBindingRecord(
                report_digest=REPORT,
                scope=scope,  # type: ignore[arg-type]
                run_id=run_context().run_id,
                container=run_context().container,
                volume=run_context().volume,
                database="neo4j",
                generation="s2-batch-001",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )


def test_missing_binding_or_store_is_refused(tmp_path, saved):
    empty = tmp_path / "another-store.sqlite3"
    empty.touch()  # a store that exists but holds no test binding at all
    with pytest.raises(TestBindingError, match="missing"):
        resolve_test_binding(empty, REPORT, run_context())
    with pytest.raises(TestBindingError, match="store_unreadable"):
        resolve_test_binding(tmp_path / "nowhere.sqlite3", REPORT, run_context())


def test_tampered_row_is_refused(control, saved):
    with sqlite3.connect(control) as connection:
        row = connection.execute("SELECT record FROM lpg_test_bindings").fetchone()
        connection.execute(
            "UPDATE lpg_test_bindings SET record = ?",
            (row[0].replace(f'"{RUN_ID}"', '"intruder"'),),
        )
    with pytest.raises(TestBindingError, match="tampered"):
        resolve_test_binding(control, REPORT, run_context())


def test_scope_marker_cannot_be_removed(control, saved):
    with sqlite3.connect(control) as connection:
        row = connection.execute("SELECT record FROM lpg_test_bindings").fetchone()
        connection.execute(
            "UPDATE lpg_test_bindings SET record = ?",
            (row[0].replace(f'"{TEST_SCOPE}"', '"production"'),),
        )
    with pytest.raises(TestBindingError, match="tampered"):
        resolve_test_binding(control, REPORT, run_context())


@pytest.mark.parametrize(
    "override",
    [
        {"run_id": "coa-vs02-other-run"},
        {"container": "coa-vs01-retail-neo4j"},
        {"volume": "coa-vs01-retail-data"},
        {"database": "sales"},
        {"generation": "s2-batch-002"},
    ],
)
def test_copied_or_foreign_targets_are_refused(control, saved, override):
    with pytest.raises(TestBindingError, match="run_mismatch"):
        resolve_test_binding(control, REPORT, run_context(**override))


def test_expired_run_is_refused(control):
    past = datetime.now(UTC) - timedelta(hours=2)
    save_test_binding(control, disposable_binding(REPORT, expires_at=past + timedelta(hours=1)))
    with pytest.raises(TestBindingError, match="expired"):
        resolve_test_binding(control, REPORT, run_context(), now=past + timedelta(hours=2))


def test_the_binding_of_another_report_is_missing(control, saved):
    with pytest.raises(TestBindingError, match="missing"):
        resolve_test_binding(control, sha256(b"another-report"), run_context())


def test_test_proof_sentinel_marks_test_evidence():
    """Reports carrying the disposable-test proof are test evidence, wherever they were made."""
    from coa_model_runtime import MappingEvidence, VerificationFacts, VerificationRecord

    def record_with(proof: str) -> VerificationRecord:
        evidence = MappingEvidence(
            domain="retail",
            graph_source="s2-neo4j",
            release="B",
            deployment_seq=1,
            manifest_sha256=sha256(b"manifest"),
            schema_version="s2-v1",
            mapping_version="s2-b-v1",
            terms=(),
        )
        facts = VerificationFacts(nodes=0, edges=0, findings=(), facts_sha256=sha256(b"facts"))
        return VerificationRecord(
            mapping=evidence,
            facts=facts,
            schema_sha256="a",
            mapping_sha256="b",
            import_mapping_version="s2-import-v1",
            import_mapping_sha256="c",
            snapshot="snapshot",
            snapshot_sha256="d",
            generation="s2-batch-001",
            batch="batch-001",
            proof_sha256=proof,
            seal_sha256="f",
        )

    assert is_test_evidence(record_with(TEST_PROOF_SHA256))
    assert not is_test_evidence(record_with(sha256(b"a-formal-proof")))
