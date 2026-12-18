# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serve-layer orchestration exceptions.

Neutral home for cross-tier exceptions raised at the orchestration boundary.
Tier-specific safety exceptions (e.g. ``UnsafeSQLError``) stay with their
module (``tier2/sql_firewall.py``).

Each exception maps to a Smithy error shape in ``models/src/main/smithy/serve.smithy``
and carries the HTTP status code for handler-boundary serialization.
"""

from __future__ import annotations

import traceback
from pathlib import Path


class ServeError(Exception):
    """Base for all serve-layer typed errors."""

    status_code: int = 500
    error_type: str = "InternalError"

    def __init__(self, message: str):
        """Store the human-readable message and pass it to the base Exception."""
        self.message = message
        super().__init__(message)

    def to_dict(self, request_id: str) -> dict:
        """Serialize the error into the API's JSON error shape."""
        return {
            "error": self.error_type,
            "message": self.message,
            "requestId": request_id,
            "statusCode": self.status_code,
        }


class AccessDeniedError(ServeError):
    """SQL firewall data-level deny — HTTP 403."""

    status_code = 403
    error_type = "AccessDeniedError"

    def __init__(self, reason: str | None = None):
        """Record the internal deny reason without leaking it in the client message."""
        self.reason = reason
        super().__init__("Access denied")


class NamespaceScopeDeniedError(AccessDeniedError):
    """A SQL reference names an object outside the requested namespace — HTTP 403.

    Subclass of :class:`AccessDeniedError` (same 403 / ``AccessDeniedError`` client
    error type), but this is a *policy* denial that states policy rather than data,
    so — unlike a data-level deny — its reason IS surfaced in the client message.
    """

    def __init__(self, reason: str):
        """Surface the policy reason as the client message."""
        ServeError.__init__(self, reason)
        self.reason = reason


class ValidationError(ServeError):
    """A well-formed request carried an invalid value — HTTP 400.

    Raised at the routed boundary for a deterministic system-preflight rejection
    that is NOT a wire ``RejectionCode``: an empty question or an out-of-range pin
    (``tierOverride`` / ``startTier`` / ``mode``). The model layer already rejects
    these on the request path; this is the direct (MCP) path's defense in depth,
    and it surfaces as a ``ValidationError`` rather than a ``RejectionCode`` so a
    client never sees empty-or-invalid-pin as a gibberish code.
    """

    status_code = 400
    error_type = "ValidationError"


class QueryRejectedError(ServeError):
    """A well-formed question was rejected by a deterministic check — HTTP 400.

    Carries a machine-readable ``rejectionCode`` (only ``GIBBERISH`` today — an
    empty query or an invalid pin is a :class:`ValidationError`, never a
    ``RejectionCode``). No LLM call is made for a rejected request.
    """

    status_code = 400
    error_type = "QueryRejectedError"

    def __init__(self, message: str, rejection_code: str = "GIBBERISH"):
        """Record the client-safe message and the wire rejection code.

        Args:
            message: Human-readable, client-safe reason for the rejection.
            rejection_code: The wire ``RejectionCode`` value (``GIBBERISH``).
        """
        self.rejection_code = rejection_code
        super().__init__(message)

    def to_dict(self, request_id: str) -> dict:
        """Serialize with the ``rejectionCode`` the ``QueryRejectedError`` contract requires."""
        payload = super().to_dict(request_id)
        payload["rejectionCode"] = self.rejection_code
        return payload


class QueryTranslationError(ServeError):
    """NL-to-SPARQL translation failed — HTTP 400."""

    status_code = 400
    error_type = "QueryTranslationError"


class AmbiguousReferenceError(ServeError):
    """A query names a table that more than one source or schema answers to — HTTP 400.

    A bare (unqualified) reference whose name exists in two or more of the
    namespace's sources cannot be attributed to one physical table, so the query
    is refused rather than run against a guessed source. Like
    :class:`NamespaceScopeDeniedError` this is a policy statement, so its message
    (the reference, its candidates, and how to proceed) is surfaced. It is a
    terminal outcome: the tier runner must let it propagate, as it does for
    :class:`AccessDeniedError`.
    """

    status_code = 400
    error_type = "AmbiguousReferenceError"


class DataSourceUnavailableError(ServeError):
    """Backend data source (OpenSearch, Neptune, Bedrock) unreachable — HTTP 502."""

    status_code = 502
    error_type = "DataSourceUnavailableError"

    def __init__(self, message: str, reason: str | None = None):
        """Record an optional controlled failure category alongside the client-safe message.

        Args:
            message: Client-safe description; never the driver's own text.
            reason: A controlled ``FailureReason`` value, or ``None`` to omit it.
        """
        self.reason = reason
        super().__init__(message)

    def to_dict(self, request_id: str) -> dict:
        """Serialize with the controlled ``reason``, omitted when unset."""
        payload = super().to_dict(request_id)
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload


class QueryNotExpressibleError(ServeError):
    """A pinned strategy cannot express the request — HTTP 400.

    The question needs a condition, relationship or aggregation the strategy does
    not support, or it is ambiguous and clarification was refused. Terminal: no
    other engine is tried, and no business read was attempted.
    """

    status_code = 400
    error_type = "QueryNotExpressibleError"


class QueryAccessDeniedError(AccessDeniedError):
    """A caller with query rights on the namespace lacks the read scope for the instances — HTTP 403.

    Deliberately a subclass of :class:`AccessDeniedError` (same 403) with its own
    ``error_type``, so a client can tell a data-scope denial inside a namespace the
    caller can see from the namespace itself being invisible. The client message
    stays "Access denied": it never states whether the instance exists, and the
    internal reason is not serialized.
    """

    error_type = "QueryAccessDeniedError"


class StrategyUnavailableError(ServeError):
    """A pinned strategy is not enabled here, or the downstream service does not support it — HTTP 503.

    Terminal: the request is refused rather than answered by another engine.
    """

    status_code = 503
    error_type = "StrategyUnavailableError"


class QueryIncompleteError(ServeError):
    """A read completed but its result cannot be delivered whole — HTTP 502.

    Duplicate keys, a missing required value, a type error, or a result cut short
    by the row cap. Terminal: no partial row is delivered.
    """

    status_code = 502
    error_type = "QueryIncompleteError"


class GrantUnreadableError(ServeError):
    """The caller's grant on the namespace can't be read, so access can't be decided — HTTP 503, fails closed."""

    status_code = 503
    error_type = "GrantUnreadableError"


class NamespaceNotFoundError(ServeError):
    """Namespace UUID does not exist — HTTP 404."""

    status_code = 404
    error_type = "NamespaceNotFoundError"
    # The contract's NamespaceRejectionCode, sent on every path (JSON and stream).
    rejection_code = "UNKNOWN_NAMESPACE"

    def to_dict(self, request_id: str) -> dict:
        """Serialize with the contract's ``rejectionCode``."""
        payload = super().to_dict(request_id)
        payload["rejectionCode"] = self.rejection_code
        return payload


class NoResultError(ServeError):
    """A pinned resolution tier produced no result — HTTP 404.

    A metric/tier miss is a normal "no data found" outcome, NOT a server fault.
    When a caller pins a tier (``tierOverride``) and that tier yields nothing, the
    orchestrator raises this instead of an ``InternalError`` (500), so clients can
    tell "nothing matched" from "server broke" and must not retry a deterministic
    miss.
    """

    status_code = 404
    error_type = "NoResultError"

    def __init__(self, message: str = "No result for the requested tier", tier: int | None = None):
        """Record which pinned tier produced no result."""
        self.tier = tier
        super().__init__(message)


def raised_at(error: BaseException) -> str:
    """Where ``error`` was raised, as ``module:line`` of its traceback's last frame; empty without a traceback.

    For a log that leaves out the message, which can quote the question or data values.
    """
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{Path(last.filename).stem}:{last.lineno}"
