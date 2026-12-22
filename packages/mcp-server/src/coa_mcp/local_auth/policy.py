# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-request read-only policy snapshot with integrity checks.

The native loader accepts a DAO via its ``dao`` parameter, so a validated
in-memory snapshot can be injected instead of re-reading the Roles table. Each
request builds a fresh snapshot: validation and evaluation therefore use the
same bytes, and a later storage change is seen only on the next request.

The native evaluator folds a malformed policy into a plain deny. To distinguish
a broken policy (service failure) from a real permission denial, this module
validates required policies against trusted digests before evaluation.
"""

from __future__ import annotations

import hashlib
from typing import Any, Protocol

from coa_authorization.policy_evaluator import load_seed_policy

from .fixtures import BUILT_IN_ROLES, DEFAULT_ROLE, DISCOVERY_POLICY, DISCOVERY_ROLE, discovery_role_enabled

_ROLE_PARTITIONS = ("GLOBAL", "NAMESPACE_TEMPLATE")
_CEDAR_POLICY_ATTR = "cedarPolicy"


class PolicyUnavailableError(Exception):
    """A required policy is missing, empty, damaged or unreadable."""


class _PolicyDAO(Protocol):
    def get(
        self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False
    ) -> dict[str, Any] | None: ...


def _low_level(value: Any) -> Any:
    if isinstance(value, dict) and set(value.keys()) == {"S"}:
        return value["S"]
    return value


def policy_digest(text: str) -> str:
    """SHA-256 of the exact policy text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def trusted_digests() -> dict[str, str]:
    """Digests of the packaged policies trusted by this local process."""
    digests = {
        role_id: policy_digest(load_seed_policy(filename.removesuffix(".cedar")))
        for role_id, _, filename in BUILT_IN_ROLES
    }
    if discovery_role_enabled():
        digests[DISCOVERY_ROLE] = policy_digest(DISCOVERY_POLICY.read_text(encoding="utf-8"))
    return digests


class SnapshotDAO:
    """Read-only DAO view over one request's validated policy records."""

    def __init__(self, items: dict[tuple[str, str], dict[str, Any]]) -> None:
        """Bind the snapshot to its keyed policy records."""
        self._items = items

    def get(self, key: dict[str, Any], **_: Any) -> dict[str, Any] | None:
        """Return a validated record by primary key; never reads storage."""
        return self._items.get((str(key.get("PK")), str(key.get("SK"))))


def build_snapshot(role_ids: set[str], dao: _PolicyDAO) -> SnapshotDAO:
    """Read and validate default plus all required role policies.

    Returns a read-only snapshot DAO for injection into the native loader.
    Every required key is read exactly once with a strongly consistent read and
    a missing Roles table raises. A key is validated against its trusted seed
    digest; missing, empty, damaged or mismatched content fails the request.
    """
    digests = trusted_digests()
    required = {DEFAULT_ROLE, *role_ids}
    items: dict[tuple[str, str], dict[str, Any]] = {}

    for role_id in sorted(required):
        expected = digests.get(role_id)
        if expected is None:
            raise PolicyUnavailableError(f"no trusted policy for role: {role_id}")
        record: dict[str, Any] | None = None
        for partition in _ROLE_PARTITIONS:
            try:
                candidate = dao.get(
                    {"PK": partition, "SK": f"ROLE#{role_id}"},
                    consistent_read=True,
                    raise_on_missing_table=True,
                )
            except Exception as exc:
                raise PolicyUnavailableError("policy table read failed") from exc
            if candidate is not None:
                record = candidate
                break
        if record is None:
            raise PolicyUnavailableError(f"missing policy: {role_id}")
        text = _low_level(record.get(_CEDAR_POLICY_ATTR))
        if not isinstance(text, str) or not text.strip():
            raise PolicyUnavailableError(f"empty policy: {role_id}")
        if policy_digest(text) != expected:
            raise PolicyUnavailableError(f"policy content mismatch: {role_id}")
        items[(str(_low_level(record.get("PK"))), str(_low_level(record.get("SK"))))] = record

    return SnapshotDAO(items)
