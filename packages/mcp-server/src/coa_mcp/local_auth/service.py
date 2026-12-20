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

from .fixtures import DEFAULT_ROLE
from .policy import PolicyUnavailableError, build_snapshot
from .review import BaseDAO, GrantDAO, GrantReadError, review_grants

VIEW_ONTOLOGY = "viewOntology"
RESOURCE_TYPE = "Namespace"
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
                resource_type=RESOURCE_TYPE,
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
