# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The controlled read-only execution contract every Cypher adapter implements.

The query chain never sees a connection, a session, a driver or a text-execute
interface. It sees :class:`ControlledPlan` — one audited statement with typed
parameters, built by the compiler from approved identifiers only — and an
executor that runs exactly that plan in a read-only transaction. Anything
else (a raw string, a second statement, a write, a procedure call) is a
refusal, not an input.

Both adapters of design.md §5 implement this contract:

* :class:`coa_serve.tier2.cypher.local_executor.LocalCommunityExecutor` — the
  disposable Community container the test fixture alone owns; applicability:
  local M2 rehearsal only, never a deployment.
* :class:`coa_serve.tier2.cypher.verified_executor.VerifiedNeo4jExecutor` —
  the deployment adapter with two independent read-only proofs;
  applicability: operator-configured deployments only.

Statements are not executed as received: the plan is structurally validated
at construction *and* again before the executor sends it, so a hand-built
plan object cannot smuggle an unreviewed statement past the boundary.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol


class ExecutionRefusedError(Exception):
    """A controlled execution was refused before any business statement ran.

    As with authorization denials, the reason is internal: callers learn that
    the read was refused, not which internal gate refused it.
    """

    def __init__(self, reason: str):
        """Record the internal reason; it is never sent to the caller."""
        self.reason = reason
        super().__init__(reason)


# Statements a controlled plan may never contain, checked before execution as
# defense in depth behind the compiler's own audit. Multi-statement payloads
# are refused by the single-statement shape check below.
_FORBIDDEN = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|CALL|FOREACH|LOAD\s+CSV|USE|DROP|SHUTDOWN)\b",
    re.IGNORECASE,
)
# One plain read: a MATCH ... RETURN with a LIMIT on parameters, and nothing else.
_SINGLE_READ = re.compile(r"^\s*MATCH\b.*\bRETURN\b[^;]*$", re.IGNORECASE | re.DOTALL)
# A RETURN item must be one property access under an alias: `o.order_id AS order_id`.
# A bare variable would return a whole node; anything else is not an audited shape.
_RETURN_ITEM = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\s+AS\s+[A-Za-z_][A-Za-z0-9_]*\s*$")
_BARE_VARIABLE = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*$")
# The statement must close with a parameterized LIMIT — the uniqueness probe.
_LIMIT = re.compile(r"\bLIMIT\s+\$([A-Za-z_][A-Za-z0-9_]*)\s*$", re.IGNORECASE)


def _validate_plan_shape(statement: str, parameters: Mapping[str, Any]) -> None:
    """Refuse anything but a single parameterized read with typed parameters."""
    if not isinstance(statement, str) or not statement.strip():
        raise ExecutionRefusedError("plan.statement_missing")
    if ";" in statement:
        raise ExecutionRefusedError("plan.multiple_statements")
    if not _SINGLE_READ.match(statement):
        raise ExecutionRefusedError("plan.not_a_single_read")
    if _FORBIDDEN.search(statement):
        raise ExecutionRefusedError("plan.forbidden_clause")
    for key, value in parameters.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key or ""):
            raise ExecutionRefusedError("plan.parameter_name")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ExecutionRefusedError("plan.parameter_type")
    _validate_return_clause(statement, parameters)


def _validate_return_clause(statement: str, parameters: Mapping[str, Any]) -> None:
    """The RETURN must be property projections only, closed by a parameterized LIMIT.

    A bare variable would hand back a whole node; a literal or missing LIMIT
    would break the uniqueness probe (the probe limit is a typed parameter,
    so two-row detection cannot be lowered by statement text).
    """
    limit = _LIMIT.search(statement)
    if limit is None:
        raise ExecutionRefusedError("plan.probe_limit_missing")
    limit_value = parameters.get(limit.group(1))
    if isinstance(limit_value, bool) or not isinstance(limit_value, int):
        raise ExecutionRefusedError("plan.probe_limit_parameter")
    return_match = re.search(r"\bRETURN\b(.*)$", statement[: limit.start()], re.IGNORECASE | re.DOTALL)
    if return_match is None:  # pragma: no cover - _SINGLE_READ already required RETURN
        raise ExecutionRefusedError("plan.not_a_single_read")
    for item in return_match.group(1).split(","):
        if not item.strip():
            raise ExecutionRefusedError("plan.return_item")
        if _RETURN_ITEM.match(item):
            continue
        if _BARE_VARIABLE.match(item):
            raise ExecutionRefusedError("plan.full_node_return")
        raise ExecutionRefusedError("plan.return_item")


class ControlledPlan:
    """One audited statement with its typed parameters and expected columns."""

    statement: str
    parameters: dict[str, str | int]
    columns: tuple[str, ...]
    __slots__ = ("statement", "parameters", "columns")

    def __init__(self, *, statement: str, parameters: Mapping[str, str | int], columns: tuple[str, ...]):
        """Freeze one plan after structural validation.

        Args:
            statement: The single audited MATCH ... RETURN statement, with
                ``$parameter`` references only.
            parameters: Typed parameters: values are strings or integers
                (booleans are refused), keys are plain identifiers.
            columns: The columns the statement returns, in order — checked
                against the rows before they leave the executor.
        """
        _validate_plan_shape(statement, parameters)
        if not columns or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column or "") for column in columns):
            raise ExecutionRefusedError("plan.columns")
        object.__setattr__(self, "statement", statement)
        object.__setattr__(self, "parameters", dict(parameters))
        object.__setattr__(self, "columns", tuple(columns))

    def __setattr__(self, name: str, value: Any) -> None:
        """Plans are immutable."""
        raise AttributeError("ControlledPlan is immutable")


@dataclass(frozen=True)
class ExecutionTicket:
    """Caller context for one execution: correlation, control and audit.

    The strategy layer supplies this per read; every field is optional so the
    boundary stays usable in isolation.

    * ``request_id`` correlates the audit record with the caller's request.
    * ``subject_digest`` is the already-sanitized authorization digest — the
      executor never sees the raw subject or the rule contents.
    * ``cancel`` is polled before the statement and again before delivery; a
      cancelled read delivers nothing.
    * ``authorize`` re-validates the *latest* business authorization — called
      before the statement and again before delivery, so a mid-flight
      revocation discards the rows.
    * ``replay_of`` marks this execution as a fixed-plan replay of a recorded
      request (acceptance evidence), distinguishing it from a live read.
    """

    request_id: str = ""
    subject_digest: str = ""
    cancel: Callable[[], bool] | None = None
    authorize: Callable[[], None] | None = None
    replay_of: str | None = None


def authorize_or_none(ticket: ExecutionTicket | None) -> None:
    """Run the ticket's latest-authorization check, if one was supplied."""
    if ticket is not None and ticket.authorize is not None:
        ticket.authorize()


def cancelled(ticket: ExecutionTicket | None) -> bool:
    """Whether the caller cancelled this read."""
    return ticket is not None and ticket.cancel is not None and ticket.cancel()


class ReadOnlyGraphExecutor(Protocol):
    """The only execution surface the query chain ever sees."""

    def execute(
        self,
        plan: ControlledPlan,
        *,
        deadline: float | None = None,
        ticket: ExecutionTicket | None = None,
    ) -> list[dict[str, Any]]:
        """Run one controlled plan in a read-only transaction and return its rows.

        Args:
            plan: The audited plan; anything else is a refusal.
            deadline: A ``time.monotonic()`` instant the read must finish by.
            ticket: Correlation, cancellation and authorization context.
        """
        ...


def order_query_plan(
    *, order_id: str, projection: frozenset[str] | tuple[str, ...], probe_limit: int = 2
) -> ControlledPlan:
    """The approved single-node equality lookup for one order.

    This is the shape group 4's compiler produces; it lives here so the
    executor boundary can be tested against the real plan before the compiler
    exists. The statement is assembled from approved identifiers only: the
    order id and probe limit travel as parameters, never as text.
    """
    extra = tuple(sorted(set(projection) - {"order_id"}))
    if not extra and "order_id" not in set(projection):
        raise ExecutionRefusedError("plan.empty_projection")
    fields = ", ".join(f"o.{column} AS {column}" for column in extra)
    return_part = "o.order_id AS order_id" + (f", {fields}" if fields else "")
    statement = f"MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN {return_part} LIMIT $probeLimit"
    return ControlledPlan(
        statement=statement,
        parameters={"orderId": order_id, "probeLimit": probe_limit},
        columns=("order_id", *extra),
    )


def remaining_seconds(deadline: float | None) -> float | None:
    """Seconds left before the deadline, or ``None`` when there is no deadline."""
    if deadline is None:
        return None
    return deadline - time.monotonic()
