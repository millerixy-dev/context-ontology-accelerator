# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Protocol-independent request-level authorization service.

The service composes the native Cedar evaluator with the local grant review
and policy-snapshot adapters. It never modifies native modules. All inputs are
explicit: a trusted identity, a server-fixed action and a validated target
namespace UUID. Denials and failures are mapped to caller-safe codes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from coa_authorization.policy_evaluator import evaluate
from coa_authorization.policy_loader import load_policies_for_roles
from coa_authorization.schema_visibility import PLATFORM_NAMESPACE

from .fixtures import DEFAULT_ROLE
from .policy import PolicyUnavailableError, build_snapshot
from .review import BaseDAO, GrantDAO, GrantReadError, ReviewedGrants, collect_reviewed_grants, review_grants

VIEW_ONTOLOGY = "viewOntology"
RESOURCE_TYPE = "Namespace"
PLATFORM_RESOURCE_ID = "*"
"""Cedar resource id of platform listing routes: no single namespace UUID."""
VIEW_SOURCE = "viewSource"
SOURCE_RESOURCE_TYPE = "Source"
ALLOWED = "ALLOWED"
DENIED = "NAMESPACE_UNAVAILABLE"
SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"


@dataclass
class Decision:
    """The authorization outcome with caller-safe code and audit counters."""

    code: str
    allowed: bool
    global_roles: list[str]
    resource_roles: list[dict[str, str]]
    candidate_count: int = 0
    base_reads: int = 0
    skipped_deleted: int = 0
    probe_calls: int = 0

    @property
    def reject_layer(self) -> str:
        """The rejection layer for audit when the request was denied."""
        if self.allowed:
            return ""
        return "service-unavailable" if self.code == SERVICE_UNAVAILABLE else "cedar-denied"


@dataclass
class ViewSourceDecision:
    """Per-domain ``viewSource`` outcome for the caller's own grant listing.

    ``namespaces`` holds the domain UUIDs whose grant overrides stay visible;
    the platform wildcard is included when a global role grants ``viewSource``
    platform-wide. A service failure keeps ``allowed`` false and the code
    ``SERVICE_UNAVAILABLE`` so the listing fails closed instead of stripping
    overrides because of an outage.
    """

    code: str
    namespaces: frozenset[str]
    candidate_count: int = 0
    base_reads: int = 0
    skipped_deleted: int = 0

    @property
    def failed(self) -> bool:
        """True when the evaluation itself failed (dependency or policy fault)."""
        return self.code == SERVICE_UNAVAILABLE


@dataclass
class ListingBundle:
    """One reviewed-grants read serving the platform listing phases together.

    ``decision`` is the ``Namespace::*`` listing outcome; ``reviewed`` holds the
    base-table-verified grants for the listing itself; ``view_source`` is the
    per-domain field-visibility outcome (``None`` when not requested or when
    the listing was already denied).
    """

    decision: Decision
    reviewed: ReviewedGrants
    view_source: ViewSourceDecision | None = None


class AuthorizationService:
    """Request-level Cedar authorization over reviewed grants and validated policies."""

    def __init__(self, *, candidate_dao: GrantDAO, base_dao: BaseDAO, policy_dao: BaseDAO) -> None:
        """Bind the service to the grant and policy DAOs."""
        self._candidate_dao = candidate_dao
        self._base_dao = base_dao
        self._policy_dao = policy_dao

    def require(
        self,
        identity: Any,
        action: str,
        domain: str,
        *,
        probe: Any | None = None,
        context: dict[str, str] | None = None,
    ) -> Decision:
        """Authorize ``action`` on ``domain`` for the trusted identity.

        ``probe`` is an optional discovery probe; on an allowed decision it is
        invoked exactly once with the target UUID. Denials and failures never
        invoke it. ``context`` supplies request-time Cedar facts (e.g.
        ``namespaceStatus``) without widening the caller's control.
        """
        return self._decide_domain(identity, action, domain, resource_type=RESOURCE_TYPE, probe=probe, context=context)

    def require_on_resource(
        self,
        identity: Any,
        action: str,
        domain: str,
        *,
        resource_type: str,
        probe: Any | None = None,
        context: dict[str, str] | None = None,
    ) -> Decision:
        """Authorize ``action`` on a specific resource type inside ``domain``.

        Same fail-closed path as :meth:`require` (no roles deny early) with the
        resource type parameterized — e.g. ``viewOntology`` on ``Ontology`` for
        the ontology routes. ``probe`` is invoked exactly once with the target
        UUID on an allowed decision, mirroring :meth:`require`. ``context``
        supplies server-side Cedar facts (e.g. the trusted
        ``namespaceStatus``); it is computed by the entry, never taken from
        the request, so the caller cannot widen its own authority. Domain
        roles participate only in their own domain's decision, and the MCP
        Namespace judgment is untouched.
        """
        return self._decide_domain(identity, action, domain, resource_type=resource_type, probe=probe, context=context)

    def authorize_listing(
        self,
        identity: Any,
        *,
        action: str = "list",
    ) -> Decision:
        """Authorize a platform listing action on ``Namespace::*``.

        Unlike :meth:`require`, there is no early deny: a principal without any
        role still reaches Cedar under the validated default policy, matching
        the native default policy's grant to every authenticated principal to
        list namespaces (business filtering happens in the listing itself).
        Only platform (GLOBAL) roles participate; domain roles never widen a
        platform-wide decision. The default policy is always validated, and
        every required role policy must load or the request fails closed.
        """
        return self.authorize_listing_bundle(identity, action=action).decision

    def authorize_listing_bundle(
        self,
        identity: Any,
        *,
        action: str = "list",
        with_field_visibility: bool = False,
    ) -> ListingBundle:
        """One reviewed-grants read serving the listing decision and phases.

        ``with_field_visibility`` additionally evaluates the per-domain
        ``viewSource`` set the grant summaries need. The listing decision, the
        reviewed items and (when requested) the visibility set then share a
        single base-table-verified read, so the audit counters describe one
        review pass and no phase sees a different grant set.
        """
        try:
            reviewed = collect_reviewed_grants(identity, candidate_dao=self._candidate_dao, base_dao=self._base_dao)
        except GrantReadError:
            return ListingBundle(Decision(SERVICE_UNAVAILABLE, False, [], []), ReviewedGrants())

        global_roles = _project_global_roles(reviewed.items)
        decision = self._evaluate(
            identity,
            action=action,
            resource_type=RESOURCE_TYPE,
            resource_id=PLATFORM_RESOURCE_ID,
            global_roles=global_roles,
            resource_roles=[],
            resource_attrs={"namespace": PLATFORM_RESOURCE_ID},
            reviewed=reviewed,
            required_role_ids=set(global_roles),
        )
        if not decision.allowed:
            return ListingBundle(decision, reviewed)
        view_source: ViewSourceDecision | None = None
        if with_field_visibility:
            view_source = self._view_source_from_review(identity, reviewed, global_roles)
            if view_source.failed:
                failed = Decision(
                    SERVICE_UNAVAILABLE,
                    False,
                    global_roles,
                    [],
                    candidate_count=reviewed.candidate_count,
                    base_reads=reviewed.base_reads,
                    skipped_deleted=reviewed.skipped_deleted,
                )
                return ListingBundle(failed, reviewed, view_source)
        return ListingBundle(decision, reviewed, view_source)

    def view_source_domains(self, identity: Any) -> ViewSourceDecision:
        """Compute the domains whose grant overrides the caller may see.

        Evaluates ``viewSource`` on ``Source`` for every domain in the caller's
        reviewed grants plus the platform wildcard, so a global schema-visible
        role keeps overrides visible across the whole listing. A domain's roles
        participate only in that domain's decision. Every policy any decision
        depends on (default, platform and all domain roles) is validated before
        evaluation; a missing, damaged or unreadable policy fails the whole
        request instead of silently stripping overrides.
        """
        try:
            reviewed = collect_reviewed_grants(identity, candidate_dao=self._candidate_dao, base_dao=self._base_dao)
        except GrantReadError:
            return ViewSourceDecision(SERVICE_UNAVAILABLE, frozenset())
        return self._view_source_from_review(identity, reviewed, _project_global_roles(reviewed.items))

    def _view_source_from_review(
        self,
        identity: Any,
        reviewed: ReviewedGrants,
        global_roles: list[str],
    ) -> ViewSourceDecision:
        """Evaluate the ``viewSource`` domain set over an already-reviewed grant set."""
        domain_roles = _project_domain_roles(reviewed.items)
        domain_role_ids = {role["role"] for roles in domain_roles.values() for role in roles}
        counters = {
            "candidate_count": reviewed.candidate_count,
            "base_reads": reviewed.base_reads,
            "skipped_deleted": reviewed.skipped_deleted,
        }
        required_role_ids = {DEFAULT_ROLE, *global_roles, *domain_role_ids}
        try:
            snapshot = build_snapshot(required_role_ids, self._policy_dao)
            policies = load_policies_for_roles(
                role_ids=required_role_ids,
                table_name="",
                region="",
                dao=snapshot,  # type: ignore[arg-type]
            )
            if not policies.strip():
                raise PolicyUnavailableError("no policies loaded from validated snapshot")
        except PolicyUnavailableError:
            return ViewSourceDecision(SERVICE_UNAVAILABLE, frozenset(), **counters)

        # Platform wildcard first: a global role with platform-wide viewSource
        # keeps every grant's overrides visible, matching the native
        # ``viewSourceNamespaces`` computation.
        candidates = [PLATFORM_NAMESPACE, *sorted(domain_roles)]
        allowed: set[str] = set()
        for candidate in candidates:
            if candidate == PLATFORM_NAMESPACE:
                roles: list[dict[str, str]] = []
            else:
                roles = domain_roles[candidate]
            try:
                result = evaluate(
                    policies=policies,
                    user_id=identity.user_id,
                    action=VIEW_SOURCE,
                    resource_type=SOURCE_RESOURCE_TYPE,
                    resource_id=candidate,
                    global_roles=global_roles,
                    resource_roles=roles,
                    resource_attrs={"namespace": candidate},
                )
            except Exception:
                return ViewSourceDecision(SERVICE_UNAVAILABLE, frozenset(), **counters)
            if result.allowed:
                allowed.add(candidate)
        return ViewSourceDecision(ALLOWED, frozenset(allowed), **counters)

    def _decide_domain(
        self,
        identity: Any,
        action: str,
        domain: str,
        *,
        resource_type: str,
        probe: Any | None = None,
        context: dict[str, str] | None = None,
    ) -> Decision:
        """Single-domain decision path shared by ``require`` and ``require_on_resource``."""
        try:
            reviewed = review_grants(
                identity, candidate_dao=self._candidate_dao, base_dao=self._base_dao, domain=domain
            )
        except GrantReadError:
            return Decision(SERVICE_UNAVAILABLE, False, [], [])

        global_roles, resource_roles = _project_roles(reviewed.items, domain)
        if not global_roles and not resource_roles:
            return Decision(
                DENIED,
                False,
                global_roles,
                resource_roles,
                candidate_count=reviewed.candidate_count,
                base_reads=reviewed.base_reads,
                skipped_deleted=reviewed.skipped_deleted,
            )

        role_ids = {*global_roles, *(role["role"] for role in resource_roles)}
        try:
            snapshot = build_snapshot(role_ids, self._policy_dao)
            # Inject the validated snapshot into the native loader via its dao
            # parameter so validation and evaluation use the same bytes and the
            # loader never re-reads the Roles table.
            policies = load_policies_for_roles(
                role_ids={DEFAULT_ROLE, *role_ids},
                table_name="",
                region="",
                dao=snapshot,  # type: ignore[arg-type]
            )
            if not policies.strip():
                raise PolicyUnavailableError("no policies loaded from validated snapshot")
        except PolicyUnavailableError:
            return Decision(
                SERVICE_UNAVAILABLE,
                False,
                global_roles,
                resource_roles,
                candidate_count=reviewed.candidate_count,
                base_reads=reviewed.base_reads,
                skipped_deleted=reviewed.skipped_deleted,
            )

        try:
            result = evaluate(
                policies=policies,
                user_id=identity.user_id,
                action=action,
                resource_type=resource_type,
                resource_id=domain,
                global_roles=global_roles,
                resource_roles=resource_roles,
                resource_attrs={"namespace": domain},
                context=context,
            )
        except Exception:
            return Decision(
                SERVICE_UNAVAILABLE,
                False,
                global_roles,
                resource_roles,
                candidate_count=reviewed.candidate_count,
                base_reads=reviewed.base_reads,
                skipped_deleted=reviewed.skipped_deleted,
            )

        allowed = bool(result.allowed)
        code = ALLOWED if allowed else DENIED
        probe_calls = 0
        if allowed and probe is not None:
            probe(domain)
            probe_calls = 1
        return Decision(
            code,
            allowed,
            global_roles,
            resource_roles,
            candidate_count=reviewed.candidate_count,
            base_reads=reviewed.base_reads,
            skipped_deleted=reviewed.skipped_deleted,
            probe_calls=probe_calls,
        )

    def _evaluate(
        self,
        identity: Any,
        *,
        action: str,
        resource_type: str,
        resource_id: str,
        global_roles: list[str],
        resource_roles: list[dict[str, str]],
        resource_attrs: dict[str, str],
        reviewed: ReviewedGrants,
        required_role_ids: set[str],
    ) -> Decision:
        """Evaluate Cedar over the validated snapshot with no early deny."""
        counters = {
            "candidate_count": reviewed.candidate_count,
            "base_reads": reviewed.base_reads,
            "skipped_deleted": reviewed.skipped_deleted,
        }
        try:
            snapshot = build_snapshot(required_role_ids, self._policy_dao)
            policies = load_policies_for_roles(
                role_ids={DEFAULT_ROLE, *required_role_ids},
                table_name="",
                region="",
                dao=snapshot,  # type: ignore[arg-type]
            )
            if not policies.strip():
                raise PolicyUnavailableError("no policies loaded from validated snapshot")
        except PolicyUnavailableError:
            return Decision(SERVICE_UNAVAILABLE, False, global_roles, resource_roles, **counters)

        try:
            result = evaluate(
                policies=policies,
                user_id=identity.user_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                global_roles=global_roles,
                resource_roles=resource_roles,
                resource_attrs=resource_attrs,
            )
        except Exception:
            return Decision(SERVICE_UNAVAILABLE, False, global_roles, resource_roles, **counters)

        allowed = bool(result.allowed)
        return Decision(
            ALLOWED if allowed else DENIED,
            allowed,
            global_roles,
            resource_roles,
            **counters,
        )


def _project_roles(items: list[dict[str, Any]], domain: str) -> tuple[list[str], list[dict[str, str]]]:
    """Project platform roles and target-domain roles, deduplicated.

    Only ``GLOBAL`` and records whose ``resourceId`` equals the target domain
    are projected. Other-domain roles are excluded from Cedar input, logs and
    responses.
    """
    global_roles: list[str] = []
    resource_roles: list[dict[str, str]] = []
    seen_global: set[str] = set()
    seen_resource: set[tuple[str, str]] = set()
    for item in items:
        role = str(item.get("role", ""))
        resource_id = str(item.get("resourceId", ""))
        if not role:
            continue
        if resource_id == "GLOBAL":
            if role not in seen_global:
                seen_global.add(role)
                global_roles.append(role)
        elif resource_id == domain:
            pair = (role, resource_id)
            if pair not in seen_resource:
                seen_resource.add(pair)
                resource_roles.append({"role": role, "resourceUID": resource_id})
    return global_roles, resource_roles


def _project_global_roles(items: list[dict[str, Any]]) -> list[str]:
    """Project only the platform (GLOBAL) roles of a reviewed grant set, deduplicated."""
    roles: list[str] = []
    seen: set[str] = set()
    for item in items:
        if str(item.get("resourceId", "")) != "GLOBAL":
            continue
        role = str(item.get("role", ""))
        if role and role not in seen:
            seen.add(role)
            roles.append(role)
    return roles


def _project_domain_roles(items: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """Group domain-scoped roles by their namespace UUID, deduplicated, order-stable."""
    grouped: dict[str, list[dict[str, str]]] = {}
    seen: set[tuple[str, str]] = set()
    for item in items:
        resource_id = str(item.get("resourceId", ""))
        role = str(item.get("role", ""))
        if not role or resource_id == "GLOBAL":
            continue
        pair = (role, resource_id)
        if pair in seen:
            continue
        seen.add(pair)
        grouped.setdefault(resource_id, []).append({"role": role, "resourceUID": resource_id})
    return grouped
