# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Self-hosted version manifest for SDM discovery (VS-SDM-02).

One JSON file (``SDM_VERSION_MANIFEST``) records what each scan discovered,
keyed by ``(namespace, source, model code)``. It is deployment-side
traceability — domain, source, model id, code, published version, logical
table, the ordered public columns with their declared types, granularity and
the evidence source of every key — kept OUT of the native public fields
(scan-job rows, DataZone asset forms), which the change deliberately does not
extend. SDM-03 (ontology binding) and SDM-04 (execution) read the same
manifest instead of re-deriving the contract.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_DIGEST_EXCLUDED_FIELDS = frozenset({"upstream", "recordedAt", "manifestKey", "contractDigest"})


class ManifestPathError(RuntimeError):
    """The manifest file cannot be used (directory missing or not writable)."""


def contract_digest(entry: Mapping[str, Any]) -> str:
    """The canonical digest of one discovery entry's contract surface.

    Credential values, business rows, collection timestamps and lineage never
    take part: two scans of the same published contract produce the same
    digest, and any checksum, column, relation or query-protocol change
    produces a different one — the approval reference 03 records and 04
    re-checks.
    """
    contract = {k: v for k, v in entry.items() if k not in _DIGEST_EXCLUDED_FIELDS}
    canonical = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class VersionManifest:
    """Append-safe JSON store of discovery results, one entry per model scan."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        """Bind the manifest file path; the file itself is created on record."""
        self._path = Path(path)
        self._lock = threading.Lock()

    def record(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Write one discovery entry and return what was stored.

        The key is ``<namespaceId>/<sourceId>/<code>``; a re-scan of the same
        triple overwrites the previous entry (the manifest records the current
        published contract, history lives in git and scan jobs). The write is
        atomic (temp file + rename) under a process-local lock.

        Raises:
            ManifestPathError: the parent directory is missing or the write
                fails. Traceability is a spec scenario, so a manifest that
                cannot be written fails the scan instead of degrading silently.
        """
        key = f"{entry['namespaceId']}/{entry['sourceId']}/{entry['code']}"
        digest = contract_digest(entry)
        stored = {"manifestKey": key, "recordedAt": datetime.now(UTC).isoformat(), **entry, "contractDigest": digest}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, self._path.with_suffix(self._path.suffix + ".lock").open("a") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                data = self._read_unlocked()
                snapshots = data.setdefault("snapshots", {})
                snapshots.setdefault(digest, stored)
                data.setdefault("entries", {})[key] = stored
                temp_name = ""
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w", encoding="utf-8", dir=self._path.parent, delete=False
                    ) as temp:
                        temp_name = temp.name
                        json.dump(data, temp, ensure_ascii=False, indent=2)
                        temp.flush()
                        os.fsync(temp.fileno())
                    os.replace(temp_name, self._path)
                finally:
                    if temp_name and os.path.exists(temp_name):
                        os.unlink(temp_name)
        except OSError as exc:
            raise ManifestPathError(f"cannot write version manifest {self._path}: {exc}") from exc
        return stored

    def snapshot(self, namespace_id: str, source_id: str, code: str, digest: str) -> dict[str, Any] | None:
        """Return an immutable snapshot only for its original model scope."""
        with self._lock:
            entry = self._read_unlocked().get("snapshots", {}).get(digest)
        if entry is None or entry.get("manifestKey") != f"{namespace_id}/{source_id}/{code}":
            return None
        return entry

    def entry(self, namespace_id: str, source_id: str, code: str) -> dict[str, Any] | None:
        """The recorded entry for a (domain, source, model) triple, or ``None``."""
        with self._lock:
            data = self._read_unlocked()
            return data.get("entries", {}).get(f"{namespace_id}/{source_id}/{code}")

    def _read_unlocked(self) -> dict[str, Any]:
        """The current manifest contents, tolerating a not-yet-created file."""
        if not self._path.exists():
            return {"entries": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ManifestPathError(f"version manifest {self._path} is unreadable: {exc}") from exc
        if not isinstance(raw, dict):
            raise ManifestPathError(f"version manifest {self._path} must hold a JSON object")
        return raw
