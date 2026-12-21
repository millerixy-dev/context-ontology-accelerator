# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The two Namespace management operation processors.

``create_namespace`` follows one fixed fail-closed order: request validation
(unknown fields, generated model, language), the platform ``manageNamespace``
decision with token-restriction pre-rejection, then the provisioning engine's
replay/reservation/registration/activation state machine. ``get_namespace``
validates the UUID, narrows by token restriction before any authorization
read, decides per target with ``viewNamespace`` and only then reads the
ACTIVE metadata — a reserved placeholder is a 404, never a leak. Owner
identity is resolved from the trusted configuration to exactly one enabled,
email-verified principal; the grant carries that stable principal ID, so a
later email change cannot move the authorization.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coa_common.constants import validate_namespace_id
from coa_common.idempotency import REPLAY_HEADER
from coa_common.language_tags import (
    DEFAULT_LANGUAGE,
    LanguageTagError,
    canonicalize_language_tag,
    effective_namespace_language,
)
from coa_control_plane.namespace.validation_errors import format_validation_error
from coa_control_plane_server.models.create_namespace_request_content import CreateNamespaceRequestContent
from coa_control_plane_server.models.namespace_detail import NamespaceDetail
from coa_control_plane_server.models.namespace_status import NamespaceStatus
from coa_mcp.local_auth.service import DENIED, SERVICE_UNAVAILABLE
from pydantic import ValidationError

from .handlers import OperationError, OperationResult, _jsonable
from .management import ManagementServices
from .provisioning import (
    METADATA_SK,
    REPLAY_WINDOW_SECONDS,
    STATUS_ACTIVE,
    CreateIntent,
    ProvisioningError,
    ReplayAvailable,
    activation_transaction,
    classify_activation_failure,
    read_intent,
    read_template_snapshot,
    register_domain_key,
    reserve,
)

CREATE_BODY_FIELDS = ("name", "displayName", "description", "owner", "language", "clientToken")
# Pydantic reports python field names; the response points at the wire alias.
_FIELD_ALIASES = {
    "name": "name",
    "display_name": "displayName",
    "description": "description",
    "owner": "owner",
    "language": "language",
    "client_token": "clientToken",
}

# The injected resolution interface for owner candidates. The production
# source loads (and therefore validates) the trusted configuration; tests may
# substitute a source that still loads a real config but exercises the
# zero/multi-candidate branches without weakening the production validation.
CandidateSource = Callable[[Path | None, str], list[Any]]


def _default_candidates(config_path: Path | None, email: str) -> list[Any]:
    """Load the trusted config and return the enabled verified email matches.

    ``load_config`` raises ``IdentityUnavailableError`` for an unreadable or
    invalid configuration — an upstream identity failure stays a 503 and never
    masquerades as an email-validation error.
    """
    from coa_mcp.local_auth.identity import IdentityUnavailableError, load_config, normalize_email

    try:
        config = load_config(config_path)
    except IdentityUnavailableError:
        raise
    normalized = normalize_email(email)
    return [
        record
        for record in config.principals.values()
        if record.enabled and record.email_verified and normalize_email(record.email) == normalized
    ]


def _resolve_owner(deps: ManagementServices, email: str, *, source: CandidateSource = _default_candidates) -> Any:
    """Resolve the owner email to exactly one enabled, verified principal.

    Zero or multiple candidates are a field 400 on ``/owner`` that names no
    candidate; an identity-store failure is a 503.
    """
    from coa_mcp.local_auth.identity import IdentityUnavailableError

    try:
        candidates = source(deps.trust_config_path, email)
    except IdentityUnavailableError:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The identity backend is not readable right now.",
            stage="identity",
        ) from None
    if len(candidates) == 1:
        return candidates[0]
    raise OperationError(
        status=400,
        reason="invalid-request",
        message="owner must match exactly one enabled principal with a verified email",
        stage="validation",
        extra_body={"path": "/owner"},
    )


def _validate_request(body: Any) -> CreateNamespaceRequestContent:
    """Validate the create body exactly like the native handler, plus unknown fields.

    The generated model silently ignores unknown members by default, so the
    adapter rejects them first — a request must never smuggle principal, role
    or status fields past the contract. Field errors carry the RFC 6901 JSON
    pointer of the wire alias.
    """
    if not isinstance(body, dict):
        raise OperationError(
            status=400, reason="invalid-request", message="Request body is required", stage="validation"
        )
    unknown = sorted(set(body) - set(CREATE_BODY_FIELDS))
    if unknown:
        raise OperationError(
            status=400,
            reason="invalid-request",
            message=f"Unknown request field: {unknown[0]}",
            stage="validation",
            extra_body={"path": "/" + str(unknown[0]).lstrip("/")},
        )
    try:
        model = CreateNamespaceRequestContent.model_validate(body)
    except ValidationError as exc:
        errors = exc.errors()
        field = str(errors[0]["loc"][0]) if errors and errors[0].get("loc") else ""
        pointer = "/" + _FIELD_ALIASES.get(field, field)
        raise OperationError(
            status=400,
            reason="invalid-request",
            message=format_validation_error(exc),
            stage="validation",
            extra_body={"path": pointer},
        ) from exc
    try:
        if model.language is not None:
            canonicalize_language_tag(model.language)
    except LanguageTagError as exc:
        raise OperationError(
            status=400,
            reason="invalid-request",
            message=f"Invalid language: {exc}",
            stage="validation",
            extra_body={"path": "/language"},
        ) from exc
    return model


def _canonical_language(model: CreateNamespaceRequestContent) -> str:
    """The immutable canonical language: the contract default when omitted."""
    return DEFAULT_LANGUAGE if model.language is None else canonicalize_language_tag(model.language)


def _raw_content(model: CreateNamespaceRequestContent) -> dict[str, Any]:
    """The de-tokenized wire content the request fingerprint hashes.

    The model is the validation authority; the fingerprint binds the exact
    accepted content (aliases, omitted optional members included) so a retry
    with different bytes cannot inherit the original result.
    """
    content: dict[str, Any] = {"name": model.name, "owner": model.owner}
    if model.display_name is not None:
        content["displayName"] = model.display_name
    if model.description is not None:
        content["description"] = model.description
    if model.language is not None:
        content["language"] = model.language
    return content


def _platform_decision(deps: ManagementServices, identity: Any, restrictions: tuple[str, ...] | None) -> dict[str, int]:
    """Authorize platform-wide creation before any owner query or store read.

    A token restricted to explicit namespaces can never name a domain that
    does not exist yet, so it is rejected before Cedar — the restriction never
    widens. Otherwise only an unrestricted platform administrator passes
    ``manageNamespace``; a listing allow is not a creation allow.
    """
    if restrictions is not None:
        raise OperationError(
            status=403,
            reason="namespace-restricted",
            message="Access denied for this namespace.",
        )
    decision = deps.authz.authorize_listing(identity, action="manageNamespace")
    counters = {
        "candidate_reads": decision.candidate_count,
        "base_reads": decision.base_reads,
        "review_skipped": decision.skipped_deleted,
    }
    if decision.code == SERVICE_UNAVAILABLE:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The authorization backend is not readable right now.",
            stage="authorization",
            counters=counters,
        )
    if not decision.allowed or decision.code == DENIED:
        raise OperationError(
            status=403,
            reason="cedar-denied",
            message="Access denied for this namespace.",
            counters=counters,
        )
    return counters


def _detail_from_record(record: dict[str, Any]) -> dict[str, Any]:
    """Assemble the native namespace detail from fields with a real local source.

    Cloud-derived members (DataZone project, Athena workgroup, datasource
    external id, VKG health) stay absent — the local entry never invents them.
    """
    detail = NamespaceDetail.model_construct(
        namespace_id=str(record.get("namespaceId", "")),
        name=str(record.get("name", "")),
        display_name=record.get("displayName"),
        description=record.get("description"),
        owner=str(record.get("owner", "")),
        status=NamespaceStatus(str(record.get("status", STATUS_ACTIVE))),
        language=effective_namespace_language(record),
        source_count=record.get("sourceCount", 0),
        created_at=str(record.get("createdAt", "")),
        updated_at=record.get("updatedAt"),
    )
    # ExtendDB returns numbers as Decimal; the JSON response layer cannot
    # serialize them, so the same normalization the listing applies runs here.
    return _jsonable(detail.model_dump(by_alias=True, exclude_none=True))


def _replay_result(saved_response: dict[str, Any], counters: dict[str, int]) -> OperationResult:
    """The saved 201 with the idempotent replay marker.

    The saved response is normalized once more on the way out: the intent was
    written JSON-clean, but ExtendDB hands every stored number back as a
    ``Decimal`` and the JSON response layer must never see one.
    """
    return OperationResult(
        status=201,
        body=_jsonable(saved_response),
        reason="idempotent-replay",
        counters=counters,
        headers={REPLAY_HEADER: "true"},
    )


def _as_operation_error(error: ProvisioningError) -> OperationError:
    """Map a typed engine failure onto the gate's modeled error."""
    return OperationError(status=error.status, reason=error.reason, message=error.message, stage=error.stage)


def create_namespace(
    *,
    deps: ManagementServices,
    identity: Any,
    restrictions: tuple[str, ...] | None,
    body: dict[str, Any] | None,
) -> OperationResult:
    """Serve ``POST /namespaces``: validate, judge, replay or provision.

    The platform decision precedes the owner query, the intent read and every
    write — even a replayed result re-judges the caller first. A pending twin
    with the same fingerprint recovers along its original registration; an
    expired completed record re-enters as a new application whose key is
    conditionally re-used while the old name stays protected.
    """
    model = _validate_request(body)
    counters = _platform_decision(deps, identity, restrictions)
    try:
        return _provision(deps, identity, model, counters)
    except ReplayAvailable as replay:
        return _replay_result(replay.saved_response, counters)
    except ProvisioningError as error:
        raise _as_operation_error(error) from error


def _provision(deps: ManagementServices, identity: Any, model: Any, counters: dict[str, int]) -> OperationResult:
    """Run the provisioning state machine for one validated application."""
    language = _canonical_language(model)
    owner_email = model.owner.strip().lower()
    owner = _resolve_owner(deps, model.owner)
    content = _raw_content(model)
    intent = CreateIntent.build(
        operator_id=identity.user_id,
        client_token=model.client_token,
        name=model.name,
        owner_id=owner.user_id,
        language=language,
        display_name=model.display_name,
        description=model.description,
        content=content,
    )

    existing = read_intent(deps.namespaces_dao, intent.request_key)
    now = datetime.now(UTC).isoformat()
    deadline = int(time.time()) + REPLAY_WINDOW_SECONDS
    snapshot = None

    if existing is not None and existing.status == "COMPLETED":
        if existing.tokenless:
            # A tokenless intent is only a recovery handle: once completed, the
            # name is taken and a retry is a plain name conflict.
            raise ProvisioningError(
                status=409, reason="name-conflict", message=f"Namespace '{intent.name}' already exists"
            )
        within_window = existing.replay_deadline is not None and time.time() <= existing.replay_deadline
        if within_window and existing.fingerprint != intent.fingerprint:
            raise ProvisioningError(
                status=409,
                reason="token-content-conflict",
                message="clientToken was already used with different request parameters",
            )
        if within_window and existing.saved_response is not None:
            raise ReplayAvailable(existing.saved_response)
        # Expired (or response-less) completed record: a new application that
        # conditionally re-uses the key; the old name stays protected.
        namespace_uuid = str(uuid.uuid4())
        created_at = now
        reserve(deps, intent, namespace_uuid, now, take_over=existing)
    elif existing is not None and existing.status == "PENDING":
        if existing.fingerprint != intent.fingerprint:
            raise ProvisioningError(
                status=409,
                reason="token-content-conflict",
                message="clientToken was already used with different request parameters",
            )
        if existing.owner_id != intent.owner_id and existing.owner_id:
            raise ProvisioningError(
                status=409,
                reason="owner-reassigned",
                message="The owner for this pending request no longer resolves to the same principal.",
            )
        if not existing.uuid:
            raise ProvisioningError(
                status=503,
                reason="service-unavailable",
                message="The pending request lost its reservation; a trusted operator must inspect it.",
                stage="recovery",
            )
        namespace_uuid = existing.uuid
        created_at = existing.created_at
        # Re-entry is idempotent; the templates re-validate before activation.
        register_domain_key(deps, namespace_uuid, intent.name)
        snapshot = read_template_snapshot(deps)
    else:
        namespace_uuid = str(uuid.uuid4())
        created_at = now
        reserve(deps, intent, namespace_uuid, now)
        register_domain_key(deps, namespace_uuid, intent.name)
        snapshot = read_template_snapshot(deps)

    assert snapshot is not None  # every branch above either set it or raised
    metadata_item = {
        "PK": f"NS#{namespace_uuid}",
        "SK": METADATA_SK,
        "namespaceId": namespace_uuid,
        "name": intent.name,
        "displayName": intent.display_name,
        "description": intent.description,
        "owner": owner_email,
        "status": STATUS_ACTIVE,
        "language": intent.language,
        "sourceCount": 0,
        "createdAt": created_at,
        "updatedAt": now,
    }
    response_body = {"namespace": _detail_from_record(metadata_item)}
    try:
        deps.namespaces_dao.transact_write(
            activation_transaction(
                deps,
                intent,
                namespace_uuid,
                snapshot,
                metadata_item,
                response_body,
                created_at=created_at,
                now=now,
                deadline=deadline,
            )
        )
    except Exception as exc:
        mapped = classify_activation_failure(deps, intent, exc)
        raise mapped from exc
    return OperationResult(status=201, body=response_body, reason="created", counters=counters)


def get_namespace(
    *,
    deps: ManagementServices,
    identity: Any,
    restrictions: tuple[str, ...] | None,
    path_params: dict[str, str],
) -> OperationResult:
    """Serve ``GET /namespaces/{namespaceId}`` for a permitted caller.

    Order is fixed: validate the UUID, narrow by the token restriction before
    any authorization read, decide ``viewNamespace`` on the public UUID, then
    read the metadata once. A missing or still-reserved space is a 404 — a
    placeholder never leaks its name, owner or domain key.
    """
    namespace_id = path_params.get("namespaceId", "")
    try:
        validate_namespace_id(namespace_id)
    except ValueError as exc:
        raise OperationError(status=400, reason="invalid-request", message=str(exc)) from exc
    if restrictions is not None and namespace_id not in restrictions:
        raise OperationError(status=403, reason="namespace-restricted", message="Access denied for this namespace.")

    decision = deps.authz.require(identity, "viewNamespace", namespace_id)
    counters = {
        "candidate_reads": decision.candidate_count,
        "base_reads": decision.base_reads,
        "review_skipped": decision.skipped_deleted,
    }
    if decision.code == SERVICE_UNAVAILABLE:
        raise OperationError(
            status=503,
            reason="service-unavailable",
            message="The authorization backend is not readable right now.",
            stage="authorization",
            counters=counters,
        )
    if not decision.allowed or decision.code == DENIED:
        raise OperationError(
            status=403,
            reason="cedar-denied",
            message="Access denied for this namespace.",
            counters=counters,
        )
    record = deps.namespaces_dao.get({"PK": f"NS#{namespace_id}", "SK": METADATA_SK}, consistent_read=True)
    if record is None or str(record.get("status", "")) != STATUS_ACTIVE:
        raise OperationError(status=404, reason="namespace-not-found", message="Namespace not found", counters=counters)
    return OperationResult(status=200, body={"namespace": _detail_from_record(record)}, counters=counters)
