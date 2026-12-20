# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Namespace provisioning engine: reservation, replay, registration, activation.

The engine owns the ExtendDB state machine that makes local namespace creation
recoverable. One request maps to at most one intent; a fresh application
atomically reserves the intent, the global name and the UUID placeholder in a
single ``TransactWriteItems`` call; the SQLite registration runs after the
reservation and before an activation that commits the ACTIVE metadata, the
confirmed name, the four domain role copies, the owner grant and the saved
201 response in one cross-table transaction. Every recovery path re-reads the
same records strongly and re-checks the caller and owner before it may
activate. No write path ever deletes a reservation, releases a name or
switches backends; conflicts stop creation and keep the original records.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import structlog
from coa_common import sanitize_principal_key
from coa_common.authnz_types import PrincipalType, ResourceType
from coa_common.dao import DynamoDBDAO
from coa_common.idempotency import record_key, request_fingerprint

from .management import MANAGEMENT_OPERATOR, ManagementServices

REPLAY_WINDOW_SECONDS = 24 * 60 * 60
INTENT_SK = "INTENT"
RESERVATION_SK = "RESERVATION"
METADATA_SK = "METADATA"
STATUS_PENDING = "PENDING"
STATUS_COMPLETED = "COMPLETED"
STATUS_RESERVED = "RESERVED"
STATUS_CONFIRMED = "CONFIRMED"
STATUS_ACTIVE = "ACTIVE"

DOMAIN_ROLE_IDS = ("namespace-owner", "namespace-maintainer", "data-steward", "data-analyst")

# Operational diagnostics for storage faults: the exception TYPE and message
# never reach the caller, but operators need them to classify an incident.
logger = structlog.get_logger(__name__)


class ProvisioningError(Exception):
    """A caller-safe provisioning failure the ops layer maps to a modeled response."""

    def __init__(self, *, status: int, reason: str, message: str, stage: str = "") -> None:
        """Bind the HTTP status, stable reason, caller-safe message and audit phase."""
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message
        self.stage = stage


class ReplayAvailable(Exception):
    """The request already completed inside its replay window; carry the saved 201."""

    def __init__(self, saved_response: dict[str, Any]) -> None:
        """Carry the stored 201 response for the replayed result."""
        super().__init__("the request already completed; the saved response is replayed")
        self.saved_response = saved_response


@dataclass(frozen=True)
class CreateIntent:
    """One validated create application: identity, de-tokenized content, key."""

    operator_id: str
    client_token: str | None
    name: str
    owner_id: str
    language: str
    display_name: str | None
    description: str | None
    fingerprint: str
    request_key: str

    @classmethod
    def build(
        cls,
        *,
        operator_id: str,
        client_token: str | None,
        name: str,
        owner_id: str,
        language: str,
        display_name: str | None,
        description: str | None,
        content: dict[str, Any],
    ) -> CreateIntent:
        """Derive the request key and de-tokenized fingerprint for one application.

        Token requests key on (operation, operator, PLATFORM, token); tokenless
        applications key on (operator, name, fingerprint) so an interrupted
        tokenless create stays recoverable without colliding with token keys.
        The fingerprint hashes the canonical token-free body, immune to JSON
        key order.
        """
        fingerprint = request_fingerprint(content, {})
        # The NUL prefix can never collide with a legal clientToken
        # (printable ASCII only), keeping the two key spaces disjoint.
        token_field = client_token if client_token else f"\x00tokenless#{name}#{fingerprint}"
        request_key = record_key(
            operation="CreateNamespace", principal=operator_id, scope="PLATFORM", token=token_field
        )
        return cls(
            operator_id=operator_id,
            client_token=client_token,
            name=name,
            owner_id=owner_id,
            language=language,
            display_name=display_name,
            description=description,
            fingerprint=fingerprint,
            request_key=request_key,
        )


@dataclass(frozen=True)
class IntentRecord:
    """The strongly-read INTENT item fields the engine decisions rely on."""

    status: str
    fingerprint: str
    name: str
    uuid: str
    owner_id: str
    created_at: str
    tokenless: bool
    replay_deadline: int | None
    saved_response: dict[str, Any] | None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> IntentRecord:
        """Project the stored intent onto the decision fields."""
        response = item.get("response")
        deadline = item.get("replayDeadline")
        return cls(
            status=str(item.get("status", "")),
            fingerprint=str(item.get("fingerprint", "")),
            name=str(item.get("name", "")),
            uuid=str(item.get("uuid", "")),
            owner_id=str(item.get("ownerId", "")),
            created_at=str(item.get("createdAt", "")),
            tokenless=bool(item.get("tokenless", False)),
            replay_deadline=int(deadline) if deadline is not None else None,
            saved_response=response if isinstance(response, dict) else None,
        )


def read_intent(namespaces_dao: DynamoDBDAO, request_key: str) -> IntentRecord | None:
    """Strongly consistent read of the intent for this request key."""
    item = namespaces_dao.get({"PK": f"CREATE#{request_key}", "SK": INTENT_SK}, consistent_read=True)
    return IntentRecord.from_item(item) if item else None


def _intent_item(intent: CreateIntent, namespace_uuid: str, now: str) -> dict[str, Any]:
    """The PENDING intent item for this application."""
    return {
        "PK": f"CREATE#{intent.request_key}",
        "SK": INTENT_SK,
        "operation": "CreateNamespace",
        "operator": intent.operator_id,
        "tokenless": intent.client_token is None,
        "fingerprint": intent.fingerprint,
        "name": intent.name,
        "uuid": namespace_uuid,
        "domainKey": intent.name,
        "ownerId": intent.owner_id,
        "status": STATUS_PENDING,
        "createdAt": now,
    }


# ---------------------------------------------------------------------------
# Reservation


def reserve(
    deps: ManagementServices,
    intent: CreateIntent,
    namespace_uuid: str,
    now: str,
    *,
    take_over: IntentRecord | None = None,
) -> None:
    """Atomically reserve the intent, the global name and the UUID placeholder.

    Three conditional puts in one transaction: nothing is visible until all
    three commit, and a lost race (same intent, same name or UUID collision)
    cancels the whole application, leaving no orphan intent behind. With
    ``take_over`` the intent put conditionally replaces an expired COMPLETED
    record (guarded on its old status and replay deadline) instead of
    requiring an absent key; the old name stays protected by its CONFIRMED
    reservation either way, so re-creating the same name still conflicts.
    """
    table = deps.namespaces_table
    if take_over is not None:
        intent_put = {
            "Put": {
                "TableName": table,
                "Item": _intent_item(intent, namespace_uuid, now),
                "ConditionExpression": "#st = :completed AND #dl = :old_deadline",
                "ExpressionAttributeNames": {"#st": "status", "#dl": "replayDeadline"},
                "ExpressionAttributeValues": {
                    ":completed": STATUS_COMPLETED,
                    ":old_deadline": take_over.replay_deadline,
                },
            }
        }
    else:
        intent_put = {
            "Put": {
                "TableName": table,
                "Item": _intent_item(intent, namespace_uuid, now),
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        }
    items = [
        intent_put,
        {
            "Put": {
                "TableName": table,
                "Item": {
                    "PK": f"NS_NAME#{intent.name}",
                    "SK": RESERVATION_SK,
                    "requestKey": f"CREATE#{intent.request_key}",
                    "uuid": namespace_uuid,
                    "status": STATUS_PENDING,
                    "createdAt": now,
                },
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
        {
            "Put": {
                "TableName": table,
                "Item": {
                    "PK": f"NS#{namespace_uuid}",
                    "SK": METADATA_SK,
                    "namespaceId": namespace_uuid,
                    "status": STATUS_RESERVED,
                    "createdAt": now,
                },
                "ConditionExpression": "attribute_not_exists(PK) AND attribute_not_exists(#n)",
                "ExpressionAttributeNames": {"#n": "name"},
            }
        },
    ]
    try:
        deps.namespaces_dao.transact_write(items)
    except Exception as exc:
        raise classify_reservation_failure(deps, intent, exc) from exc


def classify_reservation_failure(deps: ManagementServices, intent: CreateIntent, exc: Exception) -> Exception:
    """Strong-read the intent and name reservation to name the conflict precisely.

    The transaction is atomic, so any conditional failure leaves the previous
    state intact: a completed same-fingerprint intent inside its window
    replays, a pending one is an in-progress conflict, an activated or foreign
    name is a name conflict, and anything else stays a retryable 503. External
    faults never masquerade as name conflicts.
    """
    if not _is_conditional_failure(exc):
        logger.warning(
            "reservation_unexpected_fault",
            fault_type=type(exc).__name__,
            detail=str(exc)[:200],
        )
        return ProvisioningError(
            status=503,
            reason="service-unavailable",
            message="The namespace store is not writable right now.",
            stage="reservation",
        )
    existing = read_intent(deps.namespaces_dao, intent.request_key)
    if existing is not None and existing.fingerprint == intent.fingerprint:
        within_window = existing.replay_deadline is not None and time.time() <= existing.replay_deadline
        # Replay is a clientToken contract semantic; a completed tokenless
        # application answers through its name reservation instead.
        if (
            existing.status == STATUS_COMPLETED
            and within_window
            and not existing.tokenless
            and existing.saved_response is not None
        ):
            return ReplayAvailable(existing.saved_response)
        if existing.status == STATUS_PENDING:
            return ProvisioningError(
                status=409,
                reason="request-in-progress",
                message="A request with this identity is still in progress; retry the same request.",
            )
    reservation = deps.namespaces_dao.get({"PK": f"NS_NAME#{intent.name}", "SK": RESERVATION_SK}, consistent_read=True)
    if reservation is not None:
        confirmed = str(reservation.get("status", "")) == STATUS_CONFIRMED
        foreign = str(reservation.get("requestKey", "")) != f"CREATE#{intent.request_key}"
        if confirmed or foreign:
            return ProvisioningError(
                status=409, reason="name-conflict", message=f"Namespace '{intent.name}' already exists"
            )
    return ProvisioningError(
        status=409,
        reason="request-in-progress",
        message="A request with this identity is still in progress; retry the same request.",
    )


def _is_conditional_failure(exc: BaseException) -> bool:
    """True for a transaction-level or single-item conditional failure.

    ExtendDB (like real DynamoDB) reports a cancelled transaction as
    ``TransactionCanceledException`` with per-item cancellation reasons — a
    failed ``ConditionCheck``/conditional put among them. Single-item
    conditional writes surface as ``ConditionalCheckFailedException``. Both
    mean "the transaction did not apply"; the caller then strong-reads the
    records to name the conflict precisely.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if type(current).__name__ in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
            return True
        for attached in (current.__cause__, current.__context__):
            if attached is not None:
                stack.append(attached)
    return False


# ---------------------------------------------------------------------------
# Registration


def register_domain_key(deps: ManagementServices, namespace_uuid: str, name: str) -> None:
    """Register and read back the UUID ↔ domain-key pair; conflicts stop creation.

    The connection opens per call on the shared state directory and closes in
    ``finally``. The internal operator is the fixed server-side constant, so
    no request data ever reaches the admin set. A same-pair re-entry is
    idempotent; any other direction conflict returns 409 and keeps the
    original mapping and deployment pointer untouched.
    """
    from coa_model_runtime.control import ControlConflictError

    control = deps.control_factory()
    try:
        control.register_namespace(namespace_uuid, name, operator=MANAGEMENT_OPERATOR)
        record = control.resolve_namespace(namespace_uuid)
        if record is None or record.domain_key != name:
            raise ProvisioningError(
                status=503,
                reason="service-unavailable",
                message="The local control store did not confirm the registration.",
                stage="registration",
            )
    except ControlConflictError as exc:
        raise ProvisioningError(status=409, reason="registration-conflict", message=str(exc)) from exc
    finally:
        control.close()


# ---------------------------------------------------------------------------
# Activation


@dataclass(frozen=True)
class TemplateSnapshot:
    """One validated NAMESPACE_TEMPLATE role, frozen for the activation checks."""

    role_id: str
    name: str
    description: str
    scope: str
    cedar_policy: str


def read_template_snapshot(deps: ManagementServices) -> list[TemplateSnapshot]:
    """Strong-read the four required templates from their exact partition.

    A missing, empty or mismatched template is a 503: activation must never
    substitute a platform role, the default policy or a same-named record from
    another partition for a required template.
    """
    snapshot: list[TemplateSnapshot] = []
    for role_id in DOMAIN_ROLE_IDS:
        item = deps.roles_dao.get({"PK": "NAMESPACE_TEMPLATE", "SK": f"ROLE#{role_id}"}, consistent_read=True)
        if item is None:
            raise ProvisioningError(
                status=503,
                reason="service-unavailable",
                message=f"The built-in role template '{role_id}' is missing.",
                stage="template",
            )
        policy = item.get("cedarPolicy")
        if not isinstance(policy, str) or not policy.strip():
            raise ProvisioningError(
                status=503,
                reason="service-unavailable",
                message=f"The built-in role template '{role_id}' has no policy content.",
                stage="template",
            )
        if str(item.get("name", "")) != role_id or str(item.get("scope", "")) != "NAMESPACE":
            raise ProvisioningError(
                status=503,
                reason="service-unavailable",
                message=f"The built-in role template '{role_id}' does not match its role definition.",
                stage="template",
            )
        snapshot.append(
            TemplateSnapshot(
                role_id=role_id,
                name=str(item.get("name", "")),
                description=str(item.get("description", "")),
                scope=str(item.get("scope", "")),
                cedar_policy=policy,
            )
        )
    return snapshot


def activation_transaction(
    deps: ManagementServices,
    intent: CreateIntent,
    namespace_uuid: str,
    snapshot: list[TemplateSnapshot],
    metadata_item: dict[str, Any],
    response_body: dict[str, Any],
    created_at: str,
    now: str,
    deadline: int,
) -> list[dict[str, Any]]:
    """Assemble the cross-table activation transaction (12 items, no key reuse).

    Four template condition checks (content must equal the validated snapshot),
    four conditional role-copy puts, one conditional owner grant put, and the
    three Namespaces writes (ACTIVE metadata, CONFIRMED name, COMPLETED intent
    with the saved 201). Every condition targets the state this request
    validated, so a concurrent template edit, a taken key or a completed twin
    cancels the whole transaction.
    """
    roles_table = deps.roles_table
    mappings_table = deps.mappings_table
    namespaces_table = deps.namespaces_table

    items: list[dict[str, Any]] = []
    for template in snapshot:
        items.append(
            {
                "ConditionCheck": {
                    "TableName": roles_table,
                    "Key": {"PK": "NAMESPACE_TEMPLATE", "SK": f"ROLE#{template.role_id}"},
                    "ConditionExpression": "#cp = :cp AND #n = :n AND #scope = :scope",
                    "ExpressionAttributeNames": {"#cp": "cedarPolicy", "#n": "name", "#scope": "scope"},
                    "ExpressionAttributeValues": {
                        ":cp": template.cedar_policy,
                        ":n": template.name,
                        ":scope": template.scope,
                    },
                }
            }
        )
    for template in snapshot:
        items.append(
            {
                "Put": {
                    "TableName": roles_table,
                    "Item": {
                        "PK": f"NS#{namespace_uuid}",
                        "SK": f"ROLE#{template.role_id}",
                        "name": template.name,
                        "description": template.description,
                        "isBuiltIn": True,
                        "scope": template.scope,
                        "cedarPolicy": template.cedar_policy,
                        "createdAt": now,
                        "updatedAt": now,
                    },
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
        )
    encoded_owner = sanitize_principal_key(intent.owner_id)
    items.append(
        {
            "Put": {
                "TableName": mappings_table,
                "Item": {
                    "PK": f"{ResourceType.NAMESPACE}::{namespace_uuid}#{PrincipalType.USER}::{encoded_owner}",
                    "SK": "ROLE#namespace-owner",
                    "resourceType": ResourceType.NAMESPACE,
                    "resourceId": namespace_uuid,
                    "principalType": PrincipalType.USER,
                    "principalId": intent.owner_id,
                    "role": "namespace-owner",
                    "principalKey": f"{PrincipalType.USER}::{encoded_owner}",
                    "resourceRoleKey": f"{ResourceType.NAMESPACE}::{namespace_uuid}#ROLE#namespace-owner",
                    "namespaceKey": f"NS#{namespace_uuid}",
                    "principalRoleKey": f"{PrincipalType.USER}::{encoded_owner}#ROLE#namespace-owner",
                    "grantedBy": intent.operator_id,
                    "grantedAt": now,
                },
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        }
    )
    items.extend(
        [
            {
                "Put": {
                    "TableName": namespaces_table,
                    "Item": metadata_item,
                    "ConditionExpression": "#st = :reserved AND attribute_not_exists(#n)",
                    "ExpressionAttributeNames": {"#st": "status", "#n": "name"},
                    "ExpressionAttributeValues": {":reserved": STATUS_RESERVED},
                }
            },
            {
                "Put": {
                    "TableName": namespaces_table,
                    "Item": {
                        "PK": f"NS_NAME#{intent.name}",
                        "SK": RESERVATION_SK,
                        "requestKey": f"CREATE#{intent.request_key}",
                        "uuid": namespace_uuid,
                        "status": STATUS_CONFIRMED,
                        "confirmedAt": now,
                    },
                    "ConditionExpression": "#st = :pending AND #rk = :rk",
                    "ExpressionAttributeNames": {"#st": "status", "#rk": "requestKey"},
                    "ExpressionAttributeValues": {
                        ":pending": STATUS_PENDING,
                        ":rk": f"CREATE#{intent.request_key}",
                    },
                }
            },
            {
                "Put": {
                    "TableName": namespaces_table,
                    "Item": {
                        "PK": f"CREATE#{intent.request_key}",
                        "SK": INTENT_SK,
                        "operation": "CreateNamespace",
                        "operator": intent.operator_id,
                        "tokenless": intent.client_token is None,
                        "fingerprint": intent.fingerprint,
                        "name": intent.name,
                        "uuid": namespace_uuid,
                        "domainKey": intent.name,
                        "ownerId": intent.owner_id,
                        "status": STATUS_COMPLETED,
                        "createdAt": created_at,
                        "completedAt": now,
                        "replayDeadline": deadline,
                        "response": response_body,
                    },
                    "ConditionExpression": "#st = :pending AND #fp = :fp",
                    "ExpressionAttributeNames": {"#st": "status", "#fp": "fingerprint"},
                    "ExpressionAttributeValues": {":pending": STATUS_PENDING, ":fp": intent.fingerprint},
                }
            },
        ]
    )
    return items


def classify_activation_failure(deps: ManagementServices, intent: CreateIntent, exc: Exception) -> Exception:
    """Post-failure classification: replay a completed twin, else a safe stop.

    A conditional failure means this activation lost a race; the strong intent
    read decides between replaying the winner's saved 201 and an in-progress
    409. Any other fault is a retryable 503 that keeps the intent recoverable.
    """
    existing = read_intent(deps.namespaces_dao, intent.request_key)
    if (
        existing is not None
        and existing.status == STATUS_COMPLETED
        and existing.fingerprint == intent.fingerprint
        and not existing.tokenless
        and existing.saved_response is not None
    ):
        return ReplayAvailable(existing.saved_response)
    if existing is not None and existing.status == STATUS_PENDING and _is_conditional_failure(exc):
        return ProvisioningError(
            status=409,
            reason="request-in-progress",
            message="A request with this identity is still in progress; retry the same request.",
        )
    logger.warning(
        "activation_unresolved_fault",
        fault_type=type(exc).__name__,
        detail=str(exc)[:200],
    )
    return ProvisioningError(
        status=503,
        reason="service-unavailable",
        message="The namespace activation could not be confirmed.",
        stage="activation",
    )
