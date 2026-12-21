# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Persistent mutual exclusion for the local Fuseki candidate slots (task 4.4).

Before :class:`coa_ontology.local.deploy.ReleaseDeployer` writes anything, a
physical instance + dataset pair must be durably claimed. The registry is a
small SQLite store (``slot-registry.sqlite3`` beside the control store) whose
rows survive process restarts — a restart never releases an occupied slot,
because whether the interrupted deployment finished cannot be confirmed from
inside a new process.

Slot states:

- ``free`` — allocatable as a candidate;
- ``occupied`` — an in-flight deployment holds it; allocation refuses and the
  row persists across restarts (the "未决归属" refusal);
- ``serving`` — this slot currently serves the domain's ACTIVE deployment;
- ``retained`` — replaced by a newer serving slot; kept for in-flight readers,
  never re-allocated by timeout, restart or a pointer move;
- ``dirty`` — a failed candidate wrote here; the content is uncertain, so the
  slot is not allocatable until an operator confirms it was cleaned.

Only an explicit operator action (:meth:`SlotRegistry.reclaim` with
``confirm_drained=True``) returns a non-free slot to ``free`` — matching the
design rule that old slots are reclaimed only after writes are paused, readers
are drained and every reference is checked. Serving slots cannot be reclaimed
from under a live deployment.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REGISTRY_DB_NAME = "slot-registry.sqlite3"

STATUS_FREE = "free"
STATUS_OCCUPIED = "occupied"
STATUS_SERVING = "serving"
STATUS_RETAINED = "retained"
STATUS_DIRTY = "dirty"

ALLOCATABLE = (STATUS_FREE,)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS slot_config (
    alias TEXT PRIMARY KEY,
    instance_url TEXT NOT NULL UNIQUE,
    dataset TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slot_state (
    instance_url TEXT NOT NULL,
    dataset TEXT NOT NULL,
    alias TEXT NOT NULL,
    status TEXT NOT NULL,
    domain_key TEXT,
    holder TEXT,
    note TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (instance_url, dataset)
);
"""


class SlotError(Exception):
    """A caller-safe slot allocation failure."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies.

        Kinds: ``"exhausted"`` (no free slot), ``"occupied"`` (in-flight or
        retained elsewhere), ``"unconfirmed"`` (ownership unresolved after a
        restart), ``"dirty"`` (failed candidate content not cleared),
        ``"serving"`` (the slot serves a live deployment), ``"unknown_slot"``
        and ``"conflict"`` (registration mismatch).
        """
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class SlotRef:
    """One configured physical slot: instance URL and its dataset."""

    alias: str
    instance_url: str
    dataset: str

    @property
    def key(self) -> tuple[str, str]:
        """The (instance, dataset) pair the mutex is keyed on."""
        return (self.instance_url, self.dataset)


@dataclass(frozen=True)
class SlotAllocation:
    """One granted claim: which deployment holds which slot since when."""

    alias: str
    instance_url: str
    dataset: str
    domain_key: str
    holder: str
    acquired_at: str


@dataclass(frozen=True)
class SlotStatus:
    """One row of the registry as callers see it."""

    alias: str
    instance_url: str
    dataset: str
    status: str
    domain_key: str | None
    holder: str | None
    updated_at: str


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SlotRegistry:
    """SQLite-backed persistent mutex over physical Fuseki slots."""

    def __init__(self, control_state_dir: Path | str, *, factory: Any | None = None) -> None:
        """Bind the registry to the shared control state directory."""
        self._db_path = Path(control_state_dir) / REGISTRY_DB_NAME
        self._factory = factory

    # ------------------------------------------------------------------
    # plumbing

    def _connect(self) -> sqlite3.Connection:
        if self._factory is not None:
            return self._factory()
        connection = sqlite3.connect(self._db_path, isolation_level=None, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(_SCHEMA)

    @staticmethod
    def _to_ref(row: sqlite3.Row) -> SlotRef:
        return SlotRef(alias=row["alias"], instance_url=row["instance_url"], dataset=row["dataset"])

    # ------------------------------------------------------------------
    # configuration

    def register_slot(self, alias: str, instance_url: str, dataset: str) -> SlotRef:
        """Declare one physical slot; idempotent per alias and per (instance, dataset)."""
        if not alias or not instance_url or not dataset:
            raise SlotError("conflict", "alias, instance_url and dataset are all required.")
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                by_alias = connection.execute("SELECT * FROM slot_config WHERE alias = ?", (alias,)).fetchone()
                by_key = connection.execute(
                    "SELECT * FROM slot_config WHERE instance_url = ?", (instance_url,)
                ).fetchone()
                if by_alias is not None:
                    if by_alias["instance_url"] != instance_url or by_alias["dataset"] != dataset:
                        raise SlotError(
                            "conflict", f"Slot alias {alias!r} is already bound to a different instance/dataset."
                        )
                elif by_key is not None:
                    raise SlotError(
                        "conflict", f"Instance {instance_url!r} is already registered as alias {by_key['alias']!r}."
                    )
                else:
                    connection.execute(
                        "INSERT INTO slot_config (alias, instance_url, dataset) VALUES (?, ?, ?)",
                        (alias, instance_url, dataset),
                    )
                connection.execute(
                    "INSERT INTO slot_state (instance_url, dataset, alias, status, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (instance_url, dataset) DO NOTHING",
                    (instance_url, dataset, alias, STATUS_FREE, _now()),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return SlotRef(alias=alias, instance_url=instance_url, dataset=dataset)
        finally:
            connection.close()

    def slots(self) -> list[SlotStatus]:
        """Every configured slot with its current persistent state."""
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            rows = connection.execute(
                "SELECT c.alias, s.instance_url, s.dataset, s.status, s.domain_key, s.holder, s.updated_at "
                "FROM slot_config c LEFT JOIN slot_state s "
                "ON c.instance_url = s.instance_url AND c.dataset = s.dataset ORDER BY c.alias"
            ).fetchall()
            return [
                SlotStatus(
                    alias=row["alias"],
                    instance_url=row["instance_url"],
                    dataset=row["dataset"],
                    status=row["status"] or STATUS_FREE,
                    domain_key=row["domain_key"],
                    holder=row["holder"],
                    updated_at=row["updated_at"] or "",
                )
                for row in rows
            ]
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # allocation

    def allocate(self, domain_key: str, holder: str) -> SlotAllocation:
        """Claim a free slot for one deployment, atomically and persistently.

        Preference is a free slot on a **different physical instance** than the
        one currently serving the domain, so a rolling deployment never loads a
        candidate onto the serving instance. An occupied, retained, dirty or
        serving slot is never allocated; when none is free the whole claim
        fails before anything is written anywhere.

        Args:
            domain_key: the deploying domain.
            holder: a stable identifier of this deployment attempt (job id).

        Raises:
            SlotError: ``"exhausted"`` when no slot is free — a write-before-
                refusal; nothing changes.
        """
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                serving = connection.execute(
                    "SELECT instance_url FROM slot_state WHERE status = ? AND domain_key = ?",
                    (STATUS_SERVING, domain_key),
                ).fetchall()
                serving_instances = {row["instance_url"] for row in serving}
                rows = connection.execute(
                    "SELECT s.instance_url, s.dataset, s.alias FROM slot_state s "
                    "JOIN slot_config c ON c.instance_url = s.instance_url AND c.dataset = s.dataset "
                    "WHERE s.status = ? ORDER BY s.alias",
                    (STATUS_FREE,),
                ).fetchall()
                candidates = [row for row in rows if row["instance_url"] not in serving_instances] or list(rows)
                if not candidates:
                    raise SlotError(
                        "exhausted",
                        f"No free candidate slot for {domain_key!r}; reclaim an old slot explicitly "
                        "after writes are paused and readers are drained.",
                    )
                chosen = candidates[0]
                chosen_key = (chosen["instance_url"], chosen["dataset"])
                cursor = connection.execute(
                    "UPDATE slot_state SET status = ?, domain_key = ?, holder = ?, updated_at = ? "
                    "WHERE instance_url = ? AND dataset = ? AND status = ?",
                    (STATUS_OCCUPIED, domain_key, holder, _now(), *chosen_key, STATUS_FREE),
                )
                if cursor.rowcount != 1:  # pragma: no cover - same transaction, guarded above
                    raise SlotError("occupied", f"Slot {chosen['alias']!r} was claimed concurrently.")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return SlotAllocation(
                alias=chosen["alias"],
                instance_url=chosen["instance_url"],
                dataset=chosen["dataset"],
                domain_key=domain_key,
                holder=holder,
                acquired_at=_now(),
            )
        finally:
            connection.close()

    def serving_slot(self, domain_key: str) -> SlotRef | None:
        """The slot currently serving the domain, or None before the first deployment."""
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            row = connection.execute(
                "SELECT c.alias, s.instance_url, s.dataset FROM slot_state s "
                "JOIN slot_config c ON c.instance_url = s.instance_url AND c.dataset = s.dataset "
                "WHERE s.status = ? AND s.domain_key = ?",
                (STATUS_SERVING, domain_key),
            ).fetchone()
            return self._to_ref(row) if row else None
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # transitions

    def mark_serving(self, instance_url: str, dataset: str, domain_key: str) -> None:
        """Record a successful switch: this slot now serves; the old one is retained.

        The previously serving slot moves to ``retained`` — never straight back
        to ``free`` — because in-flight requests may still be reading it.
        """
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "UPDATE slot_state SET status = ?, domain_key = ?, holder = NULL, updated_at = ? "
                    "WHERE instance_url = ? AND dataset = ?",
                    (STATUS_SERVING, domain_key, _now(), instance_url, dataset),
                )
                if cursor.rowcount != 1:
                    raise SlotError("unknown_slot", f"No registered slot for {(instance_url, dataset)!r}.")
                connection.execute(
                    "UPDATE slot_state SET status = ?, updated_at = ? "
                    "WHERE status = ? AND domain_key = ? AND NOT (instance_url = ? AND dataset = ?)",
                    (STATUS_RETAINED, _now(), STATUS_SERVING, domain_key, instance_url, dataset),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def mark_failed(self, instance_url: str, dataset: str) -> None:
        """Record a failed candidate: the slot content is uncertain, so it is ``dirty``."""
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "UPDATE slot_state SET status = ?, holder = NULL, updated_at = ? "
                    "WHERE instance_url = ? AND dataset = ? AND status = ?",
                    (STATUS_DIRTY, _now(), instance_url, dataset, STATUS_OCCUPIED),
                )
                if cursor.rowcount != 1:
                    raise SlotError("occupied", f"Slot {(instance_url, dataset)!r} is not an in-flight claim.")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def reclaim(self, instance_url: str, dataset: str, *, operator: str, confirm_drained: bool) -> None:
        """Return a non-serving slot to ``free`` — an explicit operator action only.

        The caller must confirm that writes are paused, readers are drained and
        every reference to the slot has been checked; a bare call without
        ``confirm_drained`` is refused. A serving slot is never reclaimable:
        switch the domain to another slot first.

        Args:
            instance_url: the slot's physical instance.
            dataset: the slot's dataset.
            operator: the operator taking responsibility for the reclaim.
            confirm_drained: must be True; False refuses without any change.
        """
        if not confirm_drained:
            raise SlotError(
                "unconfirmed",
                "Reclaiming a slot requires confirm_drained=True: pause writes, drain readers "
                "and check every reference first.",
            )
        connection = self._connect()
        try:
            self._ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT status FROM slot_state WHERE instance_url = ? AND dataset = ?",
                    (instance_url, dataset),
                ).fetchone()
                if row is None:
                    raise SlotError("unknown_slot", f"No registered slot for {(instance_url, dataset)!r}.")
                if row["status"] == STATUS_SERVING:
                    raise SlotError("serving", f"Slot {(instance_url, dataset)!r} currently serves a deployment.")
                if row["status"] == STATUS_FREE:
                    connection.execute("COMMIT")
                    return
                connection.execute(
                    "UPDATE slot_state SET status = ?, domain_key = NULL, holder = NULL, note = ?, updated_at = ? "
                    "WHERE instance_url = ? AND dataset = ?",
                    (STATUS_FREE, f"reclaimed by {operator}", _now(), instance_url, dataset),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()


__all__ = [
    "REGISTRY_DB_NAME",
    "STATUS_DIRTY",
    "STATUS_FREE",
    "STATUS_OCCUPIED",
    "STATUS_RETAINED",
    "STATUS_SERVING",
    "SlotAllocation",
    "SlotError",
    "SlotRef",
    "SlotRegistry",
    "SlotStatus",
]
