# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""ExecutionBackend SPI for approved SDM plans (VS-SDM-11, EP11).

The EP4 executor previously owned every step after approval: page reads, the
request-level DataFusion session and the final statement. This module splits
target compilation and execution behind one internal protocol so SDM-12 can
inject a different backend without touching approval, budget or delivery.

Three pieces, all internal to the self-hosted package:

- **EP11.1** :class:`LogicalPlan` — the caller-side plan frozen by the
  policy after binding and audit but before engine-dialect rendering: the
  normalized statement text (parameters already bound as literals), the typed
  parameter pairs, the per-relation referenced-column map and a digest over
  the approval chain. It rides on :class:`ApprovedPlan.logical` and reuses the
  plan's ``read_specs``; old plans that only carry a statement stay on the
  existing single-backend path, and no dialect is reverse-engineered from
  rendered text.
- **EP11.2** :class:`ExecutionBackend` — ``prepare`` compiles the frozen plan
  into a :class:`CompiledTarget` without any business read; ``execute`` runs
  the compiled target under a :class:`BackendExecutionContext` carrying the
  approved plan, participant specs, one query reader, the shared budget, the
  deadline and the authorization probe; ``aclose`` releases the execution's
  resources. The executor re-verifies the target against the frozen plan
  before the first read and constructs the native :class:`QueryResult` itself.
- **EP11.3** :class:`DataFusionEngine` — the existing paged-read, Arrow and
  request-level session path wrapped as a backend. It shares the executor's
  read and registration helpers, keeps one session per execution and never
  references the executor class.

Backends are resolved by name (:data:`DATAFUSION_BACKEND_NAME` today);
requesting an unregistered name is refused, and removing the assembly leaves
the native startup and other sources untouched.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from sdm_connector.query_executor import (
    QUERY_PAGE_END_SEMANTICS,
    SdmExecutionRefused,
    _brief,
    read_all_pages,
    register_and_run,
)

if TYPE_CHECKING:
    from sdm_connector.query_executor import ApprovedPlan, ModelReadSpec, RequestBudget

DATAFUSION_BACKEND_NAME = "datafusion"

_ENGINE_DIALECT = "postgres"
_CALLER_DIALECT = "trino"


@dataclass(frozen=True)
class LogicalPlan:
    """The frozen caller-side plan an approval produced (EP11.1).

    ``normalized_statement`` is the audited statement after parameter
    binding, rendered back in the caller dialect — the exact tree the policy
    approved, before engine-dialect rendering. ``params`` records the typed
    parameter pairs for backends that bind remotely (SDM-12). ``column_map``
    maps every approved relation to the columns the plan references.
    ``policy_digest`` digests the approval chain the plan was frozen under.
    """

    normalized_statement: str
    params: tuple[tuple[str, Any], ...]
    column_map: Mapping[str, frozenset[str]]
    policy_digest: str


_APPROVAL_FACT_KEYS = ("namespaceId", "sourceId", "code", "modelVersion", "discoveryDigest", "release", "primaryKey")


def approval_digest(candidates: Mapping[str, Mapping[str, Any]]) -> str:
    """A stable digest over the approval chain facts one plan was frozen under."""
    facts = {
        code: {key: candidate.get(key) for key in _APPROVAL_FACT_KEYS} for code, candidate in sorted(candidates.items())
    }
    payload = json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def freeze_logical_plan(
    *,
    tree: Any,
    params: Mapping[str, Any] | None,
    column_map: Mapping[str, frozenset[str]],
    approval: Mapping[str, Mapping[str, Any]],
) -> LogicalPlan:
    """Freeze the approved caller-side plan before engine-dialect rendering (EP11.1).

    ``tree`` is the audited statement tree with parameters already bound;
    ``approval`` maps each participating model code to its recorded binding
    candidate. The frozen plan is plain data — no dialect rendering, no reads.
    """
    return LogicalPlan(
        normalized_statement=tree.sql(dialect=_CALLER_DIALECT),
        params=tuple(sorted(((str(name), value) for name, value in (params or {}).items()), key=lambda item: item[0])),
        column_map=dict(column_map),
        policy_digest=approval_digest(approval),
    )


@dataclass(frozen=True)
class CompiledTarget:
    """The backend's compiled statement, in the dialect ``execute`` runs it in."""

    statement: str
    dialect: str


@dataclass(frozen=True)
class BackendExecutionContext:
    """The read-only execution facts one backend execution runs under (EP11.2).

    Assembled by the executor after the target passed re-verification: the
    approved plan and its participant specs, one query reader bound to the
    request credential, the shared request budget, the effective deadline,
    the full-rowset ceiling, the credential scope for empty-rowset schemas
    and the authorization probe. No credential value and no identity object
    crosses into the backend.
    """

    plan: ApprovedPlan
    specs: tuple[ModelReadSpec, ...]
    reader: Any
    budget: RequestBudget
    deadline: float
    max_full_rows: int
    schema_scope: frozenset[str]
    probe: Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class BackendResult:
    """One backend execution's outcome: ordered columns, types, rows, end evidence."""

    columns: list[str]
    column_types: dict[str, str]
    rows: list[dict[str, Any]]
    end_evidence: str = QUERY_PAGE_END_SEMANTICS


@runtime_checkable
class ExecutionBackend(Protocol):
    """The internal SPI one execution delegates target compilation and reads to."""

    def prepare(self, plan: LogicalPlan) -> CompiledTarget:
        """Compile the frozen plan into the backend's target; zero business reads."""
        ...

    async def execute(self, target: CompiledTarget, context: BackendExecutionContext) -> BackendResult:
        """Run the verified target under the read-only execution context."""
        ...

    async def aclose(self) -> None:
        """Release this execution's resources; later executions build their own."""
        ...


class DataFusionEngine:
    """The existing paged-read, Arrow and request-level session path (EP11.3).

    ``prepare`` renders the frozen plan into the engine dialect and proves it
    re-parses — compilation only, no reads. ``execute`` reuses the executor's
    shared paged-read and registration helpers: every participant is read
    under its approved order and the shared budget, each logical relation is
    registered once in an exclusive request-level session, and the session
    always closes. Sessions are never shared across requests; ``aclose``
    releases the backend's own handle after the session already closed itself.
    """

    def __init__(self, *, session_factory: Callable[[], Any] | None = None) -> None:
        """Bind the request-level session factory the deployment provides."""
        from sdm_connector.sql_engine import LocalSqlEngine

        self._session_factory = session_factory or LocalSqlEngine

    def prepare(self, plan: LogicalPlan) -> CompiledTarget:
        """Compile the frozen plan into the engine dialect; no business reads."""
        import sqlglot

        try:
            tree = sqlglot.parse_one(plan.normalized_statement, read=_CALLER_DIALECT)
        except Exception as exc:  # noqa: BLE001 — an unreadable plan is a refusal
            raise SdmExecutionRefused(
                "backend-plan-unreadable", f"the approved plan does not re-parse: {_brief(exc)}"
            ) from exc
        statement = tree.sql(dialect=_ENGINE_DIALECT)
        try:
            sqlglot.parse_one(statement, read=_ENGINE_DIALECT)
        except Exception as exc:  # noqa: BLE001 — the compiled text must re-parse
            raise SdmExecutionRefused(
                "backend-plan-unreadable", f"the engine-dialect plan does not re-parse: {_brief(exc)}"
            ) from exc
        return CompiledTarget(statement=statement, dialect=_ENGINE_DIALECT)

    async def execute(self, target: CompiledTarget, context: BackendExecutionContext) -> BackendResult:
        """Read every participant, register once and run the compiled target."""
        rows_by_relation = await read_all_pages(
            context.reader,
            context.specs,
            budget=context.budget,
            deadline=context.deadline,
            max_full_rows=context.max_full_rows,
            probe=context.probe,
        )
        columns, column_types, rows = await register_and_run(
            session_factory=self._session_factory,
            specs=context.specs,
            rows_by_relation=rows_by_relation,
            statement=target.statement,
            limit_rows=context.plan.max_rows + 1,
            deadline=context.deadline,
            schema_scope=context.schema_scope,
        )
        return BackendResult(columns=columns, column_types=column_types, rows=rows)

    async def aclose(self) -> None:
        """Release the backend handle; the request-level session closed itself."""
        return None


EXECUTION_BACKEND_FACTORIES: dict[str, Callable[[], ExecutionBackend]] = {
    DATAFUSION_BACKEND_NAME: DataFusionEngine,
}


def resolve_execution_backend_factory(name: str) -> Callable[[], ExecutionBackend]:
    """The named backend constructor; an unregistered name is refused.

    Raises:
        ValueError: ``name`` is not a registered backend — an explicitly
            selected but missing implementation never starts.
    """
    factory = EXECUTION_BACKEND_FACTORIES.get(name)
    if factory is None:
        available = ", ".join(sorted(EXECUTION_BACKEND_FACTORIES))
        raise ValueError(f"execution backend {name!r} is not registered; available backends: {available}")
    return factory
