# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The controlled binding manifest for SDM ontology binding (VS-SDM-03).

One JSON file (``SDM_BINDING_MANIFEST``) records, per
``(namespace, source, model code)``, the candidate a verified binding produced:
the approved primary key and relations, the model version they were verified
against, the discovery contract digest that snapshot the approval cites, the
induction proposal identity (id + structural fingerprint), the
ontology prefix and subject template, the approved columns the mapping was
checked against, and the candidate release that was deployed but NOT activated.

The manifest is the publication gate: it is written only by
:class:`sdm_connector.binding_workflow.BindingWorkflow.publish_candidate` after
its full verification chain passes, and ``record_candidate`` refuses any entry
missing a required verification field. A deployment made through any other
entry point therefore produces no manifest record — EP5 (and SDM-04) treat a
release without a matching manifest entry as lacking query-candidate
eligibility. Same file-store pattern as :class:`sdm_connector.version_manifest.
VersionManifest`, which records what the SCAN discovered; this file records
what the BINDING verified.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REQUIRED_CANDIDATE_FIELDS = (
    "namespaceId",
    "sourceId",
    "code",
    "modelVersion",
    "tableId",
    "primaryKey",
    "foreignKeys",
    "proposalId",
    "structuralFingerprint",
    "ontologyPrefix",
    "subjectTemplate",
    "approvedColumns",
    "release",
    "discoveryDigest",
)


class BindingManifestError(RuntimeError):
    """The manifest cannot record the candidate it was given."""


class BindingManifest:
    """Append-safe JSON store of verified binding candidates."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        """Bind the manifest file path; the file itself is created on record."""
        self._path = Path(path)
        self._lock = threading.Lock()

    def record_candidate(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Write one verified candidate and return what was stored.

        The write is conditional on the entry carrying every required
        verification field: a candidate without its key, proposal identity,
        mapping surface or release reference is not a verified candidate and
        must not become one by being recorded. Re-recording the same
        ``(namespace, source, code)`` triple overwrites the previous entry —
        the manifest holds the CURRENT verified candidate, history lives in
        the proposal store and the deployment control state.

        Raises:
            BindingManifestError: a required field is missing, or the write
                fails. Traceability is a spec scenario, so a manifest that
                cannot be written fails the publish instead of degrading
                silently.
        """
        # Absence is the unverifiable signature — the workflow constructs every
        # field explicitly. An explicitly EMPTY value is a verified fact, not a
        # gap: the real contracts' relations gate can verify zero foreign keys,
        # and a truthiness check here would force a fabricated FK onto every
        # zero-relation model before it may be recorded.
        missing = [field for field in REQUIRED_CANDIDATE_FIELDS if entry.get(field) is None]
        if missing:
            raise BindingManifestError(
                "candidate summary is missing required verification fields: " + ", ".join(missing)
            )
        key = f"{entry['namespaceId']}/{entry['sourceId']}/{entry['code']}"
        stored = {"manifestKey": key, "recordedAt": datetime.now(UTC).isoformat(), **entry}
        with self._lock:
            data = self._read_unlocked()
            data.setdefault("entries", {})[key] = stored
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(self._path.suffix + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self._path)
            except OSError as exc:
                raise BindingManifestError(f"cannot write binding manifest {self._path}: {exc}") from exc
        return stored

    def candidate(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any] | None:
        """The recorded candidate for a (domain, source, model) triple, or ``None``."""
        with self._lock:
            data = self._read_unlocked()
            return data.get("entries", {}).get(f"{namespace_id}/{source_id}/{code}")

    def candidates_for(self, namespace_id: str) -> dict[str, dict[str, Any]]:
        """Every recorded candidate of one namespace, keyed by their manifest keys."""
        with self._lock:
            data = self._read_unlocked()
            return {
                key: entry for key, entry in data.get("entries", {}).items() if entry.get("namespaceId") == namespace_id
            }

    def _read_unlocked(self) -> dict[str, Any]:
        """The current manifest contents, tolerating a not-yet-created file."""
        if not self._path.exists():
            return {"entries": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise BindingManifestError(f"binding manifest {self._path} is unreadable: {exc}") from exc
        if not isinstance(raw, dict):
            raise BindingManifestError(f"binding manifest {self._path} must hold a JSON object")
        return raw
