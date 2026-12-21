# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sanitized audit records and sinks for the local HTTP MCP entry point.

One JSON line per request carries the correlation id, the rejection layer,
the usable principal alias, the validated target and per-layer counters.
The records never contain tokens, raw claims, grant contents, connection
details, raw tool arguments or stack traces. Rejection layer names reuse the
VS-AUTH-02 vocabulary and add the transport-source layers this entry point
introduces (``host-forbidden``, ``origin-forbidden``).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

_LOGGER = logging.getLogger("coa_mcp.local_http")

LAYER_HOST_FORBIDDEN = "host-forbidden"
LAYER_ORIGIN_FORBIDDEN = "origin-forbidden"
LAYER_AUTH_FAILED = "authentication-failed"
LAYER_IDENTITY_DENIED = "identity-denied"
LAYER_NAMESPACE_RESTRICTED = "namespace-restricted"
LAYER_CEDAR_DENIED = "cedar-denied"
LAYER_SERVICE_UNAVAILABLE = "service-unavailable"
LAYER_INVALID_REQUEST = "invalid-request"
LAYER_DISCOVERY_FAILED = "discovery-failed"
LAYER_FORWARD_FAILED = "forward-failed"


@dataclass(frozen=True)
class LocalHttpAudit:
    """One request's stage outcome with sanitized fields only.

    ``namespace_id`` is recorded only after ``validate_public_uuid`` accepted
    it, so raw caller input is never echoed. ``decision_code`` carries the
    Cedar outcome (``ALLOWED`` on success) and ``code`` the final caller-safe
    result, so an allowed decision followed by a discovery failure stays
    visible as exactly that.
    """

    correlation_id: str
    status: int
    reject_layer: str
    principal_alias: str = ""
    namespace_id: str = ""
    action: str = ""
    decision_code: str = ""
    code: str = ""
    candidate_count: int = 0
    base_reads: int = 0
    probe_calls: int = 0
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        """Serialize the record with no grant content or request material."""
        return {
            "correlation_id": self.correlation_id,
            "status": self.status,
            "reject_layer": self.reject_layer,
            "principal_alias": self.principal_alias,
            "namespace_id": self.namespace_id,
            "action": self.action,
            "decision_code": self.decision_code,
            "code": self.code,
            "candidate_count": self.candidate_count,
            "base_reads": self.base_reads,
            "probe_calls": self.probe_calls,
            "detail": self.detail,
        }


class AuditSink(Protocol):
    """Receive one serialized audit record per request."""

    def write(self, record: dict[str, Any]) -> None:
        """Persist one record; sink failures never change the response."""
        ...


class FileAuditSink:
    """Append one JSON line per record to a JSONL file, process-wide."""

    def __init__(self, path: Path) -> None:
        """Open lazily on every write so external rotation stays safe."""
        self._path = path
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        """Append the record as one JSON line under a process-local lock."""
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")


class LoggerAuditSink:
    """Emit records on the ``coa_mcp.local_http`` logger (stderr by default)."""

    def write(self, record: dict[str, Any]) -> None:
        """Log one sanitized JSON line; sink failures never change the response."""
        _LOGGER.info(json.dumps(record, ensure_ascii=False, sort_keys=True))
