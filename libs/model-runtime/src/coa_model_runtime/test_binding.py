# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable-test bindings: test evidence in the control store, never formal.

VS02's local M2 rehearsal binds a *disposable* graph into the control store so
the real query chain can run against a real sealed database. That binding is
test evidence, and this module keeps it unmistakably separate from formal
activations:

* A test binding is a row in its own ``lpg_test_bindings`` table, keyed by the
  digest of the verification report it belongs to, with a fixed
  ``scope=disposable-test-state`` marker plus the run identifier, target
  container, volume, database and graph generation of exactly one run.
* :func:`resolve_test_binding` accepts the record only when every pinned item
  matches the run context the calling fixture itself holds, and only before
  the run's expiry. A missing row, a copied state directory, a tampered row or
  an expired run is a refusal.
* Formal paths never consult this table, and test records carry the
  fixed test-only read-only proof sentinel, which no operator-supplied
  ``ReadOnlyProof`` digest can match: deleting the marker cannot turn test
  evidence into a formal activation (``resolve-graph`` / ``activate-graph``
  re-derive the proof digest and compare it against the report).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, StringConstraints

from .graph_binding import VerificationRecord
from .graph_verification import sha256
from .lpg import Version, _Contract

# The scope marker of every test binding. A formal registration can never
# carry it, and a test binding without it is not a test binding.
TEST_SCOPE = "disposable-test-state"

# The digest VS01/VS02 test tooling records as the read-only proof of a
# disposable, database-level sealed Community container. The formal activation
# path derives its proof digest from a validated ``ReadOnlyProof`` instead.
TEST_PROOF_SHA256 = sha256(b"test-only: database read-only")

Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]

_DDL = """
CREATE TABLE IF NOT EXISTS lpg_test_bindings (
    report_digest TEXT PRIMARY KEY,
    record_digest TEXT NOT NULL,
    record TEXT NOT NULL
);
"""


class TestBindingError(ValueError):
    """A disposable-test binding is missing, stale, tampered or mismatched."""

    __test__ = False  # not a pytest test class, despite the name


class TestBindingRecord(_Contract):
    """One run's test binding of a verification report to its disposable target."""

    __test__ = False  # not a pytest test class, despite the name

    report_digest: Sha256
    scope: Literal["disposable-test-state"]
    run_id: Identifier
    container: Identifier
    volume: Identifier
    database: Version
    generation: Version
    expires_at: AwareDatetime

    def digest(self) -> str:
        """Stable record identity; a changed field breaks the stored digest."""
        return sha256(self.model_dump_json().encode())


class TestRunContext(_Contract):
    """The run context the fixture itself holds: what "this run" means here.

    The fixture that loaded the disposable container is the only source of
    these values. A state directory copied from another run, or a report bound
    to some other container, fails the item-by-item comparison.
    """

    __test__ = False  # not a pytest test class, despite the name

    run_id: Identifier
    container: Identifier
    volume: Identifier
    database: Version
    generation: Version


def is_test_evidence(record: VerificationRecord) -> bool:
    """Whether a verification report was produced with the test-only proof."""
    return record.proof_sha256 == TEST_PROOF_SHA256


def save_test_binding(database: Path, record: TestBindingRecord) -> None:
    """Store one test binding, refusing to overwrite a different record.

    Re-saving the identical record is idempotent; saving a changed record for
    the same report digest is a conflict, not an update — the report the
    binding hangs from is immutable.
    """
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript(_DDL)
        digest = record.digest()
        row = connection.execute(
            "SELECT record_digest FROM lpg_test_bindings WHERE report_digest = ?",
            (record.report_digest,),
        ).fetchone()
        if row is not None and row[0] != digest:
            raise TestBindingError("test_binding.report_conflict")
        connection.execute(
            "INSERT INTO lpg_test_bindings VALUES (?, ?, ?) ON CONFLICT(report_digest) DO NOTHING",
            (record.report_digest, digest, record.model_dump_json()),
        )


def resolve_test_binding(
    database: Path,
    report_digest: str,
    context: TestRunContext,
    *,
    now: datetime | None = None,
) -> TestBindingRecord:
    """Return the test binding of ``report_digest`` if it matches this run exactly.

    Raises:
        TestBindingError: No binding exists for the report, the stored record was
            tampered with, the run has expired, or any pinned item (run, container,
            volume, database, generation) differs from the context the fixture
            holds — including a state directory copied from another run.
    """
    moment = now or datetime.now(UTC)
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            try:
                row = connection.execute(
                    "SELECT record_digest, record FROM lpg_test_bindings WHERE report_digest = ?",
                    (report_digest,),
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc):
                    raise TestBindingError("test_binding.missing") from None
                raise
    except sqlite3.Error as exc:
        raise TestBindingError("test_binding.store_unreadable") from exc
    if row is None:
        raise TestBindingError("test_binding.missing")
    try:
        record = TestBindingRecord.model_validate_json(row[1])
    except ValueError as exc:
        raise TestBindingError("test_binding.tampered") from exc
    if record.digest() != row[0]:
        raise TestBindingError("test_binding.tampered")
    if record.scope != TEST_SCOPE:
        raise TestBindingError("test_binding.tampered")
    if moment >= record.expires_at:
        raise TestBindingError("test_binding.expired")
    pinned = (record.run_id, record.container, record.volume, record.database, record.generation)
    held = (context.run_id, context.container, context.volume, context.database, context.generation)
    if pinned != held:
        raise TestBindingError("test_binding.run_mismatch")
    return record
