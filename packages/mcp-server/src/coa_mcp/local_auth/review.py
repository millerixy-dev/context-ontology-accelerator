# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Grant review adapter: verify index candidates against the base table.

``resolve_profile`` merges roles straight from the PrincipalIndex GSI, which
can be stale for a short window after a grant is deleted. This adapter keeps
each candidate's primary key, re-reads it from the base table with a strongly
consistent read and only trusts the base-table value. Any read error (missing
table, index failure, base-table error) fails the whole request so a partial
result is never used to grant access.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from coa_common import build_principal_keys
from coa_common.data_restrictions import read_principal_grants


class GrantReadError(Exception):
    """An authorization-critical grant read failed; the request must fail closed."""


class GrantDAO(Protocol):
    """DAO interface for paginated PrincipalIndex reads."""

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        """Return every matching item across all pages."""
        ...


class BaseDAO(Protocol):
    """DAO interface for strongly consistent base-table reads."""

    def get(
        self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False
    ) -> dict[str, Any] | None:
        """Fetch one item by primary key."""
        ...


@dataclass
class ReviewedGrants:
    """Base-table-verified grants plus the raw candidate count."""

    items: list[dict[str, Any]] = field(default_factory=list)
    candidate_count: int = 0
    base_reads: int = 0
    skipped_deleted: int = 0


def _low_level(value: Any) -> Any:
    """Unwrap a low-level AttributeValue if present."""
    if isinstance(value, dict) and set(value.keys()) == {"S"}:
        return value["S"]
    return value


def _field(item: dict[str, Any], name: str) -> Any:
    return _low_level(item.get(name))


def collect_reviewed_grants(
    identity: Any,
    *,
    candidate_dao: GrantDAO,
    base_dao: BaseDAO,
) -> ReviewedGrants:
    """Read every grant candidate for the identity and verify each against the base table.

    Domain-independent core of :func:`review_grants`: all principal keys (stable
    id, verified email, current groups) are queried across every
    ``PrincipalIndex`` page, deduplicated by primary key and re-read from the
    base table with a strongly consistent read. Confirmed records of ANY domain
    are returned so the platform listing can see the caller's full grant set;
    the single-domain ``review_grants`` projects them afterwards.

    Args:
        identity: object with ``user_id``, ``email`` and ``groups`` attributes.
        candidate_dao: DAO bound to the grant table for PrincipalIndex reads.
        base_dao: DAO bound to the grant table for strongly consistent base reads.
    """
    principal_keys = build_principal_keys(
        user_id=identity.user_id,
        email=getattr(identity, "email", ""),
        groups=list(getattr(identity, "groups", ())),
    )
    try:
        candidates = read_principal_grants(candidate_dao, principal_keys)
    except Exception as exc:
        raise GrantReadError("grant candidate read failed") from exc

    # Dedupe by primary key; a single grant can surface under multiple principal keys.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for item in candidates:
        pk, sk = _field(item, "PK"), _field(item, "SK")
        if not isinstance(pk, str) or not isinstance(sk, str):
            raise GrantReadError("grant candidate has invalid primary key")
        unique.setdefault((pk, sk), item)

    reviewed = ReviewedGrants(candidate_count=len(candidates))
    for (pk, sk), item in unique.items():
        try:
            confirmed = base_dao.get(
                {"PK": pk, "SK": sk},
                consistent_read=True,
                raise_on_missing_table=True,
            )
        except Exception as exc:
            raise GrantReadError("base-table grant verification failed") from exc
        reviewed.base_reads += 1
        if confirmed is None:
            reviewed.skipped_deleted += 1
            continue

        # The confirmed record is authoritative; reject a key/content mismatch.
        if _field(confirmed, "PK") != pk or _field(confirmed, "SK") != sk:
            raise GrantReadError("base-table record key mismatch")
        if _field(item, "role") != _field(confirmed, "role"):
            raise GrantReadError("base-table record role mismatch")
        reviewed.items.append(confirmed)
    return reviewed


def review_grants(
    identity: Any,
    *,
    candidate_dao: GrantDAO,
    base_dao: BaseDAO,
    domain: str,
) -> ReviewedGrants:
    """Read all grant candidates for the identity and verify each against the base table.

    Single-domain projection over :func:`collect_reviewed_grants`: only
    ``GLOBAL`` and records whose ``resourceId`` equals *domain* participate.
    Other-domain records are verified (revocation-critical) but not projected.

    Args:
        identity: object with ``user_id``, ``email`` and ``groups`` attributes.
        candidate_dao: DAO bound to the grant table for PrincipalIndex reads.
        base_dao: DAO bound to the grant table for strongly consistent base reads.
        domain: target namespace UUID, used to reject cross-domain records.
    """
    reviewed = collect_reviewed_grants(identity, candidate_dao=candidate_dao, base_dao=base_dao)
    projected = [item for item in reviewed.items if _field(item, "resourceId") in {"GLOBAL", domain}]
    return ReviewedGrants(
        items=projected,
        candidate_count=reviewed.candidate_count,
        base_reads=reviewed.base_reads,
        skipped_deleted=reviewed.skipped_deleted,
    )
