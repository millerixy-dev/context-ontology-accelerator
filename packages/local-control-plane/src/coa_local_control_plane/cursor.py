# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Short-lived opaque pagination cursors with cross-request isolation.

The cursor carries no page data: it binds the caller's subject, the operation
and a fingerprint of the decision restrictions, plus the offset into the
stable-ordered result and a digest of the full ordered key sequence. Every page
re-reads and re-verifies the collection, recomputes the digest and refuses a
cursor whose subject, operation, restrictions or collection changed. Tokens are
random, bounded, expire after a short TTL and die with the process.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass


class CursorInvalidError(Exception):
    """The cursor cannot be honored: unknown, expired, replayed across contexts or stale."""


@dataclass(frozen=True)
class CursorState:
    """The stored continuation point of one listing."""

    offset: int
    sequence_digest: str


def result_digest(keys: list[str]) -> str:
    """SHA-256 over the exact ordered key sequence; detects any collection change."""
    payload = "\n".join(keys).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def restriction_fingerprint(restrictions: dict[str, str]) -> str:
    """Stable digest of the decision restrictions bound into a cursor."""
    payload = json_canonical(restrictions).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def json_canonical(value: dict[str, str]) -> str:
    """Canonical JSON with sorted keys so equal restrictions hash equally."""
    import json

    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class CursorStore:
    """Bounded in-process store of issued continuation cursors."""

    def __init__(self, *, ttl_s: float, max_entries: int) -> None:
        """Bind the store to its lifetime and capacity bounds."""
        self._ttl_s = ttl_s
        self._max_entries = max_entries
        self._entries: dict[str, tuple[float, str, CursorState]] = {}

    def issue(
        self,
        *,
        subject: str,
        operation: str,
        fingerprint: str,
        offset: int,
        digest: str,
    ) -> str:
        """Mint one opaque cursor for this subject/operation/restriction triple."""
        self._evict_expired()
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries, key=lambda token: self._entries[token][0])
            del self._entries[oldest]
        token = secrets.token_urlsafe(24)
        self._entries[token] = (
            time.monotonic(),
            f"{subject}|{operation}|{fingerprint}",
            CursorState(offset=offset, sequence_digest=digest),
        )
        return token

    def consume(
        self,
        token: str,
        *,
        subject: str,
        operation: str,
        fingerprint: str,
        digest: str,
    ) -> CursorState:
        """Return the stored continuation or raise :class:`CursorInvalidError`.

        The stored scope (subject, operation, restriction fingerprint) must
        match the current request and the stored collection digest must equal
        the freshly recomputed one; otherwise the cursor is refused so the
        client restarts from the first page instead of seeing a shifted window.
        """
        self._evict_expired()
        entry = self._entries.pop(token, None) if isinstance(token, str) else None
        if entry is None:
            raise CursorInvalidError("unknown_or_expired_cursor")
        issued_at, stored_scope, state = entry
        del issued_at
        expected_scope = f"{subject}|{operation}|{fingerprint}"
        if stored_scope != expected_scope:
            raise CursorInvalidError("cursor_scope_mismatch")
        if state.sequence_digest != digest:
            raise CursorInvalidError("collection_changed")
        return state

    def _evict_expired(self) -> None:
        now = time.monotonic()
        expired = [token for token, (issued_at, _, _) in self._entries.items() if now - issued_at > self._ttl_s]
        for token in expired:
            del self._entries[token]
