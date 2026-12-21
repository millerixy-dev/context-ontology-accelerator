# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Background-task subject references and the write-boundary re-check.

A background task never stores a JWT, a signed URL or ontology content. At
acceptance time it captures a *protected subject reference*: the issuer,
subject, trusted principal id and email anchor, the client, the original
token's domain restrictions, a validity cap and the target of the write.

Before any write boundary — task execution, final registration, release
registration, activation switch — the reference is re-checked against the
current world: the binding, the account, the domain state and a fresh Cedar
decision. Identity change, expiry or dependency failure stops the task; the
error carries the stage so callers can distinguish an HTTP-grade refusal (401
expired, 403 rebound/revoked/restricted/denied, 503 dependency) from an
already-accepted task's failure reason. An expired task is never retried: the
user signs in again and starts a new operation. The service operator's
identity never substitutes for the user's.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .domain_state import NamespaceMissing, NamespaceState, NamespaceStateError


class TaskSubjectError(Exception):
    """A task's subject reference failed its write-boundary re-check.

    ``status`` is the HTTP-grade mapping (401/403/404/503) and ``reason`` the
    stable audit reason; an already-accepted task surfaces the same pair as
    its failure reason instead of an HTTP response.
    """

    def __init__(self, status: int, reason: str, message: str) -> None:
        """Bind the HTTP-grade status, the stable audit reason and the message."""
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class TaskSubjectRef:
    """The protected subject reference a background task persists."""

    issuer: str
    subject: str
    principal_id: str
    email: str
    client_id: str
    domain_restrictions: tuple[str, ...] | None
    expires_at: int
    namespace_uuid: str
    action: str
    resource_type: str = "Ontology"

    def to_persisted(self) -> dict[str, Any]:
        """The sanitized record for the task row — no token, key or content."""
        return {
            "taskIssuer": self.issuer,
            "taskSubject": self.subject,
            "taskPrincipalId": self.principal_id,
            "taskEmail": self.email,
            "taskClientId": self.client_id,
            "taskDomainRestrictions": (None if self.domain_restrictions is None else list(self.domain_restrictions)),
            "taskExpiresAt": self.expires_at,
            "taskNamespaceUuid": self.namespace_uuid,
            "taskAction": self.action,
            "taskResourceType": self.resource_type,
        }

    def audit_fields(self) -> dict[str, str]:
        """Sanitized audit attributes: identifiers and stage, never secrets."""
        return {
            "task_subject_ref": self.subject,
            "task_principal": self.principal_id,
            "task_namespace": self.namespace_uuid,
            "task_action": self.action,
        }

    @classmethod
    def from_persisted(cls, item: Mapping[str, Any]) -> TaskSubjectRef:
        """Parse a persisted reference; a damaged record refuses loudly."""
        try:
            restrictions_raw = item["taskDomainRestrictions"]
            restrictions = None if restrictions_raw is None else tuple(restrictions_raw)
            return cls(
                issuer=item["taskIssuer"],
                subject=item["taskSubject"],
                principal_id=item["taskPrincipalId"],
                email=item["taskEmail"],
                client_id=item["taskClientId"],
                domain_restrictions=restrictions,
                expires_at=item["taskExpiresAt"],
                namespace_uuid=item["taskNamespaceUuid"],
                action=item["taskAction"],
                resource_type=item["taskResourceType"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise TaskSubjectError(
                503,
                "task-subject-damaged",
                "The task's subject reference is unreadable; the task cannot continue.",
            ) from exc


def capture_task_subject(
    *,
    verified: Any,
    principal: Any,
    namespace_uuid: str,
    action: str,
    resource_type: str = "Ontology",
) -> TaskSubjectRef:
    """Snapshot the protected reference at acceptance time.

    ``verified`` is the validated access token (issuer/subject/client/expiry/
    domain restrictions); ``principal`` is the trusted request identity. Only
    the fields below survive — the token itself is dropped here.
    """
    return TaskSubjectRef(
        issuer=verified.issuer,
        subject=verified.subject,
        principal_id=principal.user_id,
        email=principal.email,
        client_id=verified.client_id,
        domain_restrictions=None if verified.namespaces is None else tuple(verified.namespaces),
        expires_at=verified.expires_at,
        namespace_uuid=namespace_uuid,
        action=action,
        resource_type=resource_type,
    )


@dataclass(frozen=True)
class RecheckOutcome:
    """One passed write-boundary re-check."""

    state: NamespaceState
    principal: Any  # the freshly loaded PrincipalIdentity used for Cedar
    decision: Any


def groups_for_user(config: Any, user_id: str) -> tuple[str, ...]:
    """The enabled trusted groups whose members include this user, order-stable."""
    return tuple(name for name, group in config.groups.items() if group.enabled and user_id in group.members)


def recheck_task_subject(
    ref: TaskSubjectRef,
    *,
    now: int,
    resolve_binding: Callable[..., str | None],
    load_principal: Callable[[str], Any],
    load_groups: Callable[[str], tuple[str, ...]],
    read_namespace_state: Callable[[str], NamespaceState],
    authorize: Callable[..., Any],
) -> RecheckOutcome:
    """Re-check a task's subject reference at a write boundary.

    ``resolve_binding`` is the strongly consistent binding lookup
    (:meth:`BindingStore.resolve`), ``load_principal`` reads the trusted
    account, ``read_namespace_state`` is the 2.4 strong METADATA read and
    ``authorize`` is the authorization service's ``require_on_resource``.
    Every refusal raises :class:`TaskSubjectError` with its stage; nothing
    falls through on a guess.
    """
    # 1. Validity cap: an expired acceptance never continues.
    if now >= ref.expires_at:
        raise TaskSubjectError(
            401,
            "task-subject-expired",
            "The task's acceptance window has expired; sign in again and start a new operation.",
        )
    # 2. Binding re-read: unbound or rebound identities stop.
    try:
        current = resolve_binding(issuer=ref.issuer, subject=ref.subject)
    except Exception as exc:
        raise TaskSubjectError(
            503,
            "binding-unavailable",
            "The identity binding is not readable right now.",
        ) from exc
    if current is None or current != ref.principal_id:
        raise TaskSubjectError(
            403,
            "identity-rebound",
            "The identity binding changed after the task was accepted.",
        )
    # 3. Account re-read: removed or disabled accounts stop; an email change
    #    breaks the identity anchor.
    record = load_principal(ref.principal_id)
    if record is None:
        raise TaskSubjectError(
            403,
            "identity-rebound",
            "The task's account is no longer trusted.",
        )
    if not record.enabled:
        raise TaskSubjectError(
            403,
            "identity-disabled",
            "The task's account is disabled.",
        )
    if (record.email or "") != (ref.email or ""):
        raise TaskSubjectError(
            403,
            "identity-rebound",
            "The account's email changed after the task was accepted.",
        )
    # 4. The original token's domain restrictions still bind the target.
    if ref.domain_restrictions is not None and ref.namespace_uuid not in ref.domain_restrictions:
        raise TaskSubjectError(
            403,
            "domain-restricted",
            "The task's target namespace is outside the accepted token's restrictions.",
        )
    # 5. Domain state re-read: placeholders and teardowns carry no content.
    try:
        state = read_namespace_state(ref.namespace_uuid)
    except NamespaceMissing as exc:
        raise TaskSubjectError(
            404,
            "namespace-not-found",
            "The task's target namespace no longer serves content.",
        ) from exc
    except NamespaceStateError:
        raise TaskSubjectError(
            503,
            "service-unavailable",
            "The namespace state is not readable right now.",
        ) from None
    # 6. Fresh Cedar decision with the re-read identity and trusted status.
    from coa_mcp.local_auth.identity import PrincipalIdentity
    from coa_mcp.local_auth.service import DENIED, SERVICE_UNAVAILABLE

    identity = PrincipalIdentity(
        user_id=record.user_id,
        email=record.email,
        groups=load_groups(record.user_id),
        enabled=record.enabled,
    )
    decision = authorize(
        identity,
        ref.action,
        ref.namespace_uuid,
        resource_type=ref.resource_type,
        context=state.context,
    )
    if decision.code == SERVICE_UNAVAILABLE:
        raise TaskSubjectError(
            503,
            "service-unavailable",
            "The authorization backend is not readable right now.",
        )
    if not decision.allowed or decision.code == DENIED:
        raise TaskSubjectError(
            403,
            "cedar-denied",
            "The task's write is no longer authorized.",
        )
    return RecheckOutcome(state=state, principal=identity, decision=decision)
