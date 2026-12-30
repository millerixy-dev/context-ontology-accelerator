# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Activation readiness for the SDM Tier-2 SQL serve (VS-SDM-05).

The SQL serve answers business questions only for a model whose full
activation chain is verified and unchanged: the trusted binding and its query
credential (01), the discovered model contract (02), the bound ontology
candidate and its release (03), and the execution capability (04). This module
is that chain's keeper:

* :class:`ActivationCoordinator.activate` runs the native federation branch for
  the target source — the same branch the scan pipeline runs for connector
  sources, which re-verifies the namespace binding from the STORED ARN and
  writes ``queryable: true`` — then reads the flag back and publishes a ready
  record carrying a fingerprint of every fact the serve later depends on.
* :meth:`~ActivationCoordinator.verify` re-derives the fingerprint from current
  state on every read and before every delivery. Any drift — a re-scan that
  rewrote the manifests, a version switch, a flipped ``queryable``, a withdrawn
  record — refuses before any business read happens. The record is withdrawn
  first, so even a verify that cannot persist its refusal still fails closed.
* :meth:`~ActivationCoordinator.withdraw` invalidates the record FIRST and only
  then attempts the ``queryable: false`` cleanup write: a cleanup failure must
  never leave a ready record behind, because the serve gates on the record, not
  the flag.

The coordinator owns no business reads. Every call it makes touches trust
state (registry, manifests, source row) or the federation branch — never the
SDM query API.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sdm_connector.binding_manifest import BindingManifest
from sdm_connector.registry import ConnectorBinding, ConnectorRegistry, RegistryRefusal
from sdm_connector.version_manifest import VersionManifest

logger = logging.getLogger("sdm_connector.readiness")

READY_FLAG_FIELD = "queryable"

# The source-row fields the fingerprint re-derives from; a row missing any of
# them is a record the activation chain did not write.
_SOURCE_ROW_FIELDS = ("configuration",)


class ReadinessUnavailable(RuntimeError):
    """The model is not ready to answer business reads; carries a stable reason.

    ``reason`` is a machine-readable code for logs, tests and the serve's
    controlled error body; ``message`` is caller-safe prose naming the failed
    readiness fact, never a credential value or an account id.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Carry the stable refusal reason and the caller-safe message."""
        super().__init__(message)
        self.reason = reason
        self.message = message


class ReadinessRecordStore:
    """Append-safe JSON store of activation readiness records.

    One record per ``(namespace, source, model code)`` — the CURRENT ready
    state, the same key discipline as the version and binding manifests. The
    file is written atomically under a process-local lock.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        """Bind the store path; the file is created on first record."""
        self._path = Path(path)
        self._lock = threading.Lock()

    def record(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Write one readiness record and return what was stored."""
        key = f"{entry['namespaceId']}/{entry['sourceId']}/{entry['code']}"
        stored = {"manifestKey": key, "recordedAt": datetime.now(UTC).isoformat(), **entry}
        with self._lock:
            data = self._read_unlocked()
            data.setdefault("entries", {})[key] = stored
            self._write_unlocked(data)
        return stored

    def get(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any] | None:
        """The readiness record for a triple, or ``None``."""
        with self._lock:
            data = self._read_unlocked()
            return data.get("entries", {}).get(f"{namespace_id}/{source_id}/{code}")

    def remove(self, namespace_id: str, source_id: str, code: str) -> bool:
        """Drop one readiness record; True when a record was removed."""
        key = f"{namespace_id}/{source_id}/{code}"
        with self._lock:
            data = self._read_unlocked()
            entries = data.get("entries", {})
            if key not in entries:
                return False
            del entries[key]
            self._write_unlocked(data)
        return True

    def _read_unlocked(self) -> dict[str, Any]:
        """The current store contents, tolerating a not-yet-created file."""
        if not self._path.exists():
            return {"entries": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ReadinessUnavailable(
                "readiness-store-unreadable", f"readiness store {self._path} is unreadable: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise ReadinessUnavailable(
                "readiness-store-unreadable", f"readiness store {self._path} must be a JSON object"
            )
        return raw

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        """Atomically persist the store; a failed write fails the caller."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            raise ReadinessUnavailable(
                "readiness-store-unwritable", f"cannot write readiness store {self._path}: {exc}"
            ) from exc


def read_source_configuration(source_row: dict[str, Any]) -> dict[str, Any]:
    """The parsed ``configuration`` document of one source row.

    The native rows store configuration as a JSON string; object form passes
    through. A row without configuration is an incomplete record — callers
    refuse it before deriving anything from the row.
    """
    for field in _SOURCE_ROW_FIELDS:
        if field not in source_row:
            raise ReadinessUnavailable("source-record-incomplete", f"the source record carries no {field}")
    raw = source_row.get("configuration", "{}")
    config = json.loads(raw) if isinstance(raw, str) else (raw or {})
    if not isinstance(config, dict):
        raise ReadinessUnavailable("source-record-incomplete", "the source configuration is not an object")
    return config


def federation_branch_runner() -> Callable[[str, str, str], dict[str, Any]]:
    """The default runner: the native federation handler over the ambient endpoints.

    The handler module reads ``SOURCES_TABLE`` at import and every SDK client
    it builds resolves through the ambient endpoint envs, so the caller sets
    the assembly's endpoint environment before the first activation — the
    dedicated-worker discipline, not a new one.
    """
    from coa_sources.database.pipeline import federation_handler

    def run(namespace_id: str, source_id: str, datasource_id: str) -> dict[str, Any]:
        event = {"datasourceId": datasource_id, "sourceId": source_id, "namespaceId": namespace_id}
        return federation_handler.handler(event, None)

    return run


def _default_queryable_writer() -> Callable[[str, str], None]:
    """The default cleanup writer: flip the source row's flag, best-effort."""

    def write(namespace_id: str, source_id: str) -> None:
        from coa_common.dao import DynamoDBDAO

        dao = DynamoDBDAO(os.environ["SOURCES_TABLE"])
        dao.update(
            key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"},
            update_fields={READY_FLAG_FIELD: False},
            condition="attribute_exists(PK)",
        )

    return write


def resolve_source_binding(
    registry: ConnectorRegistry, namespace_id: str, source_row: dict[str, Any]
) -> ConnectorBinding:
    """The trusted binding a source row's stored ARN resolves to.

    Shared by activation and the serve assembly: both trust exactly the
    binding the source record names, never a request-supplied one.
    """
    config = read_source_configuration(source_row)
    arn = str(config.get("connectorFunctionArn", ""))
    database = str(config.get("databaseName", ""))
    if not arn or not database:
        raise ReadinessUnavailable(
            "source-record-incomplete",
            "the source configuration carries no connector ARN or database",
        )
    try:
        return registry.resolve(namespace_id, arn, database, str(config.get("tableFilter", "") or ""))
    except RegistryRefusal as exc:
        raise ReadinessUnavailable("binding-refused", exc.message) from None


class ActivationCoordinator:
    """Publish, verify and withdraw readiness records for one deployment."""

    def __init__(
        self,
        *,
        registry: ConnectorRegistry,
        version_manifest: VersionManifest,
        binding_manifest: BindingManifest,
        readiness_store: ReadinessRecordStore,
        sources_reader: Callable[[str, str], dict[str, Any] | None],
        federation_runner: Callable[[str, str, str], dict[str, Any]] | None = None,
        queryable_writer: Callable[[str, str], None] | None = None,
        health_reader: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        """Bind the trust sources; runners default to the native handler wiring.

        ``sources_reader(namespace_id, source_id)`` returns the sources-table
        row or ``None``. ``federation_runner`` runs the native branch for one
        triple and returns its result dict; ``queryable_writer`` performs the
        cleanup write on withdrawal. ``health_reader`` optionally probes the
        execution capability (04) at activation.
        """
        self._registry = registry
        self._versions = version_manifest
        self._bindings = binding_manifest
        self._records = readiness_store
        self._sources = sources_reader
        self._federation = federation_runner or federation_branch_runner()
        self._writer = queryable_writer or _default_queryable_writer()
        self._health = health_reader

    def activate(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any]:
        """Run the activation chain and publish the ready record.

        Every step refuses with a stable reason; nothing here reads business
        data. The record is published only when the whole chain passed with
        the versions still matching at publish time.
        """
        row = self._require_source_row(namespace_id, source_id)
        binding = self._require_binding(namespace_id, source_id, row)
        if not binding.query_credential_ref:
            raise ReadinessUnavailable(
                "query-credential-missing",
                "the binding carries a metadata credential only; business reads have no query credential",
            )
        entry = self._versions.entry(namespace_id, source_id, code)
        if entry is None:
            raise ReadinessUnavailable(
                "version-manifest-missing",
                f"no discovered contract for model {code!r}; run discovery before activation",
            )
        candidate = self._bindings.candidate(namespace_id, source_id, code)
        if candidate is None:
            raise ReadinessUnavailable(
                "binding-manifest-missing",
                f"no verified binding candidate for model {code!r}; run binding before activation",
            )
        incomplete = [field for field in _REQUIRED_CANDIDATE_FIELDS if not candidate.get(field)]
        if incomplete:
            raise ReadinessUnavailable(
                "activation-incomplete",
                "the binding candidate is missing verification fields: " + ", ".join(incomplete),
            )
        published = str(entry.get("publishedVersion", ""))
        if str(candidate.get("modelVersion", "")) != published:
            raise ReadinessUnavailable(
                "version-mismatch",
                f"the candidate was verified against {str(candidate.get('modelVersion', ''))!r} "
                f"but the published contract is {published!r}",
            )
        digest = str(entry.get("contractDigest", ""))
        if digest and str(candidate.get("discoveryDigest", "")) != digest:
            raise ReadinessUnavailable(
                "approval-reference-drift",
                "the candidate cites a discovery snapshot other than the published one; rescan and re-review",
            )
        self._run_federation_branch(namespace_id, source_id, str(row.get("datasourceId") or source_id))
        row = self._require_source_row(namespace_id, source_id)
        if row.get(READY_FLAG_FIELD) is not True:
            raise ReadinessUnavailable(
                "queryable-not-set",
                "the federation branch did not leave the source queryable; refusing to publish readiness",
            )
        if self._health is not None:
            health = self._health()
            if not health.get("ok"):
                raise ReadinessUnavailable(
                    "executor-unhealthy",
                    f"the execution capability is not ready: {health.get('reason', 'unavailable')}",
                )
        fingerprint = self._fingerprint(binding, entry, candidate, True)
        return self._records.record(
            {
                "namespaceId": namespace_id,
                "sourceId": source_id,
                "code": code,
                "bindingArn": binding.arn,
                "database": binding.database,
                "queryCredentialRef": binding.query_credential_ref,
                "publishedVersion": published,
                "fingerprint": fingerprint,
            }
        )

    def verify(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any]:
        """Re-derive readiness from current state; raise before any business read.

        The stored record must exist and its fingerprint must still match what
        the trust state currently holds. On any drift the record is withdrawn
        first — even if the withdrawal cannot persist, the fingerprint
        comparison has already failed and the caller refuses.
        """
        record = self._records.get(namespace_id, source_id, code)
        if record is None:
            raise ReadinessUnavailable(
                "not-activated",
                f"model {code!r} has no readiness record; activate it before querying",
            )
        fingerprint = record.get("fingerprint")
        if not isinstance(fingerprint, dict):
            self._withdraw_on_drift(namespace_id, source_id, code, "record-invalid")
            raise ReadinessUnavailable("record-invalid", "the readiness record carries no usable fingerprint")
        current = self._current_fingerprint(namespace_id, source_id, code)
        if current != fingerprint:
            reason = self._drift_reason(record, current)
            self._withdraw_on_drift(namespace_id, source_id, code, reason)
            raise ReadinessUnavailable(reason, "the deployment state no longer matches the readiness record")
        return record

    def withdraw(self, namespace_id: str, source_id: str, code: str) -> bool:
        """Invalidate the readiness record, then best-effort the flag cleanup.

        The record is removed FIRST: a cleanup write that fails (or an
        endpoint that is down) must not leave the serve reading against a
        ready record. Returns whether a record was removed.
        """
        removed = self._records.remove(namespace_id, source_id, code)
        try:
            self._writer(namespace_id, source_id)
        except Exception as exc:  # noqa: BLE001 — cleanup is best-effort; the record is already gone
            logger.warning(
                "sdm_readiness_cleanup_failed",
                extra={"namespace_id": namespace_id, "source_id": source_id, "code": code, "error": type(exc).__name__},
            )
        return removed

    # -- internals -------------------------------------------------------------

    def _require_source_row(self, namespace_id: str, source_id: str) -> dict[str, Any]:
        """The current source row, refusing missing or configuration-less rows."""
        row = self._sources(namespace_id, source_id)
        if row is None:
            raise ReadinessUnavailable(
                "source-record-missing", f"no source record for {source_id!r} in namespace {namespace_id!r}"
            )
        read_source_configuration(row)
        return row

    def _require_binding(self, namespace_id: str, source_id: str, row: dict[str, Any]) -> Any:
        """The trusted binding this source's stored ARN resolves to."""
        return resolve_source_binding(self._registry, namespace_id, row)

    def _run_federation_branch(self, namespace_id: str, source_id: str, datasource_id: str) -> None:
        """Run the native branch; a refusal or failure refuses activation."""
        try:
            result = self._federation(namespace_id, source_id, datasource_id)
        except Exception as exc:  # noqa: BLE001 — the branch's own refusal chain is authoritative
            logger.warning(
                "sdm_readiness_federation_refused",
                extra={"namespace_id": namespace_id, "source_id": source_id, "error": type(exc).__name__},
            )
            raise ReadinessUnavailable("federation-refused", "the federation branch refused the source") from None
        if result.get(READY_FLAG_FIELD) is not True:
            raise ReadinessUnavailable(
                "queryable-not-set",
                "the federation branch reported the source not queryable",
            )

    def _current_fingerprint(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any]:
        """The fingerprint the trust state holds right now, or a drift marker."""
        try:
            row = self._require_source_row(namespace_id, source_id)
            binding = self._require_binding(namespace_id, source_id, row)
            if not binding.query_credential_ref:
                raise ReadinessUnavailable(
                    "query-credential-missing", "the binding no longer carries a query credential"
                )
            entry = self._versions.entry(namespace_id, source_id, code)
            if entry is None:
                raise ReadinessUnavailable("version-manifest-missing", "the discovered contract is gone")
            candidate = self._bindings.candidate(namespace_id, source_id, code)
            if candidate is None:
                raise ReadinessUnavailable("binding-manifest-missing", "the verified candidate is gone")
            queryable = row.get(READY_FLAG_FIELD) is True
        except ReadinessUnavailable as exc:
            return {"drift": exc.reason}
        return self._fingerprint(binding, entry, candidate, queryable)

    @staticmethod
    def _drift_reason(stored: dict[str, Any], current: dict[str, Any]) -> str:
        """A stable reason naming which readiness fact drifted."""
        marker = current.get("drift")
        if isinstance(marker, str):
            return f"state-drift:{marker}"
        if stored.get("publishedVersion") != current.get("publishedVersion"):
            return "version-drift"
        if stored.get("fingerprint", {}).get("queryable") is True and current.get("queryable") is not True:
            return "queryable-revoked"
        return "state-drift"

    def _withdraw_on_drift(self, namespace_id: str, source_id: str, code: str, reason: str) -> None:
        """Drop the stale record; a persistence failure is logged, never fatal."""
        try:
            self._records.remove(namespace_id, source_id, code)
        except ReadinessUnavailable as exc:
            logger.warning(
                "sdm_readiness_withdraw_failed",
                extra={"namespace_id": namespace_id, "source_id": source_id, "code": code, "reason": reason},
            )
            raise ReadinessUnavailable(exc.reason, exc.message) from None

    @staticmethod
    def _fingerprint(
        binding: Any, manifest_entry: dict[str, Any], candidate: dict[str, Any], queryable: bool
    ) -> dict[str, Any]:
        """The ordered set of facts the serve depends on, hashed nowhere — compared whole.

        Every component is JSON-native so record and current state compare by
        plain equality; no digest can mask which fact moved.
        """
        return {
            "bindingArn": binding.arn,
            "database": binding.database,
            "queryCredentialRef": binding.query_credential_ref,
            "modelVersion": str(candidate.get("modelVersion", "")),
            "publishedVersion": str(manifest_entry.get("publishedVersion", "")),
            "contractDigest": str(manifest_entry.get("contractDigest", "")),
            "columns": [[str(c["name"]), str(c["dataType"]), str(c["ordinal"])] for c in manifest_entry["columns"]],
            "manifestRecordedAt": str(manifest_entry.get("recordedAt", "")),
            "proposalId": str(candidate.get("proposalId", "")),
            "structuralFingerprint": str(candidate.get("structuralFingerprint", "")),
            "discoveryDigest": str(candidate.get("discoveryDigest", "")),
            "orderKeys": [str(column) for column in candidate.get("primaryKey") or []],
            "release": str(candidate.get("release", "")),
            "approvedColumns": sorted(str(c) for c in candidate.get("approvedColumns", [])),
            "queryable": queryable,
        }


_REQUIRED_CANDIDATE_FIELDS = (
    "modelVersion",
    "primaryKey",
    "discoveryDigest",
    "proposalId",
    "structuralFingerprint",
    "release",
    "approvedColumns",
)
