# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The disposable Community adapter: one run, one sealed database, no deployment.

Applicability (design.md §5): local M2 rehearsal only. The fixture that loads
the S2 graph into a throwaway Community container is the *only* code that
holds the container's temporary admin credentials and driver; it hands this
executor the driver it already owns, and nothing else ever sees a connection.
Serve, the strategy and MCP see only :class:`ReadOnlyGraphExecutor`.

Every execution re-establishes that this is still the same disposable run:

1. The test binding is re-resolved from the control store against the run
   context the fixture holds — a state directory copied from another run, a
   missing or tampered binding, an expired run or a different container,
   volume, database or generation is a refusal (that is how a persistent
   target is refused: it is simply not this run's binding).
2. The database's access mode is re-read from the ``system`` database and must
   be ``read-only`` — a target that became writable again is refused before
   any business statement runs.
3. The plan is re-validated and then executed in a read-only transaction on
   the business database, with the remaining request budget as the timeout.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from coa_model_runtime import TestBindingError, TestRunContext, resolve_test_binding

from coa_serve.exceptions import QueryIncompleteError

from .audit import ENGINE_NL_TO_CYPHER, EXECUTED, REFUSED, REPLAYED, ExecutionAudit, statement_digest
from .authorization import QueryAccessDeniedError
from .executor import (
    ControlledPlan,
    ExecutionRefusedError,
    ExecutionTicket,
    _validate_plan_shape,
    authorize_or_none,
    cancelled,
    remaining_seconds,
)
from .result_check import validate_probe_rows
from .termination import ExecutionTerminatedError, TerminationReason, classify_driver_error

# The access-mode probe runs on the system database: it must never touch the
# business database outside a read-only transaction. The statement is static;
# the database name is matched client-side, so no identifier is ever spliced.
_ACCESS_PROBE = "SHOW DATABASES YIELD name, access RETURN name, access"


class LocalCommunityExecutor:
    """Runs controlled plans against the fixture's sealed disposable database."""

    def __init__(
        self,
        *,
        driver: Any,
        control_db: Path,
        report_digest: str,
        context: TestRunContext,
        clock: Callable[[], Any] | None = None,
        audit_sink: Callable[[ExecutionAudit], None] | None = None,
    ):
        """Adopt the fixture-owned driver and the run's binding coordinates.

        Args:
            driver: The driver the fixture created with the container's
                temporary admin credentials. It is held privately; this object
                exposes nothing but :meth:`execute`.
            control_db: The disposable control library holding the test binding.
            report_digest: The verification report the binding hangs from.
            context: The run context the fixture itself holds.
            clock: Injectable datetime factory (UTC); tests expire the run.
            audit_sink: Receives one sanitized :class:`ExecutionAudit` per
                attempt; nothing is recorded when omitted.
        """
        from datetime import UTC, datetime

        self._driver = driver
        self._control_db = Path(control_db)
        self._report_digest = report_digest
        self._context = context
        self._clock = clock or (lambda: datetime.now(UTC))
        self._audit_sink = audit_sink

    def execute(
        self,
        plan: ControlledPlan,
        *,
        deadline: float | None = None,
        ticket: ExecutionTicket | None = None,
    ) -> list[dict[str, Any]]:
        """Run one controlled plan; refuse everything else before any business read."""
        started = time.monotonic()
        stage = ["bind"]
        model_digests = f"report={self._report_digest[:12]}@{self._context.generation}"
        statement = plan.statement if isinstance(plan, ControlledPlan) else ""
        try:
            rows = self._execute(plan, deadline=deadline, ticket=ticket, stage=stage)
        except ExecutionRefusedError as error:
            self._emit_audit(ticket, started, model_digests, statement, stage=stage[0], reason=error.reason)
            raise
        except ExecutionTerminatedError as error:
            self._emit_audit(ticket, started, model_digests, statement, stage=stage[0], reason=error.reason.value)
            raise
        except (QueryIncompleteError, QueryAccessDeniedError) as error:
            self._emit_audit(
                ticket,
                started,
                model_digests,
                statement,
                stage=stage[0],
                reason=getattr(error, "message", None) or getattr(error, "reason", None),
            )
            raise
        replay_of = ticket.replay_of if ticket is not None else None
        self._emit_audit(
            ticket,
            started,
            model_digests,
            statement,
            outcome=REPLAYED if replay_of else EXECUTED,
            rows=len(rows),
            replay_of=replay_of,
        )
        return rows

    def _execute(
        self,
        plan: ControlledPlan,
        *,
        deadline: float | None,
        ticket: ExecutionTicket | None,
        stage: list[str],
    ) -> list[dict[str, Any]]:
        """The guarded flow; ``stage`` is an out-parameter for the audit."""
        if not isinstance(plan, ControlledPlan):
            raise ExecutionRefusedError("executor.not_a_controlled_plan")
        _validate_plan_shape(plan.statement, plan.parameters)
        budget = remaining_seconds(deadline)
        if budget is not None and budget <= 0:
            raise ExecutionRefusedError("executor.deadline_exceeded")

        # 1. Still the same disposable run, still bound to this report.
        self._require_binding()

        # 2. Still sealed database-level read-only.
        access = self._database_access()
        if access != "read-only":
            raise ExecutionRefusedError("executor.database_not_read_only")

        # 3. The latest business authorization is checked before the statement.
        stage[0] = "authorize"
        authorize_or_none(ticket)

        # A cancelled transport delivers nothing, not even a started read.
        if cancelled(ticket):
            raise ExecutionTerminatedError(TerminationReason.CANCELLED)

        stage[0] = "read"
        # 4. One read-only transaction on the business database, bounded by
        # the remaining request budget through the driver's own unit-of-work
        # timeout (the locked driver refuses a session-level default).
        try:
            with self._driver.session(database=self._context.database) as session:
                rows = session.execute_read(self._bounded_read(budget), plan)
        except ExecutionTerminatedError:
            raise
        except Exception as error:
            reason = classify_driver_error(error)
            if reason is not None:
                raise ExecutionTerminatedError(reason) from None
            raise

        stage[0] = "delivery"
        # 5. Delivery gate: a cancellation or a budget exhausted while the
        # rows were in flight discards them whole.
        if cancelled(ticket):
            raise ExecutionTerminatedError(TerminationReason.CANCELLED)
        remaining = remaining_seconds(deadline)
        if remaining is not None and remaining <= 0:
            raise ExecutionTerminatedError(TerminationReason.TIMEOUT)

        # 6. The run must still be this run when rows leave — an expired or
        # withdrawn binding or authorization discards the result whole.
        self._require_binding()
        authorize_or_none(ticket)
        validate_probe_rows(plan, rows)
        return rows

    def _require_binding(self) -> None:
        """Re-resolve the run's test binding from the control store."""
        try:
            resolve_test_binding(self._control_db, self._report_digest, self._context, now=self._clock())
        except TestBindingError as error:
            raise ExecutionRefusedError(f"executor.test_binding:{error}") from error

    def _database_access(self) -> str | None:
        """Read the business database's current access mode from the system database."""
        with self._driver.session(database="system") as session:
            result = session.run(_ACCESS_PROBE)
            for record in result:
                if record["name"] == self._context.database:
                    return record["access"]
        return None

    def _bounded_read(self, budget: float | None) -> Callable[[Any, ControlledPlan], list[dict[str, Any]]]:
        """Wrap the plan submission with the driver's transaction timeout.

        Same contract as the formal executor: the locked driver's
        ``unit_of_work(timeout=...)`` bounds the real read transaction; a
        controlled stand-in records the timeout on the callable instead.
        """
        if budget is None:
            return self._run_plan

        def work(tx: Any, plan: ControlledPlan) -> list[dict[str, Any]]:
            return self._run_plan(tx, plan)

        try:
            from neo4j import unit_of_work
        except ImportError:  # a controlled stand-in records the same contract
            work.timeout = budget  # type: ignore[attr-defined]
            return work
        return unit_of_work(timeout=budget)(work)

    @staticmethod
    def _run_plan(tx: Any, plan: ControlledPlan) -> list[dict[str, Any]]:
        """Submit the audited statement inside the read-only transaction."""
        return tx.run(plan.statement, plan.parameters).data()

    def _emit_audit(
        self,
        ticket: ExecutionTicket | None,
        started: float,
        model_digests: str,
        statement: str,
        *,
        outcome: str = REFUSED,
        rows: int | None = None,
        stage: str | None = None,
        reason: str | None = None,
        replay_of: str | None = None,
    ) -> None:
        """Emit one sanitized audit record; nothing is recorded without a sink."""
        if self._audit_sink is None:
            return
        self._audit_sink(
            ExecutionAudit(
                request_id=ticket.request_id if ticket else "",
                outcome=outcome,
                engine=ENGINE_NL_TO_CYPHER,
                model_digests=model_digests,
                authorization_digest=ticket.subject_digest if ticket else "",
                statement_digest=statement_digest(statement) if statement else "",
                duration_ms=int((time.monotonic() - started) * 1000),
                row_count=rows,
                truncated=False if rows is not None else None,
                stage=stage,
                reason=reason,
                replay_of=replay_of,
            )
        )
