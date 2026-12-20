# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cursor store tests: scope isolation, collection change, TTL and capacity."""

from __future__ import annotations

import pytest
from coa_local_control_plane.cursor import (
    CursorInvalidError,
    CursorStore,
    restriction_fingerprint,
    result_digest,
)

FINGERPRINT = "fp"


def _store(ttl: float = 300.0) -> CursorStore:
    return CursorStore(ttl_s=ttl, max_entries=4)


def test_issue_and_consume_roundtrip():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=1, digest="d1")
    state = store.consume(token, subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")
    assert state.offset == 1


def test_unknown_token_refused():
    store = _store()
    with pytest.raises(CursorInvalidError):
        store.consume("no-such-token", subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")


def test_token_consumed_once():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    store.consume(token, subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")


def test_cross_user_replay_refused():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="alice", operation="grants", fingerprint=FINGERPRINT, digest="d1")


def test_cross_operation_replay_refused():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="bob", operation="namespaces", fingerprint=FINGERPRINT, digest="d1")


def test_restriction_change_refused():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint="old", offset=0, digest="d1")
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="bob", operation="grants", fingerprint="new", digest="d1")


def test_collection_change_refused():
    store = _store()
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="before")
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="after")


def test_expired_token_refused(monkeypatch: pytest.MonkeyPatch):
    store = _store(ttl=0.0)
    token = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    monkeypatch.setattr("time.monotonic", lambda: 10**9)
    with pytest.raises(CursorInvalidError):
        store.consume(token, subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")


def test_capacity_bound_evicts_oldest():
    store = _store()
    tokens = [
        store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=offset, digest="d1")
        for offset in range(6)
    ]
    # The first two tokens were evicted by the max-entries bound (4).
    with pytest.raises(CursorInvalidError):
        store.consume(tokens[0], subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")
    with pytest.raises(CursorInvalidError):
        store.consume(tokens[1], subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")
    state = store.consume(tokens[5], subject="bob", operation="grants", fingerprint=FINGERPRINT, digest="d1")
    assert state.offset == 5


def test_tokens_are_random_and_opaque():
    store = _store()
    first = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    second = store.issue(subject="bob", operation="grants", fingerprint=FINGERPRINT, offset=0, digest="d1")
    assert first != second
    # No subject, operation or offset material in the token itself.
    assert "bob" not in first and "grants" not in first and first != "0"


def test_result_digest_is_order_sensitive():
    assert result_digest(["a", "b"]) != result_digest(["b", "a"])
    assert result_digest(["a", "b"]) == result_digest(["a", "b"])
    assert restriction_fingerprint({"ns": "a,b"}) == restriction_fingerprint({"ns": "a,b"})
