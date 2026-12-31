# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The deployment adapter: two independent proofs, both checked, every time.

Applicability (design.md §5): operator-configured deployments only — never
the disposable local rehearsal, which uses :class:`LocalCommunityExecutor`.

Two registrations guard one business read:

* the **activation registration** — the read-only account that verified the
  graph, whose proof digest the verification report recorded as
  ``proof_sha256``. Its proof is re-validated here and its digest must still
  equal the report's, so a report written with any other proof (including the
  VS02 disposable-test sentinel) is refused: the query proof can never
  substitute for the activation digest.
* the **query registration** — an independent read-only account and its
  current proof, taken from the trusted query configuration. The accounts may
  differ; the two targets must agree on domain, graph source, generation,
  endpoint and database.

Inside the transaction the *actual* identity, roles and database are checked
against the query registration, and both proofs are re-validated before any
row is returned to the caller.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coa_model_runtime import (
    GraphSourceError,
    ReadOnlyProof,
    is_test_evidence,
    proof_digest,
    verify_read_only_proof,
)
from coa_model_runtime import (
    resolve as resolve_binding,
)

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

_IDENTITY_PROBE = "SHOW CURRENT USER"
_DATABASE_PROBE = "CALL db.info() YIELD name RETURN name"


@dataclass(frozen=True)
class ExpectedBinding:
    """The snapshot identity a planned read expects to find at execution time.

    Built once per request from the verified model the plan was compiled
    against; :meth:`VerifiedNeo4jExecutor.execute_bound` compares it with the
    binding actually resolved for the transaction — before the statement is
    sent and again before delivery — so a switch between planning and reading
    ends the request before any business row is touched.
    """

    release: str
    deployment_seq: int
    manifest_sha256: str
    generation: str
    report_digest: str

    @classmethod
    def from_model(cls, model: Any) -> ExpectedBinding:
        """Freeze the binding identity of one verified effective model."""
        return cls(
            release=model.release,
            deployment_seq=model.deployment_seq,
            manifest_sha256=model.manifest_sha256,
            generation=model.generation,
            report_digest=model.report_digest,
        )

    def matches(self, record: Any) -> bool:
        """Whether the resolved active record is still this exact snapshot."""
        return (
            record.mapping.release,
            record.mapping.deployment_seq,
            record.mapping.manifest_sha256,
            record.generation,
            record.digest(),
        ) == (
            self.release,
            self.deployment_seq,
            self.manifest_sha256,
            self.generation,
            self.report_digest,
        )


class VerifiedNeo4jExecutor:
    """Runs controlled plans for deployments, behind the two-proof gate."""

    def __init__(
        self,
        *,
        control_db: Path,
        activation_proof: ReadOnlyProof,
        query_proof: ReadOnlyProof,
        credentials: Callable[[str], str | None],
        driver_factory: Callable[..., Any] | None = None,
        driver_available: Callable[[], bool] | None = None,
        clock: Callable[[], datetime] | None = None,
        audit_sink: Callable[[ExecutionAudit], None] | None = None,
    ):
        """Hold the two registrations and the credential lookup.

        Args:
            control_db: The control library with the active graph binding.
            activation_proof: The proof of the account that verified the graph;
                its digest must equal the active report's ``proof_sha256``.
            query_proof: The proof of the independent read-only query account.
            credentials: Resolves a password environment variable name to the
                password, without logging it.
            driver_factory: Creates the driver from ``(uri, auth, ...)``;
                defaults to the real Neo4j driver, lazily imported. Tests
                inject a controlled stand-in.
            driver_available: Probes whether the locked driver can be loaded;
                defaults to importing the real ``neo4j`` package. When it
                reports unavailable, no credential is ever read.
            clock: Injectable UTC now; tests expire proofs.
            audit_sink: Receives one sanitized :class:`ExecutionAudit` per
                attempt — executed, refused (with stage and controlled reason)
                or replayed. Nothing is logged when omitted.
        """
        self._control_db = Path(control_db)
        self._activation_proof = activation_proof
        self._query_proof = query_proof
        self._credentials = credentials
        self._driver_factory = driver_factory or self._real_driver
        self._driver_available = driver_available or self._real_driver_available
        self._clock = clock or (lambda: datetime.now(UTC))
        self._audit_sink = audit_sink

    @staticmethod
    def _real_driver_available() -> bool:
        """Whether the locked driver is importable in this installation.

        Checked *before* any credential is read, so a deployment without the
        ``lpg-cypher`` extra never touches the password environment either.
        """
        try:
            import neo4j  # noqa: F401 - availability probe only
        except ImportError:  # pragma: no cover - exercised in packaging tests
            return False
        return True

    @staticmethod
    def _real_driver(uri: str, auth: tuple[str, str], **timeout: Any) -> Any:
        """Lazily import the driver so a deployment without it never loads it."""
        try:
            from neo4j import GraphDatabase
        except ImportError:  # pragma: no cover - exercised in packaging tests
            raise ExecutionRefusedError("executor.driver_unavailable") from None
        return GraphDatabase.driver(uri, auth=auth, **timeout)

    def execute(
        self,
        plan: ControlledPlan,
        *,
        domain: str,
        graph_source: str,
        deadline: float | None = None,
        ticket: ExecutionTicket | None = None,
    ) -> list[dict[str, Any]]:
        """Run one controlled plan after both proofs and the binding hold."""
        started = time.monotonic()
        # Out-parameters for the audit: where the attempt stopped, which model.
        stage = ["bind"]
        model_digests = [""]
        statement = plan.statement if isinstance(plan, ControlledPlan) else ""
        try:
            rows = self._execute(
                plan,
                domain=domain,
                graph_source=graph_source,
                deadline=deadline,
                ticket=ticket,
                stage=stage,
                model_digests=model_digests,
            )
        except ExecutionRefusedError as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=error.reason,
            )
            raise
        except ExecutionTerminatedError as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=error.reason.value,
            )
            raise
        except (QueryIncompleteError, QueryAccessDeniedError) as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=getattr(error, "message", None) or getattr(error, "reason", None),
            )
            raise
        replay_of = ticket.replay_of if ticket is not None else None
        self._emit_audit(
            ticket,
            started=started,
            outcome=REPLAYED if replay_of else EXECUTED,
            model_digests=model_digests[0],
            statement=statement,
            rows=len(rows),
            truncated=False,
            replay_of=replay_of,
        )
        return rows

    def execute_bound(
        self,
        plan: ControlledPlan,
        *,
        expected: ExpectedBinding,
        domain: str,
        graph_source: str,
        deadline: float | None = None,
        ticket: ExecutionTicket | None = None,
    ) -> list[dict[str, Any]]:
        """Run one controlled plan after the *expected* binding still holds.

        The controlled entry the request-level adapter calls: the caller froze
        the binding it planned against, and the executor refuses before the
        statement — and again before delivery — unless the binding it actually
        resolves is that same snapshot. Shares the whole guarded flow with
        :meth:`execute`; only the binding comparison differs.
        """
        started = time.monotonic()
        stage = ["bind"]
        model_digests = [""]
        statement = plan.statement if isinstance(plan, ControlledPlan) else ""
        try:
            rows = self._execute(
                plan,
                domain=domain,
                graph_source=graph_source,
                deadline=deadline,
                ticket=ticket,
                stage=stage,
                model_digests=model_digests,
                expected=expected,
            )
        except ExecutionRefusedError as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=error.reason,
            )
            raise
        except ExecutionTerminatedError as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=error.reason.value,
            )
            raise
        except (QueryIncompleteError, QueryAccessDeniedError) as error:
            self._emit_audit(
                ticket,
                started=started,
                outcome=REFUSED,
                model_digests=model_digests[0],
                statement=statement,
                stage=stage[0],
                reason=getattr(error, "message", None) or getattr(error, "reason", None),
            )
            raise
        replay_of = ticket.replay_of if ticket is not None else None
        self._emit_audit(
            ticket,
            started=started,
            outcome=REPLAYED if replay_of else EXECUTED,
            model_digests=model_digests[0],
            statement=statement,
            rows=len(rows),
            truncated=False,
            replay_of=replay_of,
        )
        return rows

    def _execute(
        self,
        plan: ControlledPlan,
        *,
        domain: str,
        graph_source: str,
        deadline: float | None,
        ticket: ExecutionTicket | None,
        stage: list[str],
        model_digests: list[str],
        expected: ExpectedBinding | None = None,
    ) -> list[dict[str, Any]]:
        """The guarded flow; ``stage`` and ``model_digests`` are out-parameters for the audit."""
        if not isinstance(plan, ControlledPlan):
            raise ExecutionRefusedError("executor.not_a_controlled_plan")
        _validate_plan_shape(plan.statement, plan.parameters)

        record = self._resolve_record(domain, graph_source)
        if is_test_evidence(record):
            raise ExecutionRefusedError("executor.test_evidence_refused")
        self._check_proofs(record)
        binding_before = self._binding_key(record)
        model_digests[0] = self._model_digests(record)
        if expected is not None and not expected.matches(record):
            # The plan was compiled against another snapshot: refuse before
            # any authorization, driver or statement work happens.
            raise ExecutionRefusedError("executor.binding_mismatch")

        # The latest business authorization is checked before the statement...
        stage[0] = "authorize"
        authorize_or_none(ticket)

        # A cancelled transport delivers nothing, not even a started read.
        if cancelled(ticket):
            raise ExecutionTerminatedError(TerminationReason.CANCELLED)

        stage[0] = "read"
        # The remaining request budget bounds connection and transaction alike.
        budget = remaining_seconds(deadline)
        if budget is not None and budget <= 0:
            raise ExecutionRefusedError("executor.deadline_exceeded")

        # The driver gate comes before the credential lookup: a deployment
        # without the lpg-cypher extra reads no password and builds no driver.
        if not self._driver_available():
            raise ExecutionRefusedError("executor.driver_unavailable")

        password = self._credentials(self._query_proof.target.password_env)
        if not password:
            raise ExecutionRefusedError("executor.missing_credentials")
        query_target = self._query_proof.target
        driver = self._driver_factory(
            query_target.uri,
            (query_target.username, password),
            connection_timeout=query_target.timeout,
            connection_acquisition_timeout=query_target.timeout,
            max_transaction_retry_time=0,
        )
        try:
            # The locked driver (6.4.1) refuses a session-level
            # ``default_transaction_timeout``; the read transaction is bounded
            # through the driver's own unit-of-work timeout instead. Retries
            # are already disabled on the driver, so the budget cannot be
            # silently extended.
            with driver.session(database=query_target.database) as session:
                self._verify_live_account(session, budget)
                rows = session.execute_read(self._bounded_read(budget), plan)
        except ExecutionTerminatedError:
            raise
        except Exception as error:
            # Classify before any generic merging: the driver's own text never
            # leaves this boundary.
            reason = classify_driver_error(error)
            if reason is not None:
                raise ExecutionTerminatedError(reason) from None
            raise
        finally:
            driver.close()

        stage[0] = "delivery"
        # Delivery gate: a cancellation or a budget exhausted while the rows
        # were being read discards them before anything else is checked.
        if cancelled(ticket):
            raise ExecutionTerminatedError(TerminationReason.CANCELLED)
        remaining = remaining_seconds(deadline)
        if remaining is not None and remaining <= 0:
            raise ExecutionTerminatedError(TerminationReason.TIMEOUT)

        # The binding, both proofs and the *latest* business authorization must
        # still hold for the rows about to be delivered. A release or
        # generation switched mid-flight, or a revocation landed between the
        # statement and delivery, discards the result whole.
        record_after = self._resolve_record(domain, graph_source)
        if expected is not None:
            if not expected.matches(record_after):
                raise ExecutionRefusedError("executor.binding_mismatch")
        elif self._binding_key(record_after) != binding_before:
            raise ExecutionRefusedError("executor.binding_changed")
        self._check_proofs(record_after)
        authorize_or_none(ticket)
        # The raw rows are judged before anything is delivered: duplicates,
        # foreign keys, nulls or probe-limit exhaustion end the read whole.
        validate_probe_rows(plan, rows)
        return rows

    def _bounded_read(self, budget: float | None) -> Callable[[Any, ControlledPlan], list[dict[str, Any]]]:
        """Wrap the guarded read work with the driver's transaction timeout.

        With no budget the undecorated work runs under the server default;
        with one, the locked driver's ``unit_of_work(timeout=...)`` decorator
        makes the database itself terminate an over-long transaction. The
        decorated callable carries ``timeout`` so a controlled stand-in can
        assert what the real driver would apply.
        """
        if budget is None:
            return self._read

        # A bound method cannot carry the timeout attribute used by stand-ins.
        def work(tx: Any, plan: ControlledPlan) -> list[dict[str, Any]]:
            return self._read(tx, plan)

        return self._bounded(budget, work)

    def _emit_audit(
        self,
        ticket: ExecutionTicket | None,
        *,
        started: float,
        outcome: str,
        model_digests: str,
        statement: str,
        rows: int | None = None,
        truncated: bool | None = None,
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
                truncated=truncated,
                stage=stage,
                reason=reason,
                replay_of=replay_of,
            )
        )

    @staticmethod
    def _model_digests(record: Any) -> str:
        """The model/source version combination the executed binding stood for."""
        return f"schema={record.schema_sha256[:12]}/mapping={record.mapping_sha256[:12]}@{record.generation}"

    @staticmethod
    def _binding_key(record: Any) -> tuple[Any, ...]:
        """The identity of the active binding a delivered result must answer to."""
        return (
            record.proof_sha256,
            record.generation,
            record.mapping.release,
            record.mapping.deployment_seq,
            record.mapping.manifest_sha256,
        )

    def _resolve_record(self, domain: str, graph_source: str) -> Any:
        """Read the active verification report for this domain and source."""
        try:
            return resolve_binding(self._control_db, domain, graph_source)
        except GraphSourceError as error:
            raise ExecutionRefusedError(f"executor.binding:{error}") from error

    def _check_proofs(self, record: Any) -> None:
        """Validate both registrations and their consistency with the report.

        The activation proof is bound to the report by digest; the query proof
        is validated on its own; and the two registrations must describe the
        same target apart from the account name.
        """
        try:
            verify_read_only_proof(self._activation_proof.target, self._activation_proof)
        except GraphSourceError as error:
            raise ExecutionRefusedError("executor.activation_proof_invalid") from error
        if proof_digest(self._activation_proof) != record.proof_sha256:
            raise ExecutionRefusedError("executor.activation_digest_mismatch")
        try:
            verify_read_only_proof(self._query_proof.target, self._query_proof)
        except GraphSourceError as error:
            raise ExecutionRefusedError("executor.query_proof_invalid") from error
        activation, query = self._activation_proof.target, self._query_proof.target
        scope = ("domain", "graph_source", "database", "generation", "uri")
        if (
            tuple(getattr(activation, field) for field in scope) != tuple(getattr(query, field) for field in scope)
            or activation.generation != record.generation
        ):
            raise ExecutionRefusedError("executor.registrations_inconsistent")

    def _read(self, tx: Any, plan: ControlledPlan) -> list[dict[str, Any]]:
        """Submit the controlled plan inside one explicitly read transaction."""
        return tx.run(plan.statement, plan.parameters).data()

    def _verify_live_account(self, session: Any, budget: float | None) -> None:
        """Check the live identity, roles and database before the business read.

        The identity probe is an administration statement and the database
        probe a read query; the current server refuses to mix statement types
        in one explicit transaction, so each check runs in its own read
        transaction ahead of the bounded plan transaction.
        """
        user = session.execute_read(self._bounded_probe(budget, _IDENTITY_PROBE))
        if user["user"] != self._query_proof.target.username:
            raise ExecutionRefusedError("executor.identity_mismatch")
        if frozenset(user.get("roles") or ()) != self._query_proof.roles:
            raise ExecutionRefusedError("executor.roles_mismatch")
        database = session.execute_read(self._bounded_probe(budget, _DATABASE_PROBE))
        if database["name"] != self._query_proof.target.database:
            raise ExecutionRefusedError("executor.database_mismatch")

    def _bounded_probe(self, budget: float | None, probe: str) -> Callable[[Any], dict[str, Any]]:
        """Bind one probe statement to its own read transaction under the budget."""

        def work(tx: Any) -> dict[str, Any]:
            return tx.run(probe).single(strict=True)

        return self._bounded(budget, work)

    def _bounded(self, budget: float | None, work: Callable[..., Any]) -> Callable[..., Any]:
        """Apply the driver's own unit-of-work timeout to one transaction work."""
        if budget is None:
            return work
        try:
            from neo4j import unit_of_work
        except ImportError:  # a controlled stand-in records the same contract
            work.timeout = budget  # type: ignore[attr-defined]
            return work
        return unit_of_work(timeout=budget)(work)
