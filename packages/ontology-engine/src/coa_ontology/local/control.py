# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite control library for the local ontology lifecycle (VS01).

Records the public-UUID ↔ domain-key registration, the per-domain named-graph
registrations, release manifests and the per-domain ACTIVE deployment pointer.

The library stores control data only: no credentials, no business instances,
no ontology content. Authorization is caller-supplied: mutating operations
require an operator named in ``admin_operators``; reads never do.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from coa_common import validate_namespace_name

# Same shape as the Smithy ``Uuid`` constraint (common.smithy): lowercase UUID v4.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_RELEASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_GRAPH_IRI_RE = re.compile(r"^https?://[^\s\"<>]+$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS namespaces (
    uuid TEXT PRIMARY KEY,
    domain_key TEXT NOT NULL UNIQUE,
    registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS ontologies (
    domain_key TEXT NOT NULL,
    ontology_id TEXT NOT NULL,
    graph_iri TEXT NOT NULL,
    UNIQUE (domain_key, ontology_id),
    UNIQUE (domain_key, graph_iri),
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
CREATE TABLE IF NOT EXISTS releases (
    domain_key TEXT NOT NULL,
    release TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (domain_key, release),
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
CREATE TABLE IF NOT EXISTS namespace_state (
    domain_key TEXT PRIMARY KEY,
    active_release TEXT,
    update_seq INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
CREATE TABLE IF NOT EXISTS deployments (
    domain_key TEXT NOT NULL,
    release TEXT NOT NULL,
    update_seq INTEGER NOT NULL,
    deployed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
"""


class ControlConflictError(Exception):
    """A registration or conditional update conflicts with an existing record."""


class UnauthorizedOperatorError(Exception):
    """The operator is not among this control store's authorized administrators."""


class UnknownNamespaceError(Exception):
    """No namespace is registered for the given UUID or domain key."""


@dataclass(frozen=True)
class NamespaceRecord:
    """One registered business domain: public UUID and local domain key."""

    uuid: str
    domain_key: str


@dataclass(frozen=True)
class OntologyRecord:
    """One registered ontology: its ID and its stable named-graph IRI."""

    domain_key: str
    ontology_id: str
    graph_iri: str


@dataclass(frozen=True)
class ActiveDeployment:
    """The domain's current pointer state: active release and update sequence."""

    domain_key: str
    active_release: str | None
    update_seq: int


def validate_public_uuid(value: str) -> None:
    """Raise ``ValueError`` unless *value* is a lowercase UUID v4 (the Smithy ``Uuid`` shape)."""
    if not _UUID_RE.fullmatch(value):
        raise ValueError(f"Invalid public namespace UUID {value!r}: must be a lowercase UUID v4")


def validate_release_name(value: str) -> None:
    """Raise ``ValueError`` unless *value* is a safe single-segment release name."""
    if value in {".", ".."} or not _RELEASE_RE.fullmatch(value):
        raise ValueError(f"Invalid release name {value!r}")


def _validate_graph_iri(value: str) -> None:
    if not _GRAPH_IRI_RE.fullmatch(value):
        raise ValueError(f"Invalid graph IRI {value!r}: must be an absolute http(s) IRI")


class LocalControl:
    """SQLite-backed control store for one ``<state>`` directory.

    The store is opened (creating the schema on first use) with the authorized
    administrator names; every mutation then names its operator. Reopening the
    same file keeps all records: restarts, publishes and rollbacks reuse them.
    """

    def __init__(self, path: Path | str, *, admin_operators: frozenset[str] = frozenset()) -> None:
        """Open (or create) the control database at *path*.

        Args:
            path: filesystem path of ``control.sqlite3`` (parent directory must exist).
            admin_operators: operator names allowed to mutate registrations and pointers.
        """
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(_SCHEMA)
        self._admins = admin_operators

    # ── lifecycle ────────────────────────────────────────────────────────────

    def close(self) -> None:
        """Close the underlying connection (safe to call twice)."""
        self._db.close()

    def __enter__(self) -> LocalControl:
        """Return this store for use in a ``with`` block."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the connection when the ``with`` block ends."""
        self.close()

    # ── authorization ─────────────────────────────────────────────────────────

    def _require_admin(self, operator: str) -> None:
        if operator not in self._admins:
            raise UnauthorizedOperatorError(f"Operator {operator!r} is not an authorized administrator")

    def _require_domain(self, domain_key: str) -> None:
        row = self._db.execute("SELECT 1 FROM namespaces WHERE domain_key = ?", (domain_key,)).fetchone()
        if row is None:
            raise UnknownNamespaceError(f"No namespace registered for domain key {domain_key!r}")

    # ── namespace registration (VS01 design §Namespace 标识与登记) ────────────

    def register_namespace(self, namespace_uuid: str, domain_key: str, *, operator: str) -> None:
        """Register the public UUID ↔ domain-key pair; idempotent per identical pair.

        Re-registering the same pair keeps the original record. When either side
        is already bound to another value the transaction fails and the existing
        mapping and deployment pointer are left untouched.
        """
        validate_public_uuid(namespace_uuid)
        validate_namespace_name(domain_key)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._db.execute(
                "SELECT domain_key FROM namespaces WHERE uuid = ?", (namespace_uuid,)
            ).fetchone()
            if existing is not None:
                if existing["domain_key"] == domain_key:
                    self._db.execute("COMMIT")
                    return
                raise ControlConflictError(
                    f"UUID {namespace_uuid} is already bound to domain key {existing['domain_key']!r}"
                )
            taken = self._db.execute("SELECT uuid FROM namespaces WHERE domain_key = ?", (domain_key,)).fetchone()
            if taken is not None:
                raise ControlConflictError(f"Domain key {domain_key!r} is already bound to UUID {taken['uuid']}")
            self._db.execute("INSERT INTO namespaces (uuid, domain_key) VALUES (?, ?)", (namespace_uuid, domain_key))
            self._db.execute(
                "INSERT OR IGNORE INTO namespace_state (domain_key, active_release, update_seq) VALUES (?, NULL, 0)",
                (domain_key,),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def resolve_namespace(self, namespace_uuid: str) -> NamespaceRecord | None:
        """Return the registration for a public UUID, or None when it is not registered."""
        validate_public_uuid(namespace_uuid)
        row = self._db.execute("SELECT uuid, domain_key FROM namespaces WHERE uuid = ?", (namespace_uuid,)).fetchone()
        return NamespaceRecord(uuid=row["uuid"], domain_key=row["domain_key"]) if row else None

    # ── ontology and named-graph registration ─────────────────────────────────

    def register_ontology(self, domain_key: str, ontology_id: str, graph_iri: str, *, operator: str) -> None:
        """Bind one ontology ID to its stable graph IRI inside a domain; idempotent per pair.

        The ontology ID must be a single safe path segment and the graph IRI an
        absolute http(s) IRI; both are unique per domain. Conflicts fail the
        transaction without touching existing registrations.
        """
        validate_namespace_name(domain_key)
        validate_namespace_name(ontology_id)
        _validate_graph_iri(graph_iri)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            existing = self._db.execute(
                "SELECT graph_iri FROM ontologies WHERE domain_key = ? AND ontology_id = ?", (domain_key, ontology_id)
            ).fetchone()
            if existing is not None:
                if existing["graph_iri"] == graph_iri:
                    self._db.execute("COMMIT")
                    return
                raise ControlConflictError(
                    f"Ontology {ontology_id!r} in {domain_key!r} is already bound to {existing['graph_iri']!r}"
                )
            taken = self._db.execute(
                "SELECT ontology_id FROM ontologies WHERE domain_key = ? AND graph_iri = ?", (domain_key, graph_iri)
            ).fetchone()
            if taken is not None:
                raise ControlConflictError(
                    f"Graph IRI {graph_iri!r} in {domain_key!r} is already taken by ontology {taken['ontology_id']!r}"
                )
            self._db.execute(
                "INSERT INTO ontologies (domain_key, ontology_id, graph_iri) VALUES (?, ?, ?)",
                (domain_key, ontology_id, graph_iri),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def ontologies(self, domain_key: str) -> list[OntologyRecord]:
        """List the domain's registered ontologies in ontology-ID order."""
        rows = self._db.execute(
            "SELECT domain_key, ontology_id, graph_iri FROM ontologies WHERE domain_key = ? ORDER BY ontology_id",
            (domain_key,),
        ).fetchall()
        return [OntologyRecord(**dict(row)) for row in rows]

    # ── release registration ──────────────────────────────────────────────────

    def register_release(self, domain_key: str, release: str, manifest_sha256: str, *, operator: str) -> None:
        """Record a release manifest digest; idempotent per identical digest, never overwritten."""
        validate_namespace_name(domain_key)
        validate_release_name(release)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            existing = self._db.execute(
                "SELECT manifest_sha256 FROM releases WHERE domain_key = ? AND release = ?", (domain_key, release)
            ).fetchone()
            if existing is not None:
                if existing["manifest_sha256"] == manifest_sha256:
                    self._db.execute("COMMIT")
                    return
                raise ControlConflictError(
                    f"Release {release!r} of {domain_key!r} is already registered with a different manifest"
                )
            self._db.execute(
                "INSERT INTO releases (domain_key, release, manifest_sha256) VALUES (?, ?, ?)",
                (domain_key, release, manifest_sha256),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def release_digest(self, domain_key: str, release: str) -> str | None:
        """Return the registered manifest digest, or None when the release is not registered."""
        row = self._db.execute(
            "SELECT manifest_sha256 FROM releases WHERE domain_key = ? AND release = ?", (domain_key, release)
        ).fetchone()
        return row["manifest_sha256"] if row else None

    # ── ACTIVE pointer with optimistic concurrency ───────────────────────────

    def active(self, domain_key: str) -> ActiveDeployment | None:
        """Return the domain's current pointer (active release may be None before first deploy)."""
        row = self._db.execute(
            "SELECT active_release, update_seq FROM namespace_state WHERE domain_key = ?", (domain_key,)
        ).fetchone()
        if row is None:
            return None
        return ActiveDeployment(
            domain_key=domain_key, active_release=row["active_release"], update_seq=row["update_seq"]
        )

    def set_active(self, domain_key: str, release: str, *, expected_seq: int, operator: str) -> int:
        """Conditionally switch the domain's ACTIVE release and advance the update sequence.

        The update succeeds only when the current sequence equals *expected_seq*;
        otherwise ``ControlConflictError`` is raised and the existing pointer,
        sequence and history are preserved (no partial overwrite).
        """
        validate_namespace_name(domain_key)
        validate_release_name(release)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            cursor = self._db.execute(
                "UPDATE namespace_state SET active_release = ?, update_seq = update_seq + 1 "
                "WHERE domain_key = ? AND update_seq = ?",
                (release, domain_key, expected_seq),
            )
            if cursor.rowcount != 1:
                current = self.active(domain_key)
                raise ControlConflictError(
                    f"Conditional switch for {domain_key!r} failed: expected seq {expected_seq}, "
                    f"current is {None if current is None else current.update_seq}"
                )
            new_seq = expected_seq + 1
            self._db.execute(
                "INSERT INTO deployments (domain_key, release, update_seq) VALUES (?, ?, ?)",
                (domain_key, release, new_seq),
            )
            self._db.execute("COMMIT")
            return new_seq
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
