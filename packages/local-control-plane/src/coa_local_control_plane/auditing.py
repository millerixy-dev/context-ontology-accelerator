# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sanitized audit records and sinks for the local control-plane API.

One JSON line per request carries the request id, the operation, the outcome,
the stable reason, the rejection stage, the sanitized principal alias and the
read/verification counters. Records never contain tokens, authorization codes,
cookies, full claims, raw cursors, grant contents or stack traces. Reason names
reuse the VS-AUTH-02 / local-http vocabulary plus the listing phases this
adapter introduces (``identity``, ``authorization``, ``policy``, ``grants``,
``metadata``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

_LOGGER = logging.getLogger("coa_local_control_plane")

REASON_HOST_FORBIDDEN = "host-forbidden"
REASON_ORIGIN_FORBIDDEN = "origin-forbidden"
REASON_AUTH_FAILED = "authentication-failed"
REASON_IDENTITY_DENIED = "identity-denied"
REASON_SELF_ONLY = "self-only"
REASON_NAMESPACE_RESTRICTED = "namespace-restricted"
REASON_CEDAR_DENIED = "cedar-denied"
REASON_SERVICE_UNAVAILABLE = "service-unavailable"
REASON_INVALID_REQUEST = "invalid-request"
REASON_INVALID_CURSOR = "invalid-cursor"
REASON_ROUTE_NOT_FOUND = "route-not-found"
REASON_METHOD_NOT_ALLOWED = "method-not-allowed"
REASON_ROLE_NOT_FOUND = "role-not-found"


@dataclass(frozen=True)
class RequestAudit:
    """One request's outcome with sanitized fields only."""

    request_id: str
    operation: str
    method: str
    path_template: str
    status: int
    reason: str
    stage: str
    subject: str
    duration_ms: int
    candidate_reads: int = 0
    base_reads: int = 0
    review_skipped: int = 0

    def as_dict(self) -> dict[str, Any]:
        """Serialize the record with no request material or grant content."""
        return {
            "request_id": self.request_id,
            "operation": self.operation,
            "method": self.method,
            "path_template": self.path_template,
            "status": self.status,
            "reason": self.reason,
            "stage": self.stage,
            "subject": self.subject,
            "duration_ms": self.duration_ms,
            "candidate_reads": self.candidate_reads,
            "base_reads": self.base_reads,
            "review_skipped": self.review_skipped,
        }


class AuditSink(Protocol):
    """Receive one serialized audit record per request."""

    def write(self, record: dict[str, Any]) -> None:
        """Persist one record; sink failures never change the response."""
        ...


class FileAuditSink:
    """Append one JSON line per record to a JSONL file, process-wide."""

    def __init__(self, path: Path) -> None:
        """Bind the sink to its output path; the file opens per write."""
        self._path = path
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        """Append the record as one JSON line under a process-local lock."""
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")


class LoggerAuditSink:
    """Emit records on the adapter logger (stderr by default)."""

    def write(self, record: dict[str, Any]) -> None:
        """Log one sanitized JSON line; sink failures never change the response."""
        _LOGGER.info(json.dumps(record, ensure_ascii=False, sort_keys=True))


class AuditLog:
    """Build :class:`RequestAudit` records from gate outcomes and forward them."""

    def __init__(self, sink: AuditSink) -> None:
        """Bind the log to its sink."""
        self._sink = sink

    def write(
        self,
        *,
        request_id: str,
        operation: str,
        method: str,
        path_template: str,
        status: int,
        reason: str,
        stage: str,
        subject: str,
        duration_ms: int,
        counters: dict[str, int],
    ) -> None:
        """Emit one sanitized record; sink failures never change the response."""
        record = RequestAudit(
            request_id=request_id,
            operation=operation,
            method=method,
            path_template=path_template,
            status=status,
            reason=reason,
            stage=stage,
            subject=subject,
            duration_ms=duration_ms,
            candidate_reads=int(counters.get("candidate_reads", 0)),
            base_reads=int(counters.get("base_reads", 0)),
            review_skipped=int(counters.get("review_skipped", 0)),
        )
        with contextlib.suppress(Exception):  # auditing must not break the response
            self._sink.write(record.as_dict())
