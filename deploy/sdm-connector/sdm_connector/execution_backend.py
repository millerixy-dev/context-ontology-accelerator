# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""ExecutionBackend SPI for approved SDM plans (VS-SDM-11, EP11).

SQL is computed only by the approved SDM SQL service. This module keeps the
internal protocol that separates target compilation from execution so the
pushdown backend can be swapped for a deployment-injected stand-in without
touching approval, budget or delivery.

Three pieces, all internal to the self-hosted package:

- **EP11.1** :class:`LogicalPlan` — the caller-side plan frozen by the
  policy after binding and audit but before dialect rendering: the
  normalized statement text (parameters already bound as literals), the typed
  parameter pairs, the per-relation referenced-column map and a digest over
  the approval chain. It rides on :class:`~sdm_connector.query_executor.
  ApprovedPlan.logical`; SQL execution requires a frozen plan — a plan
  without one refuses before any submission.
- **EP11.2** :class:`ExecutionBackend` — ``prepare`` compiles the frozen plan
  into a :class:`CompiledTarget` without any business read; ``execute`` runs
  the compiled target under a :class:`BackendExecutionContext` carrying the
  approved plan, its participant bindings and the deadline; ``aclose``
  releases the execution's resources. The executor re-verifies the target
  against the frozen plan before the first read and constructs the native
  :class:`~coa_serve.clients.base.QueryResult` itself.
- the production implementation :class:`~sdm_connector.sql_pushdown.
  SdmPushdownEngine` (VS-SDM-12, EP12) submits the whole approved plan to
  the approved SQL service once; tests may inject recording stand-ins.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sdm_connector.query_executor import ApprovedPlan, ModelReadSpec

_CALLER_DIALECT = "trino"


@dataclass(frozen=True)
class LogicalPlan:
    """The frozen caller-side plan an approval produced (EP11.1).

    ``normalized_statement`` is the audited statement after parameter
    binding, rendered back in the caller dialect — the exact tree the policy
    approved, before dialect rendering. ``params`` records the typed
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
    """Freeze the approved caller-side plan before dialect rendering (EP11.1).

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
    approved plan, its per-participant read bindings and the effective
    deadline — which carries the request's remaining wall-clock budget. No
    credential value, no identity object and no row data cross into the
    backend; the executor owns the authorization probes around the execution.
    """

    plan: ApprovedPlan
    specs: tuple[ModelReadSpec, ...]
    deadline: float


@dataclass(frozen=True)
class BackendResult:
    """One backend execution's outcome: ordered columns, types and rows."""

    columns: list[str]
    column_types: dict[str, str]
    rows: list[dict[str, Any]]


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
