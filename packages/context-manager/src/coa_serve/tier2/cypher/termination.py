# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Termination classification for controlled graph reads.

A read that ends abnormally — timeout, disconnect, authentication failure or
cancellation — is classified *here*, before the verification client's generic
exception merging, and travels as one controlled reason. The driver's own
exception text never leaves this boundary: the caller sees
``executor.terminated:<REASON>`` and nothing else, and a cancelled transport
delivers no rows.

The classification matches exception *class names*, not the driver package,
so controlled stand-ins classify exactly like the real driver and the module
stays importable without it.
"""

from __future__ import annotations

from enum import StrEnum


class TerminationReason(StrEnum):
    """The controlled reason a read ended abnormally."""

    TIMEOUT = "TIMEOUT"
    CONNECTION_FAILED = "CONNECTION_FAILED"
    DATABASE_AUTH_FAILED = "DATABASE_AUTH_FAILED"
    CANCELLED = "CANCELLED"
    # Strategy-level terminations. A pinned explicit Cypher request ends on any
    # of these; none of them is a strategy miss and none may fall through to
    # another Tier 2 engine or Tier 3.
    TARGET_UNAVAILABLE = "TARGET_UNAVAILABLE"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    QUERY_ACCESS_DENIED = "QUERY_ACCESS_DENIED"
    NOT_EXPRESSIBLE = "NOT_EXPRESSIBLE"
    QUERY_INCOMPLETE = "QUERY_INCOMPLETE"


class ExecutionTerminatedError(Exception):
    """A read was terminated; the reason is controlled, the detail is not.

    The driver's original exception is never chained into this error and never
    reaches the caller: message text, endpoints and credentials stay inside the
    adapter. The audit trail records ``reason`` and the termination stage.
    """

    def __init__(self, reason: TerminationReason):
        """Carry the controlled reason; the message is the reason alone."""
        self.reason = reason
        super().__init__(f"executor.terminated:{reason.value}")


class CypherTerminationError(Exception):
    """A pinned Cypher request ended; it is terminal, never a strategy miss.

    ``stage`` is the last step that actually ran, so the trace can show a
    refusal at ``authorize`` without recording ``compile`` or ``execute`` that
    never happened. The original exception is deliberately not chained: its
    message may carry endpoints, parameters or authorization-rule internals.
    """

    def __init__(self, reason: TerminationReason, stage: str):
        """Carry only the controlled reason and the stage reached."""
        self.reason = reason
        self.stage = stage
        super().__init__(f"cypher.terminated:{reason.value}@{stage}")


# Ordered: auth first (an auth failure is never a connectivity flake), then
# timeouts, then connectivity. Names come from the Neo4j driver's exception
# hierarchy plus the Python builtins a stand-in naturally raises.
_AUTH_MARKERS = ("Auth",)
_TIMEOUT_MARKERS = ("Timeout", "TimedOut")
_CONNECTION_MARKERS = (
    "ServiceUnavailable",
    "SessionExpired",
    "ConnectionFailed",
    "ConnectionError",
    "ConnectionReset",
    "ConnectionBroken",
    "DatabaseUnavailable",
    "WriteServiceUnavailable",
)


def classify_driver_error(error: BaseException) -> TerminationReason | None:
    """Map a driver-side exception to a controlled reason, if it has one."""
    name = type(error).__name__
    if any(marker in name for marker in _AUTH_MARKERS):
        return TerminationReason.DATABASE_AUTH_FAILED
    if any(marker in name for marker in _TIMEOUT_MARKERS):
        return TerminationReason.TIMEOUT
    if any(marker in name for marker in _CONNECTION_MARKERS):
        return TerminationReason.CONNECTION_FAILED
    return None
