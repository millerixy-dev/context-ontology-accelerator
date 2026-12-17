# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Store verification records separately from the active LPG pointer."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .graph_source import GraphSourceError
from .graph_verification import VerificationFacts, sha256
from .lpg import MappingEvidence, _Contract

_DDL = """
CREATE TABLE IF NOT EXISTS lpg_verifications (
    id TEXT PRIMARY KEY, evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lpg_active (
    domain TEXT NOT NULL, source TEXT NOT NULL, verification TEXT NOT NULL
        REFERENCES lpg_verifications(id),
    PRIMARY KEY (domain, source)
);
"""


class VerificationRecord(_Contract):
    """A local report that can be audited without disclosing credentials or graph data."""

    mapping: MappingEvidence
    facts: VerificationFacts
    schema_sha256: str
    mapping_sha256: str
    import_mapping_version: str
    import_mapping_sha256: str
    snapshot: str
    snapshot_sha256: str
    generation: str
    batch: str
    proof_sha256: str
    seal_sha256: str

    def digest(self) -> str:
        """Stable report identity; equivalent reconstruction yields the same report."""
        return sha256(self.model_dump_json().encode())


def save_verification(database: Path, record: VerificationRecord) -> str:
    """Append an immutable verification report idempotently."""
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript(_DDL)
        connection.execute(
            "INSERT OR IGNORE INTO lpg_verifications(id, evidence) VALUES (?, ?)",
            (record.digest(), record.model_dump_json()),
        )
    return record.digest()


def _load(connection: sqlite3.Connection, report_id: str) -> VerificationRecord:
    row = connection.execute("SELECT evidence FROM lpg_verifications WHERE id = ?", (report_id,)).fetchone()
    if row is None:
        raise GraphSourceError("binding.report_missing")
    record = VerificationRecord.model_validate_json(row[0])
    if record.digest() != report_id:
        raise GraphSourceError("binding.report_digest")
    return record


def _check_current(connection: sqlite3.Connection, record: VerificationRecord) -> None:
    mapping = record.mapping
    current = connection.execute(
        "SELECT s.active_release, s.update_seq, r.manifest_sha256 FROM namespace_state s "
        "JOIN releases r ON r.domain_key = s.domain_key AND r.release = s.active_release WHERE s.domain_key = ?",
        (mapping.domain,),
    ).fetchone()
    if current != (mapping.release, mapping.deployment_seq, mapping.manifest_sha256):
        raise GraphSourceError("binding.deployment_changed")


def activate(database: Path, report_id: str, confirmed: VerificationRecord, expected: str | None) -> None:
    """Activate a rechecked passing report if both pointers still match."""
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        saved = _load(connection, report_id)
        if saved != confirmed or saved.facts.findings:
            raise GraphSourceError("binding.verification_changed_or_failed")
        _check_current(connection, saved)
        domain, source = saved.mapping.domain, saved.mapping.graph_source
        row = connection.execute(
            "SELECT verification FROM lpg_active WHERE domain = ? AND source = ?", (domain, source)
        ).fetchone()
        if (row[0] if row else None) != expected:
            raise GraphSourceError("binding.concurrent_activation")
        connection.execute(
            "INSERT INTO lpg_active VALUES (?, ?, ?) ON CONFLICT (domain, source) "
            "DO UPDATE SET verification = excluded.verification",
            (domain, source, report_id),
        )


def resolve(database: Path, domain: str, source: str) -> VerificationRecord:
    """Read the active report at one SQLite snapshot, checking the deployment pointer."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection, connection:
        connection.execute("BEGIN")
        try:
            row = connection.execute(
                "SELECT verification FROM lpg_active WHERE domain = ? AND source = ?", (domain, source)
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            raise GraphSourceError("binding.inactive") from None
        if row is None:
            raise GraphSourceError("binding.inactive")
        record = _load(connection, row[0])
        if (record.mapping.domain, record.mapping.graph_source) != (domain, source) or record.facts.findings:
            raise GraphSourceError("binding.invalid_report")
        _check_current(connection, record)
        return record
