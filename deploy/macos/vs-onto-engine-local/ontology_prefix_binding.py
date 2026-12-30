# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Namespace induce-prefix binding store (vs-console-induce-prefix-reuse).

One confirmed IRI prefix per namespace UUID, persisted as the
``inducePrefixBinding`` map attribute on the namespaces table's
``NS#{uuid}/METADATA`` item (the item native provisioning already creates for
``dataZoneProjectId``). Three consumers share this one implementation:

* the entry's ``OntologyPrefixRoutes`` group — GET/PUT management and the GET
  induce read route, enabled with ``ONTOLOGY_PREFIX_ROUTES=1``;
* the engine's dispatch/accept guards — injected into the native
  ``coa_ontology`` modules by ``ontology_prefix_bootstrap.py`` when the engine
  is served with ``INDUCE_PREFIX_BINDING=1``;
* the PUT path's pre-confirm checks, which read the engine's own registry,
  version and job tables (``DYNAMODB_TABLE``) in-process.

A flag-off deployment never imports this module: the native engine modules
keep their ``_prefix_binding_guard = None`` interface default and the entry
never binds the group, so native startup, contracts and callers stay
unchanged. The value of an enabled deployment is the one flag turning both
halves on together — the entry cannot know the engine's process env, so the
script couples them by construction (design.md D4 启动完整性).
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from coa_common.constants import validate_ontology_uri_prefix

_log = logging.getLogger("ontology_prefix_binding")

# The METADATA attribute carrying the confirmed binding. Nested map so future
# fields (migration notes, confirmed subject metadata) join without a layout change.
BINDING_FIELD = "inducePrefixBinding"


class BindingUnavailable(Exception):
    """503-class: the binding store (or a table it reads) is not readable."""


class NamespaceMissing(Exception):
    """404-class: the namespace's METADATA item does not exist."""


class PrefixConflict(Exception):
    """409-class: the requested value contradicts persisted or registered state."""

    def __init__(self, reason: str, message: str) -> None:
        """``reason`` is the machine-readable conflict code the route returns."""
        super().__init__(message)
        self.reason = reason
        self.message = message


class ConfirmationRace(Exception):
    """The conditional write lost to a concurrent confirm; re-read decides."""


def normalize_ontology_uri_prefix(value: object) -> str:
    """Return the canonical stored form of a caller-supplied IRI prefix.

    Same rule the native request model applies (``WorkbenchInductionRequest
    ._normalize_uri_prefix``): charset-checked via the shared
    ``validate_ontology_uri_prefix``, then a bare prefix gains ``#`` while an
    explicit trailing ``/`` is kept verbatim. Raises ``ValueError`` on invalid
    input — callers map that to the native validation error (400/422).
    """
    checked = validate_ontology_uri_prefix(value)
    if not checked.endswith(("#", "/")):
        checked += "#"
    return checked


def _namespaces_table() -> Any:
    """The namespaces-table handle from the binding-side environment."""
    table_name = os.environ.get("NAMESPACES_TABLE", "")
    region = os.environ.get("AWS_REGION", "us-east-1")
    if not table_name:
        raise BindingUnavailable("NAMESPACES_TABLE is not configured")
    import boto3

    return boto3.resource("dynamodb", region_name=region).Table(table_name)


def read_binding(table: Any, namespace_id: str) -> dict[str, str] | None:
    """Strongly-consistent read of one namespace's confirmed binding.

    Returns the ``inducePrefixBinding`` map or None while unconfirmed. A
    namespace whose METADATA item is missing reads as unconfirmed — the PUT
    path turns that into 404 only when asked to write.
    """
    try:
        item = table.get_item(Key={"PK": f"NS#{namespace_id}", "SK": "METADATA"}, ConsistentRead=True).get("Item")
    except Exception as exc:
        raise BindingUnavailable(f"binding read failed for namespace {namespace_id}: {exc}") from exc
    binding = item.get(BINDING_FIELD) if item else None
    if not isinstance(binding, dict):
        return None
    return {str(k): str(v) for k, v in binding.items()}


def confirm_binding(table: Any, namespace_id: str, prefix: str, subject: str) -> dict[str, str]:
    """Atomically write the first confirmation for one namespace.

    Conditional update on the METADATA item: the item must exist (an
    unprovisioned namespace never gains a binding) and the field must be
    unset, so two concurrent confirms leave exactly one winner. ``SET``
    preserves the item's existing attributes (``dataZoneProjectId`` and
    friends). The loser of a race gets ``ConditionalCheckFailedException``;
    the route re-reads and resolves equal-value retry vs conflict.
    """
    now = datetime.now(UTC).isoformat()
    binding = {"prefix": prefix, "confirmedBy": subject, "confirmedAt": now}
    try:
        table.update_item(
            Key={"PK": f"NS#{namespace_id}", "SK": "METADATA"},
            UpdateExpression=f"SET {BINDING_FIELD} = :binding",
            ConditionExpression="attribute_exists(PK) AND attribute_not_exists(" + BINDING_FIELD + ")",
            ExpressionAttributeValues={":binding": binding},
        )
    except Exception as exc:
        code = str(((getattr(exc, "response", None) or {}).get("Error", {}) or {}).get("Code", ""))
        if code == "ConditionalCheckFailedException":
            if _metadata_absent(table, namespace_id):
                raise NamespaceMissing(f"Namespace '{namespace_id}' has no metadata record") from exc
            raise ConfirmationRace(namespace_id) from exc
        raise BindingUnavailable(f"binding write failed for namespace {namespace_id}: {exc}") from exc
    return binding


def _metadata_absent(table: Any, namespace_id: str) -> bool:
    try:
        item = table.get_item(Key={"PK": f"NS#{namespace_id}", "SK": "METADATA"}, ConsistentRead=True).get("Item")
    except Exception as exc:
        raise BindingUnavailable(f"binding read failed for namespace {namespace_id}: {exc}") from exc
    return not item


def resolve_confirmation(table: Any, namespace_id: str, prefix: str, subject: str) -> tuple[str, dict[str, str]]:
    """The PUT entry point: confirm, same-value retry, or conflict.

    Returns ``("confirmed", binding)`` for a fresh write and
    ``("already-confirmed", binding)`` for an equal-value retry; raises
    ``NamespaceMissing`` (404), ``PrefixConflict`` (409) or
    ``BindingUnavailable`` (503). The same-value retry short-circuits before
    any engine-table read, so a retry never depends on the engine store.
    """
    existing = read_binding(table, namespace_id)
    if existing:
        if existing.get("prefix") == prefix:
            return "already-confirmed", existing
        raise PrefixConflict(
            "prefix-confirmed",
            f"Namespace '{namespace_id}' already confirmed the prefix "
            f"'{existing.get('prefix', '')}'; confirmed values are fixed for the "
            f"namespace's lifetime.",
        )
    verify_confirmable(namespace_id, prefix)
    try:
        binding = confirm_binding(table, namespace_id, prefix, subject)
    except ConfirmationRace:
        winner = read_binding(table, namespace_id)
        if winner is None:
            raise NamespaceMissing(f"Namespace '{namespace_id}' has no metadata record") from None
        if winner.get("prefix") == prefix:
            return "already-confirmed", winner
        raise PrefixConflict(
            "prefix-confirmed",
            f"Namespace '{namespace_id}' was confirmed as '{winner.get('prefix', '')}' by a "
            "concurrent request; the requested value is rejected.",
        ) from None
    return "confirmed", binding


def verify_confirmable(namespace_id: str, prefix: str) -> None:
    """Pre-confirm checks against the engine's registry, version head and jobs.

    A confirmable namespace either has no registered induced ontology at all
    (empty space), or exactly one whose ``ontology_id`` equals the requested
    value — ingest status (``ingesting``, a failed import) does not change the
    verdict because the accept invariant holds regardless of ingest state.
    Reference/foundational ontologies are registry rows too but never
    participate. Multiple induced registrations, a version head naming another
    ontology, or a still-running induction make the namespace
    unconfirmable until an operator resolves them. Engine-table read failures
    are 503-class, never a silent pass.
    """
    from coa_ontology import dynamo_store
    from coa_ontology.versions import registry as version_registry

    induced = dynamo_store.list_ontologies_registry(namespace_id, ontology_type="induced")
    ids = [str(row.get("ontology_id") or "") for row in induced]
    if len(ids) > 1:
        raise PrefixConflict(
            "multiple-induced",
            f"Namespace '{namespace_id}' holds {len(ids)} registered induced ontologies; "
            "resolve them to one before confirming a prefix.",
        )
    if len(ids) == 1 and ids[0] != prefix:
        raise PrefixConflict(
            "registered-mismatch",
            f"Namespace '{namespace_id}' already registered the induced ontology "
            f"'{ids[0]}'; the requested prefix '{prefix}' does not match it.",
        )
    head = version_registry.head_version(namespace_id)
    head_id = str((head or {}).get("ontology_id") or "")
    if head_id and head_id != prefix:
        raise PrefixConflict(
            "version-head-mismatch",
            f"Namespace '{namespace_id}' publishes versions of ontology '{head_id}'; "
            f"the requested prefix '{prefix}' does not match it.",
        )
    if _induction_in_flight(namespace_id):
        raise PrefixConflict(
            "induction-in-flight",
            f"Namespace '{namespace_id}' still has an induction running; wait for it to finish before confirming.",
        )


def _induction_in_flight(namespace_id: str) -> bool:
    """Live induction lock or non-terminal induction job for the namespace."""
    from coa_ontology import dynamo_store

    table = dynamo_store._get_table()  # noqa: SLF001 — native engine table truth
    lock = table.get_item(
        Key={"PK": dynamo_store._induction_lock_pk(namespace_id), "SK": "STATUS"}  # noqa: SLF001
    ).get("Item")
    if lock:
        acquired = lock.get("acquired_ts")
        stale_before = datetime.now(UTC).timestamp() - dynamo_store._STALE_INDUCTION_LOCK_SECONDS  # noqa: SLF001
        if not isinstance(acquired, Decimal) or acquired >= Decimal(str(stale_before)):
            return True
    for job in dynamo_store.list_jobs(namespace_id, limit=100):
        # The native store's own terminal union (completed/failed/cancelled/
        # ingested) is the single source of truth; a post-accept "ingested"
        # job is finished writing, not an induction still in flight.
        if str(job.get("status") or "") not in dynamo_store.TERMINAL_JOB_STATUSES:
            return True
    return False


# ── Engine-side guards (injected into the native modules) ────────────────


def dispatch_guard(namespace: str, requested_prefix: str) -> str:
    """The induce dispatch hook: validate the request prefix, return the persisted one.

    Called by ``coa_ontology.induce_catalog`` before any strategy dispatch, so
    an unconfirmed namespace, a mismatched legacy value or a store failure
    stops before the lock, job record, proposal stub or worker thread exist.
    The persisted value is returned and replaces the request's copy, so every
    strategy (including the bridge) runs on the confirmed prefix regardless of
    what an old client sent. Raises HTTPException: 409 distinguishes
    ``prefix_not_configured`` from ``prefix_mismatch``, 503 is a store failure.
    """
    from fastapi import HTTPException

    try:
        table = _namespaces_table()
        binding = read_binding(table, namespace)
    except BindingUnavailable as exc:
        raise HTTPException(
            503,
            {
                "code": "prefix_binding_unavailable",
                "message": "The prefix binding store is not readable right now.",
            },
        ) from exc
    if binding is None:
        raise HTTPException(
            409,
            {
                "code": "prefix_not_configured",
                "message": (
                    f"Namespace '{namespace}' has no confirmed ontology URI prefix. "
                    "A platform administrator must confirm it in the namespace settings "
                    "before inducing."
                ),
            },
        )
    persisted = binding.get("prefix", "")
    if requested_prefix != persisted:
        raise HTTPException(
            409,
            {
                "code": "prefix_mismatch",
                "message": (
                    f"Request prefix '{requested_prefix}' does not match the namespace's "
                    f"confirmed prefix '{persisted}'. Re-induce under the confirmed prefix."
                ),
            },
        )
    return persisted


def accept_guard(namespace: str, proposal_ontology_id: str, target_ontology_id: str) -> None:
    """The accept hook: the proposal id AND the final target must be the binding.

    Called by ``coa_ontology.proposals`` after the proposal is read and the
    target resolved, before any write: a stale proposal induced under a
    different prefix, and an explicit merge naming another target, are both
    conflicts even though the other identifier might equal the binding. Raises
    HTTPException with the same 409/503 split as the dispatch guard.
    """
    from fastapi import HTTPException

    try:
        table = _namespaces_table()
        binding = read_binding(table, namespace)
    except BindingUnavailable as exc:
        raise HTTPException(
            503,
            {
                "code": "prefix_binding_unavailable",
                "message": "The prefix binding store is not readable right now.",
            },
        ) from exc
    if binding is None:
        raise HTTPException(
            409,
            {
                "code": "prefix_not_configured",
                "message": (
                    f"Namespace '{namespace}' has no confirmed ontology URI prefix; the proposal cannot be accepted."
                ),
            },
        )
    persisted = binding.get("prefix", "")
    if proposal_ontology_id != persisted:
        raise HTTPException(
            409,
            {
                "code": "prefix_mismatch",
                "message": (
                    f"Proposal was induced under '{proposal_ontology_id}', which does not "
                    f"match the namespace's confirmed prefix '{persisted}'. Reject it and "
                    "re-induce under the confirmed prefix."
                ),
            },
        )
    if target_ontology_id != persisted:
        raise HTTPException(
            409,
            {
                "code": "prefix_mismatch",
                "message": (
                    f"Accept target '{target_ontology_id}' does not match the namespace's "
                    f"confirmed prefix '{persisted}'."
                ),
            },
        )


def inject_engine_guard() -> dict[str, str]:
    """Patch the native engine modules with the binding guards; fail fast on bad config.

    Runs in the engine process from ``ontology_prefix_bootstrap.py`` before
    the native app is imported. Startup failure on a missing table or region
    is deliberate: a deployment that turns the extension on must not serve
    unguarded induction.
    """
    missing = [var for var in ("NAMESPACES_TABLE", "AWS_REGION") if not os.getenv(var)]
    if missing:
        raise SystemExit(f"ontology_prefix_bootstrap: missing environment: {', '.join(missing)}")

    from coa_ontology import induce_catalog, proposals

    induce_catalog._prefix_binding_guard = dispatch_guard  # type: ignore[assignment]
    proposals._prefix_binding_guard = accept_guard  # type: ignore[assignment]
    _log.info(
        "prefix_binding_guard_injected namespaces_table=%s table=%s",
        os.environ["NAMESPACES_TABLE"],
        os.environ.get("DYNAMODB_TABLE", ""),
    )
    return {
        "namespaces_table": os.environ["NAMESPACES_TABLE"],
        "engine_table": os.environ.get("DYNAMODB_TABLE", ""),
    }
