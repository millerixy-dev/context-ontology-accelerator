# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The four read-only control-plane operations the Profile needs.

Each processor follows the same fail-closed order: platform listing decision,
reviewed grants (one shared pass), token-restriction narrowing, projection,
stable ordering and server-side paginated slicing. Native pieces are reused
where the design pins them (grant id encoding, summary shape, schema-visibility
withholding, namespace summaries, the platform-roles and namespace-role
handlers); local replacements cover candidate reading, verification and
pagination. All failures are caller-safe: reasons name the phase, never the
storage.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from coa_authorization.schema_visibility import VIEW_SOURCE_NAMESPACES, to_namespace_list
from coa_common.constants import validate_id, validate_namespace_id
from coa_control_plane.grants.list_principal_grants_handler import (
    _to_grant_summary,  # noqa: PLC2701  # deliberate native reuse, pinned by contract tests
)
from coa_control_plane.grants.schema_visibility import (
    withhold_principal_grant_overrides,  # deliberate native reuse
)
from coa_control_plane.namespace.list_handler import (
    _CROSS_NAMESPACE_ROLES,  # noqa: PLC2701  # deliberate native reuse
)
from coa_control_plane.namespace.list_handler import (
    _to_summary as _namespace_summary,  # noqa: PLC2701  # deliberate native reuse
)
from coa_control_plane.roles.list_platform_roles_handler import (
    handler as native_list_platform_roles,
)
from coa_control_plane.roles.namespace_roles_handler import (
    handler as native_namespace_roles,
)
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.review import ReviewedGrants
from coa_mcp.local_auth.service import (
    DENIED,
    SERVICE_UNAVAILABLE,
    AuthorizationService,
)

from .config import GRANTS_PAGE_MAX, NAMESPACES_PAGE_MAX
from .cursor import CursorInvalidError, CursorStore, restriction_fingerprint, result_digest

PLATFORM_RESOURCE = "GLOBAL"
SELF_PRINCIPAL = "me"


class OperationError(Exception):
    """A caller-safe operation failure with HTTP status, stable reason and audit phase.

    ``extra_body`` merges additional contract members into the modeled error
    body — the ValidationError ``path`` JSON pointer, for instance — without
    ever carrying caller-hostile content.
    """

    def __init__(
        self,
        *,
        status: int,
        reason: str,
        message: str,
        stage: str = "",
        counters: dict[str, int] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        """Bind the HTTP status, the stable audit reason, the caller-safe message and phase."""
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message
        self.stage = stage
        self.counters = counters or {}
        self.extra_body = extra_body or {}


@dataclass
class OperationResult:
    """A successful operation: modeled body plus audit annotations.

    ``headers`` carries operation-specific response headers (the idempotent
    replay marker); the gate always adds no-store and the request id itself.
    """

    status: int
    body: dict[str, Any]
    reason: str = ""
    counters: dict[str, int] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ListingDeps:
    """The services and stores one listing request needs."""

    authz: AuthorizationService
    roles_dao: Any
    namespaces_dao: Any
    cursors: CursorStore


def _restricted(restrictions: tuple[str, ...] | None, namespace_id: str) -> bool:
    """True when the token restriction allows the namespace (None means unrestricted)."""
    return restrictions is None or namespace_id in restrictions


def _restriction_fingerprint(restrictions: tuple[str, ...] | None) -> str:
    return restriction_fingerprint({"ns": "" if restrictions is None else ",".join(sorted(restrictions))})


def _cursor_page(
    *,
    deps: ListingDeps,
    subject: str,
    operation: str,
    restrictions: tuple[str, ...] | None,
    next_token: str | None,
    ordered_keys: list[str],
    limit: int,
) -> tuple[int, str | None]:
    """Validate the page window for a freshly re-read collection.

    Returns ``(offset, next_token)``. A cursor that is unknown, replayed across
    a different subject/operation/restriction, or bound to a changed collection
    raises :class:`OperationError` with ``invalid-cursor`` so the client
    restarts from the first page.
    """
    digest = result_digest(ordered_keys)
    fingerprint = _restriction_fingerprint(restrictions)
    if next_token:
        try:
            state = deps.cursors.consume(
                next_token,
                subject=subject,
                operation=operation,
                fingerprint=fingerprint,
                digest=digest,
            )
        except CursorInvalidError:
            raise OperationError(
                status=400,
                reason="invalid-cursor",
                message="The continuation token is no longer valid. Reload from the first page.",
            ) from None
        offset = state.offset
        if offset >= len(ordered_keys):
            raise OperationError(
                status=400,
                reason="invalid-cursor",
                message="The continuation token points past the current result set. Reload from the first page.",
            )
    else:
        offset = 0
    page_end = offset + limit
    has_more = page_end < len(ordered_keys)
    next_out = None
    if has_more:
        next_out = deps.cursors.issue(
            subject=subject,
            operation=operation,
            fingerprint=fingerprint,
            offset=page_end,
            digest=digest,
        )
    return offset, next_out


def _parse_page_params(
    max_results_raw: str | None,
    next_token_raw: str | None,
    *,
    page_max: int,
) -> tuple[int, str | None]:
    """Validate ``maxResults``/``nextToken``; malformed input is a 400."""
    if max_results_raw is None:
        limit = page_max
    else:
        try:
            limit = int(max_results_raw)
        except (TypeError, ValueError) as exc:
            raise OperationError(
                status=400, reason="invalid-request", message="maxResults must be an integer."
            ) from exc
        if not 1 <= limit <= page_max:
            raise OperationError(
                status=400, reason="invalid-request", message=f"maxResults must be between 1 and {page_max}."
            )
    if next_token_raw is not None and (not isinstance(next_token_raw, str) or len(next_token_raw) > 512):
        raise OperationError(status=400, reason="invalid-request", message="nextToken is malformed.")
    return limit, next_token_raw


# ---------------------------------------------------------------------------
# ListPrincipalGrants(me)


def list_principal_grants_me(
    *,
    deps: ListingDeps,
    identity: PrincipalIdentity,
    restrictions: tuple[str, ...] | None,
    query_params: dict[str, str],
    principal_id: str,
) -> OperationResult:
    """Serve ``GET /principals/{principalId}/grants`` for the caller only.

    The native handler reads candidates from the PrincipalIndex without
    base-table verification and pages with claim-ordered index cursors; the
    local ``me`` processor keeps the native grant id encoding, summary shape
    and schema-visibility withholding while replacing the candidate read with
    the strongly consistent review and the cursor with a server-side opaque
    token bound to the caller, the restrictions and the collection digest.
    """
    if principal_id != SELF_PRINCIPAL:
        raise OperationError(
            status=403,
            reason="self-only",
            message="Access denied. Use 'me' to query your own grants.",
        )
    limit, next_token = _parse_page_params(
        query_params.get("maxResults"), query_params.get("nextToken"), page_max=GRANTS_PAGE_MAX
    )

    bundle = deps.authz.authorize_listing_bundle(identity, with_field_visibility=True)
    _ensure_listing_allowed(bundle.decision)
    assert bundle.view_source is not None  # with_field_visibility=True
    reviewed = bundle.reviewed
    counters = {
        "candidate_reads": reviewed.candidate_count,
        "base_reads": reviewed.base_reads,
        "review_skipped": reviewed.skipped_deleted,
    }

    # Token restrictions narrow domain records before projection; GLOBAL stays
    # platform semantics and is never restricted by a namespace claim.
    visible = [
        item
        for item in reviewed.items
        if str(item.get("resourceId", "")) == PLATFORM_RESOURCE
        or _restricted(restrictions, str(item.get("resourceId", "")))
    ]
    summaries = [_to_grant_summary(item) for item in visible]
    summaries = _withhold_by_view_source(summaries, bundle.view_source.namespaces)
    summaries.sort(key=lambda summary: str(summary.get("grantId", "")))
    ordered_keys = [str(summary.get("grantId", "")) for summary in summaries]

    offset, next_out = _cursor_page(
        deps=deps,
        subject=identity.user_id,
        operation="grants",
        restrictions=restrictions,
        next_token=next_token,
        ordered_keys=ordered_keys,
        limit=limit,
    )
    page = summaries[offset : offset + limit]
    body: dict[str, Any] = {"grants": page}
    if next_out:
        body["nextToken"] = next_out
    return OperationResult(status=200, body=body, counters=counters)


def _withhold_by_view_source(summaries: list[dict[str, Any]], namespaces: frozenset[str]) -> list[dict[str, Any]]:
    """Apply the native schema-visibility withholding over a computed view-source set.

    Reuses the native ``withhold_principal_grant_overrides`` through the same
    authorizer-context key the API Gateway authorizer would emit, so the field
    rules cannot drift between the two paths.
    """
    event = {"requestContext": {"authorizer": {VIEW_SOURCE_NAMESPACES: to_namespace_list(sorted(namespaces))}}}
    return withhold_principal_grant_overrides(summaries, event)


# ---------------------------------------------------------------------------
# ListPlatformRoles


def list_platform_roles(
    *,
    deps: ListingDeps,
    identity: PrincipalIdentity,
    restrictions: tuple[str, ...] | None,
) -> OperationResult:
    """Serve ``GET /roles``: the platform role catalog.

    The native handler is invoked unchanged (its GLOBAL-partition read and
    ``default`` exclusion are exactly the platform catalog semantics). The
    adapter pre-checks table readability for a 503 mapping the native handler
    cannot express, and normalizes ``isBuiltIn`` to a real boolean because the
    local fixture writes the native string form.
    """
    try:
        probe = deps.roles_dao.get(
            {"PK": "GLOBAL", "SK": "ROLE#default"},
            consistent_read=True,
            raise_on_missing_table=True,
        )
    except Exception as exc:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The role catalog is not readable right now.",
            stage="policy",
        ) from exc
    if probe is None:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The role catalog is not readable right now.",
            stage="policy",
        )

    event = {"httpMethod": "GET", "path": "/roles"}
    response = native_list_platform_roles(event, None)
    status = int(response.get("statusCode", 500))
    if status != 200:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The role catalog is not readable right now.",
            stage="policy",
        )
    body = json.loads(response["body"])
    roles = [_normalize_built_in(role) for role in body.get("roles", [])]
    return OperationResult(status=200, body={"roles": roles})


# ---------------------------------------------------------------------------
# ListNamespaces


def list_namespaces(
    *,
    deps: ListingDeps,
    identity: PrincipalIdentity,
    restrictions: tuple[str, ...] | None,
    query_params: dict[str, str],
) -> OperationResult:
    """Serve ``GET /namespaces``: spaces the caller can currently reach.

    Platform roles keep the native cross-namespace rule (the listing shows the
    active spaces, each narrowed by the token restriction); every other caller
    sees only namespaces their reviewed grants name. Metadata for a granted
    namespace that cannot be read is a fault, not an omission: a silently
    missing space would read like a revocation.
    """
    limit, next_token = _parse_page_params(
        query_params.get("maxResults"), query_params.get("nextToken"), page_max=NAMESPACES_PAGE_MAX
    )

    bundle = deps.authz.authorize_listing_bundle(identity)
    _ensure_listing_allowed(bundle.decision)
    reviewed: ReviewedGrants = bundle.reviewed
    counters = {
        "candidate_reads": reviewed.candidate_count,
        "base_reads": reviewed.base_reads,
        "review_skipped": reviewed.skipped_deleted,
    }

    global_roles = {
        str(item.get("role", "")) for item in reviewed.items if str(item.get("resourceId", "")) == PLATFORM_RESOURCE
    }
    cross_namespace = bool(_CROSS_NAMESPACE_ROLES.intersection(global_roles))

    try:
        if cross_namespace:
            records = _scan_active_namespaces(deps.namespaces_dao, restrictions)
        else:
            records = _metadata_for_reviewed_domains(deps.namespaces_dao, reviewed.items, restrictions)
    except OperationError:
        raise
    except Exception as exc:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The namespace catalog is not readable right now.",
            stage="metadata",
        ) from exc

    summaries = []
    ordered_keys = []
    for record in records:
        try:
            summaries.append(_namespace_summary(record))
        except Exception as exc:
            raise OperationError(
                status=503,
                reason="service-unavailable",
                message="A namespace record is unreadable.",
                stage="metadata",
            ) from exc
        ordered_keys.append(str(record.get("namespaceId", "")))
    summaries.sort(key=lambda ns: (str(ns.name), str(ns.namespace_id)))
    ordered_keys.sort()

    offset, next_out = _cursor_page(
        deps=deps,
        subject=identity.user_id,
        operation="namespaces",
        restrictions=restrictions,
        next_token=next_token,
        ordered_keys=ordered_keys,
        limit=limit,
    )
    page = summaries[offset : offset + limit]
    body: dict[str, Any] = {"namespaces": [_jsonable(ns.model_dump(by_alias=True, exclude_none=True)) for ns in page]}
    if next_out:
        body["nextToken"] = next_out
    return OperationResult(status=200, body=body, counters=counters)


def _scan_active_namespaces(namespaces_dao: Any, restrictions: tuple[str, ...] | None) -> list[dict[str, Any]]:
    """Every ACTIVE METADATA record, narrowed by the token restriction.

    Only cross-namespace platform roles reach this path; the scan reads the
    whole table so an unbounded page loop is bounded by the fixture catalog.
    """
    records: list[dict[str, Any]] = []
    start_key: dict[str, Any] | None = None
    while True:
        result = namespaces_dao.scan(
            filter_expression="SK = :sk",
            expression_values={":sk": "METADATA"},
            exclusive_start_key=start_key,
        )
        records.extend(result.items)
        start_key = result.last_evaluated_key
        if not start_key:
            break
    active = []
    for record in records:
        if str(record.get("status", "ACTIVE")) != "ACTIVE":
            continue
        if not _restricted(restrictions, str(record.get("namespaceId", ""))):
            continue
        active.append(record)
    return active


def _metadata_for_reviewed_domains(
    namespaces_dao: Any,
    reviewed_items: list[dict[str, Any]],
    restrictions: tuple[str, ...] | None,
) -> list[dict[str, Any]]:
    """Metadata records for the reviewed domain grants, with missing = fault.

    GLOBAL grants name no space; token-restricted domains are narrowed before
    any metadata read so a restricted space never produces a lookup.
    """
    domain_ids: set[str] = set()
    for item in reviewed_items:
        resource_id = str(item.get("resourceId", ""))
        if resource_id == PLATFORM_RESOURCE or not resource_id:
            continue
        if not _restricted(restrictions, resource_id):
            continue
        domain_ids.add(resource_id)
    if not domain_ids:
        return []
    keys = [{"PK": f"NS#{ns_id}", "SK": "METADATA"} for ns_id in sorted(domain_ids)]
    records = namespaces_dao.batch_get(keys)
    by_id = {str(record.get("namespaceId", "")): record for record in records}
    missing = sorted(domain_ids - set(by_id))
    if missing:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="A namespace record is unreadable.",
            stage="metadata",
        )
    active = []
    for ns_id in sorted(domain_ids):
        record = by_id[ns_id]
        if str(record.get("status", "ACTIVE")) != "ACTIVE":
            continue
        active.append(record)
    return active


# ---------------------------------------------------------------------------
# GetNamespaceRole


def get_namespace_role(
    *,
    deps: ListingDeps,
    identity: PrincipalIdentity,
    restrictions: tuple[str, ...] | None,
    path_params: dict[str, str],
) -> OperationResult:
    """Serve ``GET /namespaces/{namespaceId}/roles/{roleId}`` for the caller's domain.

    Order matters: validate the path, apply the token restriction before any
    authorization read, decide with the existing single-domain ``require``
    semantics (no roles deny early), then reuse the native handler for the
    ``NS#<uuid>/ROLE#<roleId>`` detail read. A missing domain-role copy stays a
    404 — the template policy must never be substituted for it.
    """
    namespace_id = path_params.get("namespaceId", "")
    role_id = path_params.get("roleId", "")
    try:
        validate_namespace_id(namespace_id)
        validate_id(role_id, "roleId")
    except ValueError as exc:
        raise OperationError(status=400, reason="invalid-request", message=str(exc)) from exc
    if not _restricted(restrictions, namespace_id):
        raise OperationError(
            status=403,
            reason="namespace-restricted",
            message="Access denied for this namespace.",
        )

    decision = deps.authz.require(identity, "viewNamespace", namespace_id)
    if decision.code == SERVICE_UNAVAILABLE:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The authorization backend is not readable right now.",
            stage="authorization",
            counters=_decision_counters(decision),
        )
    if not decision.allowed or decision.code == DENIED:
        raise OperationError(
            status=403,
            reason="cedar-denied",
            message="Access denied for this namespace.",
            counters=_decision_counters(decision),
        )

    event = {
        "httpMethod": "GET",
        "path": f"/namespaces/{namespace_id}/roles/{role_id}",
        "pathParameters": {"namespaceId": namespace_id, "roleId": role_id},
    }
    response = native_namespace_roles(event, None)
    status = int(response.get("statusCode", 500))
    if status == 404:
        raise OperationError(
            status=404,
            reason="role-not-found",
            message="Role not found",
            counters=_decision_counters(decision),
        )
    if status != 200:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The role detail is not readable right now.",
            stage="metadata",
            counters=_decision_counters(decision),
        )
    body = json.loads(response["body"])
    role = body.get("role")
    if isinstance(role, dict):
        body["role"] = _normalize_built_in(role)
    return OperationResult(status=200, body=body, counters=_decision_counters(decision))


# ---------------------------------------------------------------------------
# Shared helpers


def _ensure_listing_allowed(decision: Any) -> None:
    """Map the platform listing decision to 403/503 or accept it."""
    if decision.code == SERVICE_UNAVAILABLE:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The authorization backend is not readable right now.",
            stage="authorization",
            counters=_decision_counters(decision),
        )
    if not decision.allowed:
        raise OperationError(
            status=403,
            reason="cedar-denied",
            message="Access denied.",
            counters=_decision_counters(decision),
        )


def _decision_counters(decision: Any) -> dict[str, int]:
    return {
        "candidate_reads": decision.candidate_count,
        "base_reads": decision.base_reads,
        "review_skipped": decision.skipped_deleted,
    }


def _jsonable(value: Any) -> Any:
    """Convert boto3 Decimal values so the JSON response layer cannot fail.

    The resource-level DAO returns numbers as ``Decimal``; the native Lambda
    path serialized them with ``default=str``. Integral values become ints, so
    the generated client reads the model's number type unchanged.
    """
    from decimal import Decimal

    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _normalize_built_in(record: dict[str, Any]) -> dict[str, Any]:
    """Normalize ``isBuiltIn`` to a real boolean in a reused native response."""
    value = record.get("isBuiltIn")
    if isinstance(value, bool):
        return record
    if value is None:
        record["isBuiltIn"] = False
    elif isinstance(value, str):
        record["isBuiltIn"] = value.strip().lower() == "true"
    else:
        record["isBuiltIn"] = bool(value)
    return record
