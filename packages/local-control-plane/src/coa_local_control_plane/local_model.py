# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local-model contract: eight operations bound only by the local entry.

The native version summary binds one ontology and an integer version; it
cannot name VS01's multi-graph manifest, so these eight routes use their own
operation identities, request shapes and response rules instead of reusing
native version numbers or proposals. They mount under
``/namespaces/{namespaceId}/local-model`` after the same request gate.

Startup refuses to serve them when a normalized route collides with an
already-bound native route, when an operation lacks its authorization mapping,
or when a processor is missing from the handler registry. Unknown paths stay
404 and wrong methods 405 via the shared gate.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contract import ContractError, OperationBinding, normalize_path
from .handlers import OperationError

LOCAL_MODEL_PREFIX = "/namespaces/{namespaceId}/local-model"

# Listing bounds: maxResults is 1-100 with a default of 50 (design decision 2).
MAX_PAGE_RESULTS = 100
DEFAULT_PAGE_RESULTS = 50

# Deployment states; ``completed`` and ``failed`` are terminal.
DEPLOYMENT_STATES = ("pending", "running", "completed", "failed")
DEPLOYMENT_TERMINAL_STATES = frozenset({"completed", "failed"})

# An updateSeq of 0 and a null activeReleaseId mean "no deployment ever
# happened in this domain" (design decision 2: the release list carries the
# active version, so the first page already answers it).
INITIAL_UPDATE_SEQ = 0


@dataclass(frozen=True)
class LocalModelOperation:
    """One explicitly registered local-model route with its authorization mapping."""

    operation_id: str
    method: str
    path: str
    action: str
    resource_type: str


def _op(operation_id: str, method: str, suffix: str, action: str) -> LocalModelOperation:
    return LocalModelOperation(
        operation_id=operation_id,
        method=method,
        path=f"{LOCAL_MODEL_PREFIX}{suffix}",
        action=action,
        resource_type="Ontology",
    )


LOCAL_MODEL_OPERATIONS: tuple[LocalModelOperation, ...] = (
    _op("LocalModelGetClass", "GET", "/registrations/{registrationId}/class", "viewOntology"),
    _op("LocalModelListRevisions", "GET", "/revisions", "viewOntology"),
    _op("LocalModelCreateRevision", "POST", "/revisions", "manageOntology"),
    _op("LocalModelListReleases", "GET", "/releases", "viewOntology"),
    _op("LocalModelCreateRelease", "POST", "/releases", "manageOntology"),
    _op("LocalModelGetRelease", "GET", "/releases/{releaseId}", "viewOntology"),
    _op("LocalModelCreateDeployment", "POST", "/deployments", "manageOntology"),
    _op("LocalModelGetDeployment", "GET", "/deployments/{deploymentId}", "viewOntology"),
)


class LocalModelContractError(ValueError):
    """A local-model request does not match its operation's shape; answered with 400."""


def validate_pagination(query: Mapping[str, str]) -> tuple[int, str | None]:
    """Validate ``maxResults`` (1-100, default 50) and the optional ``nextToken``."""
    max_results = DEFAULT_PAGE_RESULTS
    raw = query.get("maxResults")
    if raw is not None:
        try:
            max_results = int(raw)
        except ValueError as exc:
            raise LocalModelContractError("maxResults must be an integer between 1 and 100.") from exc
        if not 1 <= max_results <= MAX_PAGE_RESULTS:
            raise LocalModelContractError("maxResults must be between 1 and 100.")
    next_token = query.get("nextToken") or None
    return max_results, next_token


def _require_str(body: dict[str, Any], field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise LocalModelContractError(f"Field {field!r} is required and must be a non-empty string.")
    return value


def canonicalize_revision_create(body: Any) -> dict[str, Any]:
    """Canonicalize POST /revisions: "from a registration" or "import a new revision".

    Mode A carries ``registrationId`` plus the required ``clientToken``. Mode B
    (explicit new revision) must provide ``baseRevisionId`` and a one-time
    ``s3Key`` together with mode A's fields; a half pair or an unknown field is
    a 400, never an implicit behavior.
    """
    if not isinstance(body, dict):
        raise LocalModelContractError("Request body must be a JSON object.")
    allowed = {"registrationId", "clientToken", "baseRevisionId", "s3Key"}
    unknown = set(body) - allowed
    if unknown:
        raise LocalModelContractError(f"Unknown field in request body: {sorted(unknown)[0]!r}.")
    result: dict[str, Any] = {
        "registrationId": _require_str(body, "registrationId"),
        "clientToken": _require_str(body, "clientToken"),
    }
    has_base = "baseRevisionId" in body
    has_key = "s3Key" in body
    if has_base != has_key:
        raise LocalModelContractError("baseRevisionId and s3Key must be provided together (explicit new revision).")
    if has_base:
        result["baseRevisionId"] = _require_str(body, "baseRevisionId")
        result["s3Key"] = _require_str(body, "s3Key")
    return result


def canonicalize_release_create(body: Any) -> dict[str, Any]:
    """Canonicalize POST /releases: a non-empty full set of revision IDs."""
    if not isinstance(body, dict):
        raise LocalModelContractError("Request body must be a JSON object.")
    unknown = set(body) - {"revisionIds", "clientToken"}
    if unknown:
        raise LocalModelContractError(f"Unknown field in request body: {sorted(unknown)[0]!r}.")
    revision_ids = body.get("revisionIds")
    if not isinstance(revision_ids, list) or not revision_ids:
        raise LocalModelContractError("revisionIds must be a non-empty list.")
    if any(not isinstance(item, str) or not item for item in revision_ids):
        raise LocalModelContractError("revisionIds must contain non-empty strings.")
    return {"revisionIds": list(revision_ids), "clientToken": _require_str(body, "clientToken")}


def canonicalize_deployment_create(body: Any) -> dict[str, Any]:
    """Canonicalize POST /deployments: a release id and the user-visible expectedSeq."""
    if not isinstance(body, dict):
        raise LocalModelContractError("Request body must be a JSON object.")
    unknown = set(body) - {"releaseId", "expectedSeq", "clientToken"}
    if unknown:
        raise LocalModelContractError(f"Unknown field in request body: {sorted(unknown)[0]!r}.")
    expected_seq = body.get("expectedSeq")
    if isinstance(expected_seq, bool) or not isinstance(expected_seq, int) or expected_seq < 0:
        raise LocalModelContractError("expectedSeq must be a non-negative integer.")
    return {
        "releaseId": _require_str(body, "releaseId"),
        "expectedSeq": expected_seq,
        "clientToken": _require_str(body, "clientToken"),
    }


def releases_page(
    items: list[dict[str, Any]],
    *,
    next_token: str | None = None,
    active_release_id: str | None = None,
    update_seq: int = INITIAL_UPDATE_SEQ,
) -> dict[str, Any]:
    """Build one release-list page; the active version rides on every page."""
    page: dict[str, Any] = {
        "items": items,
        "activeReleaseId": active_release_id,
        "updateSeq": update_seq,
    }
    if next_token:
        page["nextToken"] = next_token
    return page


def is_deployment_terminal(status: str) -> bool:
    """True for ``completed`` and ``failed``; anything else is still in flight."""
    return status in DEPLOYMENT_TERMINAL_STATES


def local_model_bindings() -> tuple[OperationBinding, ...]:
    """Build the eight gate bindings from the local-model operation table."""
    return tuple(
        OperationBinding(
            operation_id=op.operation_id,
            method=op.method,
            raw_path=op.path,
            normalized_path=normalize_path(op.path),
            param_names=tuple(
                segment[1:-1]
                for segment in op.path.strip("/").split("/")
                if segment.startswith("{") and segment.endswith("}")
            ),
            required_params=tuple(
                segment[1:-1]
                for segment in op.path.strip("/").split("/")
                if segment.startswith("{") and segment.endswith("}")
            ),
            action=op.action,
            resource_type=op.resource_type,
        )
        for op in LOCAL_MODEL_OPERATIONS
    )


def ensure_local_model_routes(
    bindings: dict[str, OperationBinding],
    processors: Mapping[str, Callable[..., Any]],
) -> None:
    """Bind the eight local-model routes into the gate table, refusing startup on gaps.

    A missing processor, a missing authorization mapping or a normalized route
    collision with an already-bound native route all raise
    :class:`ContractError` before the server binds a socket (design decision
    2). The checks run atomically: the table is extended only when every route
    passes.
    """
    for op in LOCAL_MODEL_OPERATIONS:
        if op.operation_id not in processors:
            raise ContractError(f"local-model operation {op.operation_id} has no processor registered")
    new_bindings = list(local_model_bindings())
    for binding in new_bindings:
        if not binding.action or not binding.resource_type:
            raise ContractError(f"local-model operation {binding.operation_id} lacks its authorization mapping")
    for binding in new_bindings:
        key = f"{binding.method} {binding.normalized_path}"
        previous = bindings.get(key)
        if previous is not None:
            raise ContractError(f"route conflict on {key}: {previous.operation_id} vs {binding.operation_id}")
    for binding in new_bindings:
        bindings[f"{binding.method} {binding.normalized_path}"] = binding


def build_local_model_processors() -> dict[str, Callable[..., Any]]:
    """The registered processors for the eight local-model operations.

    Every operation validates its full request shape first (registration
    disambiguation, the two revision inputs, pagination bounds, the release
    and deployment bodies); a shape violation is a modeled 400. The
    storage-backed implementations arrive with the persistence integration;
    until then each processor fails closed with 503 instead of half-serving.
    """
    NOT_PROVISIONED = "The local-model operations are not configured on this entry."

    def processor(operation_id: str, validate: Callable[[Mapping[str, str], Any], None]) -> Callable[..., Any]:
        def run(**kwargs: Any) -> Any:
            try:
                validate(kwargs.get("query_params") or {}, kwargs.get("body"))
            except LocalModelContractError as error:
                raise OperationError(status=400, reason="invalid-request", message=str(error)) from error
            raise OperationError(
                status=503,
                reason="not-provisioned",
                message=NOT_PROVISIONED,
            )

        run.__name__ = f"local_model_{operation_id}"
        return run

    def _require_class_uri(query: Mapping[str, str], _body: Any) -> None:
        # Same-domain same-IRI ambiguity is resolved by naming the
        # registration explicitly; without a uri there is nothing to look up.
        if not (query.get("uri") or "").strip():
            raise LocalModelContractError("The uri query parameter is required for a class lookup.")
        validate_pagination(query)

    def _validate_list(query: Mapping[str, str], _body: Any) -> None:
        validate_pagination(query)

    def _validate_revision(_query: Mapping[str, str], body: Any) -> None:
        canonicalize_revision_create(body)

    def _validate_release_create(_query: Mapping[str, str], body: Any) -> None:
        canonicalize_release_create(body)

    def _validate_deployment_create(_query: Mapping[str, str], body: Any) -> None:
        canonicalize_deployment_create(body)

    def _validate_get(_query: Mapping[str, str], _body: Any) -> None:
        return None

    return {
        "LocalModelGetClass": processor("LocalModelGetClass", _require_class_uri),
        "LocalModelListRevisions": processor("LocalModelListRevisions", _validate_list),
        "LocalModelCreateRevision": processor("LocalModelCreateRevision", _validate_revision),
        "LocalModelListReleases": processor("LocalModelListReleases", _validate_list),
        "LocalModelCreateRelease": processor("LocalModelCreateRelease", _validate_release_create),
        "LocalModelGetRelease": processor("LocalModelGetRelease", _validate_get),
        "LocalModelCreateDeployment": processor("LocalModelCreateDeployment", _validate_deployment_create),
        "LocalModelGetDeployment": processor("LocalModelGetDeployment", _validate_get),
    }
