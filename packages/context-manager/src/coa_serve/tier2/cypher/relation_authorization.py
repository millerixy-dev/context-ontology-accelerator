# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Explicit, request-scoped permission for relation queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from coa_model_runtime.lpg import Name, Version, _Contract
from pydantic import AwareDatetime, PositiveInt

from .authorization import QueryAccessDeniedError


class RelationGrant(_Contract):
    """A server-owned grant; never derived from a query or legacy order grant."""

    subject: str
    domain: Version
    graph_source: Version
    start_label: Name
    filter_field: Name
    allowed_values: frozenset[str]
    path: tuple[Name, ...]
    readable_fields: frozenset[tuple[Name, Name]]
    valid_from: AwareDatetime
    valid_until: AwareDatetime
    revision: PositiveInt
    right: Literal["query"] = "query"


@dataclass(frozen=True)
class RelationRequest:
    """The bound query scope to be approved before executing any statement."""

    start_label: str
    filter_field: str
    filter_value: str
    path: tuple[str, ...]
    fields: frozenset[tuple[str, str]]


@dataclass(frozen=True)
class RelationDecision:
    """An immutable copy of the approved grant for final-column checking."""

    grant: RelationGrant

    def require_readable(self, fields: frozenset[tuple[str, str]]) -> None:
        """Check every final physical field under the same grant."""
        if not fields or not fields <= self.grant.readable_fields:
            raise QueryAccessDeniedError("relation.fields")


def decide_relation(
    grants: tuple[RelationGrant, ...],
    *,
    subject: str | None,
    domain: str,
    graph_source: str,
    request: RelationRequest,
    now: datetime | None = None,
) -> RelationDecision:
    """Select a unique latest rule and require all query dimensions to match."""
    current = now if now is not None else datetime.now(UTC)
    if not subject or current.tzinfo is None:
        raise QueryAccessDeniedError("relation.subject")
    candidates = [
        grant
        for grant in grants
        if (
            grant.subject == subject
            and grant.domain == domain
            and grant.graph_source == graph_source
            and grant.start_label == request.start_label
            and grant.filter_field == request.filter_field
            and grant.path == request.path
        )
    ]
    if not candidates:
        raise QueryAccessDeniedError("relation.grant_missing")
    revision = max(grant.revision for grant in candidates)
    latest = [grant for grant in candidates if grant.revision == revision]
    if len(latest) != 1:
        raise QueryAccessDeniedError("relation.grant_ambiguous")
    grant = latest[0]
    if not (grant.valid_from <= current < grant.valid_until):
        raise QueryAccessDeniedError("relation.grant_expired")
    if (
        not grant.allowed_values
        or request.start_label != grant.start_label
        or request.filter_field != grant.filter_field
        or request.filter_value not in grant.allowed_values
        or request.path != grant.path
    ):
        raise QueryAccessDeniedError("relation.scope")
    decision = RelationDecision(grant)
    decision.require_readable(request.fields)
    return decision
