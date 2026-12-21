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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from coa_common import validate_namespace_name

# Same shape as the Smithy ``Uuid`` constraint (common.smithy): lowercase UUID v4.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_RELEASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REVISION_RE = re.compile(r"^v[0-9]+$")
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
CREATE TABLE IF NOT EXISTS release_graphs (
    domain_key TEXT NOT NULL,
    release TEXT NOT NULL,
    ontology_id TEXT NOT NULL,
    graph_iri TEXT NOT NULL,
    revision TEXT NOT NULL,
    UNIQUE (domain_key, release, ontology_id),
    UNIQUE (domain_key, release, graph_iri),
    FOREIGN KEY (domain_key, release) REFERENCES releases (domain_key, release)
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
    dataset TEXT,
    read_endpoint TEXT,
    deployed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
CREATE TABLE IF NOT EXISTS graph_bindings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain_key TEXT NOT NULL,
    graph_source_id TEXT NOT NULL,
    release TEXT NOT NULL,
    update_seq INTEGER NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (domain_key) REFERENCES namespaces (domain_key)
);
"""

# Columns added after the first schema version. A state directory created by an
# earlier build keeps its rows; the missing columns are added in place rather
# than forcing the operator to discard a control library.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("deployments", "dataset", "TEXT"),
    ("deployments", "read_endpoint", "TEXT"),
    ("releases", "retired_at", "TEXT"),
)


class ControlConflictError(Exception):
    """A registration or conditional update conflicts with an existing record."""


class UnauthorizedOperatorError(Exception):
    """The operator is not among this control store's authorized administrators."""


class UnknownNamespaceError(Exception):
    """No namespace is registered for the given UUID or domain key."""


class UnknownOntologyError(Exception):
    """The domain has no registration for the given ontology ID."""


class UnknownReleaseError(Exception):
    """The domain has no registration for the given release."""


class ReleaseRetiredError(Exception):
    """The release was retired and may no longer become ACTIVE."""


class UnknownBindingError(Exception):
    """No graph binding is recorded for the given graph source."""


class BindingVersionMismatchError(Exception):
    """The recorded binding only matches a deployment that is no longer ACTIVE."""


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


@dataclass(frozen=True)
class ReleaseGraphRecord:
    """One named graph inside a registered release."""

    domain_key: str
    release: str
    ontology_id: str
    graph_iri: str
    revision: str


@dataclass(frozen=True)
class DeploymentRecord:
    """One entry of the deployment history."""

    domain_key: str
    release: str
    update_seq: int
    dataset: str | None
    read_endpoint: str | None
    deployed_at: str


@dataclass(frozen=True)
class GraphBindingRecord:
    """One recorded graph binding: which deployment version it was verified against.

    The record carries no credential, no connection string and no business
    instance. It only states that a graph source was verified against one
    specific deployment, so a later deployment can invalidate it.
    """

    domain_key: str
    graph_source_id: str
    release: str
    update_seq: int
    recorded_at: str


def validate_public_uuid(value: str) -> None:
    """Raise ``ValueError`` unless *value* is a lowercase UUID v4 (the Smithy ``Uuid`` shape)."""
    if not _UUID_RE.fullmatch(value):
        raise ValueError(f"Invalid public namespace UUID {value!r}: must be a lowercase UUID v4")


def validate_release_name(value: str) -> None:
    """Raise ``ValueError`` unless *value* is a safe single-segment release name."""
    if value in {".", ".."} or not _RELEASE_RE.fullmatch(value):
        raise ValueError(f"Invalid release name {value!r}")


def validate_revision_name(value: str) -> None:
    """Raise ``ValueError`` unless *value* is a revision name of the form ``v<n>``."""
    if not _REVISION_RE.fullmatch(value):
        raise ValueError(f"Invalid revision name {value!r}: must match ^v[0-9]+$")


def _validate_graph_iri(value: str) -> None:
    if not _GRAPH_IRI_RE.fullmatch(value):
        raise ValueError(f"Invalid graph IRI {value!r}: must be an absolute http(s) IRI")


class LocalControl:
    """SQLite-backed control store for one ``<state>`` directory.

    The store is opened (creating the schema on first use) with the authorized
    administrator names; every mutation then names its operator. Reopening the
    same file keeps all records: restarts, publishes and rollbacks reuse them.
    """

    def __init__(
        self, path: Path | str, *, admin_operators: frozenset[str] = frozenset(), read_only: bool = False
    ) -> None:
        """Open (or create) the control database at *path*.

        Args:
            path: filesystem path of ``control.sqlite3`` (parent directory must exist).
            admin_operators: operator names allowed to mutate registrations and pointers.
            read_only: open an existing database without creating or migrating the schema.
        """
        target = Path(path).resolve().as_uri() + "?mode=ro" if read_only else str(path)
        self._db = sqlite3.connect(target, uri=read_only, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        if not read_only:
            self._db.executescript(_SCHEMA)
            self._migrate()
        self._admins = admin_operators

    def _migrate(self) -> None:
        """Add columns introduced after the first schema version, keeping existing rows."""
        for table, column, column_type in _MIGRATIONS:
            existing = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in existing:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")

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

    def require_admin(self, operator: str) -> None:
        """Raise ``UnauthorizedOperatorError`` unless *operator* may mutate this store.

        Callers that write somewhere else before touching the control library
        (a deployment slot, for instance) use this to refuse an unauthorized
        operator before the first write, so a refused operation leaves no trace.
        """
        self._require_admin(operator)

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

        The ontology ID is a stable business identifier (possibly a URN) and
        the graph IRI an absolute http(s) IRI; both are unique per domain.
        Conflicts fail the transaction without touching existing registrations.
        """
        validate_namespace_name(domain_key)
        if not isinstance(ontology_id, str) or not ontology_id:
            raise ValueError("ontologyId must be a non-empty string")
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

    def register_release(
        self,
        domain_key: str,
        release: str,
        manifest_sha256: str,
        *,
        operator: str,
        graphs: Sequence[ReleaseGraphRecord] | None = None,
    ) -> None:
        """Record a release manifest digest and its graph entries; idempotent, never overwritten.

        Args:
            domain_key: registered local domain key.
            release: release name.
            manifest_sha256: digest of the release's ``manifest.json``.
            operator: authorized administrator performing the registration.
            graphs: the release's named-graph entries. Each ontology must already
                be registered in the domain and its graph IRI must match that
                registration, so a release can never rebind a graph name. Omit it
                only for a digest-only registration.

        Raises:
            ControlConflictError: the release is already registered with a
                different manifest, or a graph entry conflicts with an existing one.
            UnknownOntologyError: a graph entry names an unregistered ontology, or
                its graph IRI differs from the registered one.
        """
        validate_namespace_name(domain_key)
        validate_release_name(release)
        entries = list(graphs or ())
        for entry in entries:
            if not isinstance(entry.ontology_id, str) or not entry.ontology_id:
                raise ValueError("ontologyId must be a non-empty string")
            validate_revision_name(entry.revision)
            _validate_graph_iri(entry.graph_iri)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            existing = self._db.execute(
                "SELECT manifest_sha256 FROM releases WHERE domain_key = ? AND release = ?", (domain_key, release)
            ).fetchone()
            if existing is not None:
                if existing["manifest_sha256"] != manifest_sha256:
                    raise ControlConflictError(
                        f"Release {release!r} of {domain_key!r} is already registered with a different manifest"
                    )
                self._verify_release_graphs(domain_key, release, entries)
                self._db.execute("COMMIT")
                return
            self._db.execute(
                "INSERT INTO releases (domain_key, release, manifest_sha256) VALUES (?, ?, ?)",
                (domain_key, release, manifest_sha256),
            )
            self._insert_release_graphs(domain_key, release, entries)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def _insert_release_graphs(self, domain_key: str, release: str, entries: list[ReleaseGraphRecord]) -> None:
        """Insert a release's graph entries after checking each against the domain's registrations."""
        for entry in entries:
            registered = self._db.execute(
                "SELECT graph_iri FROM ontologies WHERE domain_key = ? AND ontology_id = ?",
                (domain_key, entry.ontology_id),
            ).fetchone()
            if registered is None:
                raise UnknownOntologyError(f"Ontology {entry.ontology_id!r} is not registered in domain {domain_key!r}")
            if registered["graph_iri"] != entry.graph_iri:
                raise UnknownOntologyError(
                    f"Ontology {entry.ontology_id!r} in {domain_key!r} is registered as "
                    f"{registered['graph_iri']!r}, not {entry.graph_iri!r}"
                )
            self._db.execute(
                "INSERT INTO release_graphs (domain_key, release, ontology_id, graph_iri, revision) "
                "VALUES (?, ?, ?, ?, ?)",
                (domain_key, release, entry.ontology_id, entry.graph_iri, entry.revision),
            )

    def _verify_release_graphs(self, domain_key: str, release: str, entries: list[ReleaseGraphRecord]) -> None:
        """Re-registration must describe the same graphs; anything else is a conflict."""
        if not entries:
            return
        stored = {
            (row["ontology_id"], row["graph_iri"], row["revision"])
            for row in self._db.execute(
                "SELECT ontology_id, graph_iri, revision FROM release_graphs WHERE domain_key = ? AND release = ?",
                (domain_key, release),
            ).fetchall()
        }
        proposed = {(e.ontology_id, e.graph_iri, e.revision) for e in entries}
        if stored != proposed:
            raise ControlConflictError(
                f"Release {release!r} of {domain_key!r} is already registered with different graph entries"
            )

    def release_digest(self, domain_key: str, release: str) -> str | None:
        """Return the registered manifest digest, or None when the release is not registered."""
        row = self._db.execute(
            "SELECT manifest_sha256 FROM releases WHERE domain_key = ? AND release = ?", (domain_key, release)
        ).fetchone()
        return row["manifest_sha256"] if row else None

    def release_graphs(self, domain_key: str, release: str) -> list[ReleaseGraphRecord]:
        """List one release's registered graph entries in ontology-ID order.

        Raises:
            UnknownReleaseError: the release is not registered in the domain.
        """
        if self.release_digest(domain_key, release) is None:
            raise UnknownReleaseError(f"Release {release!r} is not registered in domain {domain_key!r}")
        rows = self._db.execute(
            "SELECT domain_key, release, ontology_id, graph_iri, revision FROM release_graphs "
            "WHERE domain_key = ? AND release = ? ORDER BY ontology_id",
            (domain_key, release),
        ).fetchall()
        return [ReleaseGraphRecord(**dict(row)) for row in rows]

    def releases(self, domain_key: str) -> list[str]:
        """List the domain's registered release names in ascending order."""
        rows = self._db.execute(
            "SELECT release FROM releases WHERE domain_key = ? ORDER BY release", (domain_key,)
        ).fetchall()
        return [row["release"] for row in rows]

    # ── release retirement ────────────────────────────────────────────────────

    def is_retired(self, domain_key: str, release: str) -> bool:
        """Return whether a registered release was retired.

        Raises:
            UnknownReleaseError: the release is not registered in the domain.
        """
        row = self._db.execute(
            "SELECT retired_at FROM releases WHERE domain_key = ? AND release = ?", (domain_key, release)
        ).fetchone()
        if row is None:
            raise UnknownReleaseError(f"Release {release!r} is not registered in domain {domain_key!r}")
        return row["retired_at"] is not None

    def retire_release(self, domain_key: str, release: str, *, operator: str) -> None:
        """Retire a release so it can no longer become ACTIVE; idempotent.

        Retiring keeps the registration, its manifest digest and its graph
        entries, so history stays readable. The release currently serving the
        domain may not be retired: that would leave the pointer on a version
        the operator has just declared unusable.

        Args:
            domain_key: registered local domain key.
            release: the registered release to retire.
            operator: authorized administrator performing the retirement.

        Raises:
            UnknownReleaseError: the release is not registered in the domain.
            ControlConflictError: the release is currently ACTIVE.
        """
        validate_namespace_name(domain_key)
        validate_release_name(release)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            if self.release_digest(domain_key, release) is None:
                raise UnknownReleaseError(f"Release {release!r} is not registered in domain {domain_key!r}")
            pointer = self.active(domain_key)
            if pointer is not None and pointer.active_release == release:
                raise ControlConflictError(
                    f"Release {release!r} is currently ACTIVE in {domain_key!r} and cannot be retired"
                )
            self._db.execute(
                "UPDATE releases SET retired_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
                "WHERE domain_key = ? AND release = ? AND retired_at IS NULL",
                (domain_key, release),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    # ── graph bindings, guarded by the deployment version ─────────────────────

    def record_binding(
        self,
        domain_key: str,
        graph_source_id: str,
        release: str,
        update_seq: int,
        *,
        operator: str,
    ) -> None:
        """Append a graph-binding record naming the deployment it was verified against.

        The record is append-only control information: no credential, no
        connection string and no business instance is stored. Recording a
        binding does not activate anything; it only states which deployment
        version the verification applied to, so a later deployment can make it
        unusable.

        Args:
            domain_key: registered local domain key.
            graph_source_id: registered graph source identifier (single path segment).
            release: the release the binding was verified against.
            update_seq: the deployment sequence the binding was verified against.
            operator: authorized administrator recording the binding.

        Raises:
            UnknownReleaseError: the release is not registered in the domain.
        """
        validate_namespace_name(domain_key)
        validate_namespace_name(graph_source_id)
        validate_release_name(release)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            if self.release_digest(domain_key, release) is None:
                raise UnknownReleaseError(f"Release {release!r} is not registered in domain {domain_key!r}")
            self._db.execute(
                "INSERT INTO graph_bindings (domain_key, graph_source_id, release, update_seq) VALUES (?, ?, ?, ?)",
                (domain_key, graph_source_id, release, update_seq),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def bindings(self, domain_key: str) -> list[GraphBindingRecord]:
        """List every recorded binding of the domain, oldest first."""
        rows = self._db.execute(
            "SELECT domain_key, graph_source_id, release, update_seq, recorded_at FROM graph_bindings "
            "WHERE domain_key = ? ORDER BY id",
            (domain_key,),
        ).fetchall()
        return [GraphBindingRecord(**dict(row)) for row in rows]

    def resolve_binding(self, domain_key: str, graph_source_id: str) -> GraphBindingRecord:
        """Return the graph source's latest binding, but only while it matches the ACTIVE deployment.

        A binding verified against an older deployment stops being usable as
        soon as the pointer moves: the whole binding is refused rather than
        partially served, and no candidate or other graph source is read.

        Args:
            domain_key: registered local domain key.
            graph_source_id: registered graph source identifier.

        Returns:
            The latest binding record, which matches the current deployment.

        Raises:
            UnknownBindingError: no binding was ever recorded for this graph source.
            BindingVersionMismatchError: the latest binding was verified against
                a deployment that is no longer ACTIVE, or nothing is deployed.
        """
        validate_namespace_name(domain_key)
        validate_namespace_name(graph_source_id)
        row = self._db.execute(
            "SELECT domain_key, graph_source_id, release, update_seq, recorded_at FROM graph_bindings "
            "WHERE domain_key = ? AND graph_source_id = ? ORDER BY id DESC LIMIT 1",
            (domain_key, graph_source_id),
        ).fetchone()
        if row is None:
            raise UnknownBindingError(f"No binding recorded for graph source {graph_source_id!r} in {domain_key!r}")
        record = GraphBindingRecord(**dict(row))
        pointer = self.active(domain_key)
        if pointer is None or pointer.active_release is None:
            raise BindingVersionMismatchError(
                f"Binding for {graph_source_id!r} was verified against {record.release!r} "
                f"(seq {record.update_seq}) but {domain_key!r} has no ACTIVE deployment"
            )
        if record.release != pointer.active_release or record.update_seq != pointer.update_seq:
            raise BindingVersionMismatchError(
                f"Binding for {graph_source_id!r} was verified against {record.release!r} "
                f"(seq {record.update_seq}); the ACTIVE deployment is {pointer.active_release!r} "
                f"(seq {pointer.update_seq})"
            )
        return record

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

    def set_active(
        self,
        domain_key: str,
        release: str,
        *,
        expected_seq: int,
        operator: str,
        dataset: str | None = None,
        read_endpoint: str | None = None,
    ) -> int:
        """Conditionally switch the domain's ACTIVE release and advance the update sequence.

        The update succeeds only when the current sequence equals *expected_seq*;
        otherwise ``ControlConflictError`` is raised and the existing pointer,
        sequence and history are preserved (no partial overwrite).

        Args:
            domain_key: registered local domain key.
            release: the release becoming ACTIVE. It must already be registered.
            expected_seq: the update sequence the caller believes is current.
            operator: authorized administrator performing the switch.
            dataset: identifier of the dataset the release was loaded into.
            read_endpoint: reference to the read-only endpoint serving that dataset.

        Returns:
            The new update sequence.

        Raises:
            ControlConflictError: the sequence does not match, or the release is
                not registered in the domain.
            ReleaseRetiredError: the release was retired and may not become ACTIVE.
        """
        validate_namespace_name(domain_key)
        validate_release_name(release)
        self._require_admin(operator)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_domain(domain_key)
            if self.release_digest(domain_key, release) is None:
                raise ControlConflictError(
                    f"Release {release!r} is not registered in domain {domain_key!r} and cannot become ACTIVE"
                )
            if self.is_retired(domain_key, release):
                raise ReleaseRetiredError(f"Release {release!r} of {domain_key!r} is retired and cannot become ACTIVE")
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
                "INSERT INTO deployments (domain_key, release, update_seq, dataset, read_endpoint) "
                "VALUES (?, ?, ?, ?, ?)",
                (domain_key, release, new_seq, dataset, read_endpoint),
            )
            self._db.execute("COMMIT")
            return new_seq
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    # ── deployment history ────────────────────────────────────────────────────

    def deployment_history(self, domain_key: str) -> list[DeploymentRecord]:
        """List the domain's deployment history in update-sequence order."""
        rows = self._db.execute(
            "SELECT domain_key, release, update_seq, dataset, read_endpoint, deployed_at FROM deployments "
            "WHERE domain_key = ? ORDER BY update_seq",
            (domain_key,),
        ).fetchall()
        return [DeploymentRecord(**dict(row)) for row in rows]

    def current_deployment(self, domain_key: str) -> DeploymentRecord | None:
        """Return the deployment the ACTIVE pointer currently refers to, or None before the first deploy."""
        pointer = self.active(domain_key)
        if pointer is None or pointer.active_release is None:
            return None
        row = self._db.execute(
            "SELECT domain_key, release, update_seq, dataset, read_endpoint, deployed_at FROM deployments "
            "WHERE domain_key = ? AND update_seq = ?",
            (domain_key, pointer.update_seq),
        ).fetchone()
        return DeploymentRecord(**dict(row)) if row else None
