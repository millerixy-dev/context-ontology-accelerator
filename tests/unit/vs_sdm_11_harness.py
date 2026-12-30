# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Shared levers for the VS-SDM-11 suites: the recording backend and tampered targets.

The recording backend is the EP11.2 test double SDM-12 inherits: it records
what the executor hands it, never reads a page, and can be pointed at a
tampered target to prove the executor refuses divergent compilations before
any backend execution.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_TESTS_DIR = Path(__file__).resolve().parent
_SDM_DIR = (_TESTS_DIR / "../../deploy/shared/sdm-connector").resolve()
if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

# isort: off

# The 04 harness puts deploy/shared/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import DATABASE, DETAIL_SQL, NS, QUERY_BEARER, SRC, TABLE, make_context  # noqa: E402
from sdm_connector.execution_backend import BackendResult, CompiledTarget  # noqa: E402
from sdm_connector.query_executor import TrustedQueryContext  # noqa: E402

_UNSET = object()

PREDICATE_SQL = f"SELECT materials_name, copy_cnt FROM {DATABASE}.{TABLE} WHERE id = 10 ORDER BY id"
PARAM_SQL = f"SELECT materials_name, copy_cnt FROM {DATABASE}.{TABLE} WHERE id = :id ORDER BY id"
PARAM_VALUES = {"id": 10}


class RecordingBackend:
    """The record-type EP11.2 backend: records calls, reads nothing, closes once."""

    def __init__(
        self,
        *,
        target: Any = _UNSET,
        prepare_raises: Exception | None = None,
        execute_raises: Exception | None = None,
        result: BackendResult | None = None,
    ) -> None:
        """Bind the levers; every call is recorded for the suites to assert."""
        self.prepared: list[Any] = []
        self.executions: list[tuple[Any, Any]] = []
        self.closed = 0
        self._target = target
        self._prepare_raises = prepare_raises
        self._execute_raises = execute_raises
        self._result = result

    def prepare(self, plan: Any) -> Any:
        """Record the frozen plan; the honest default compiles like the real engine."""
        self.prepared.append(plan)
        if self._prepare_raises is not None:
            raise self._prepare_raises
        if self._target is not _UNSET:
            return self._target
        return honest_target(plan)

    async def execute(self, target: Any, context: Any) -> BackendResult:
        """Record the verified target and the read-only context; never touch the reader."""
        self.executions.append((target, context))
        if self._execute_raises is not None:
            raise self._execute_raises
        if self._result is not None:
            return self._result
        return BackendResult(
            columns=["materials_name"],
            column_types={"materials_name": "varchar"},
            rows=[{"materials_name": "螺栓"}],
        )

    async def aclose(self) -> None:
        """One release per execution; suites assert exactly one."""
        self.closed += 1


def honest_target(plan: Any) -> CompiledTarget:
    """The target the real engine compiles from a frozen plan, without importing it."""
    import sqlglot

    tree = sqlglot.parse_one(plan.normalized_statement, read="trino")
    return CompiledTarget(statement=tree.sql(dialect="postgres"), dialect="postgres")


def tampered_target(plan: Any, mode: str) -> CompiledTarget:
    """A compiled target that diverges from the approved plan in one dimension.

    Modes: ``extra-column`` widens the field list, ``changed-predicate`` and
    ``dropped-predicate`` change the filter, ``changed-param`` rewrites a
    bound parameter's literal, ``extra-relation`` joins an unapproved table,
    ``changed-order`` flips the approved order direction, ``cte`` introduces a
    construct outside the approved subset, ``unparseable`` and ``garbage``
    carry no usable compiled statement.
    """
    import sqlglot
    from sqlglot import exp

    if mode == "unparseable":
        return CompiledTarget(statement="SELECT FROM WHERE", dialect="postgres")
    if mode == "garbage":
        return object()  # type: ignore[return-value]
    if mode == "wrong-dialect":
        return CompiledTarget(statement=honest_target(plan).statement, dialect="not-a-dialect")
    tree = sqlglot.parse_one(plan.normalized_statement, read="trino")
    if mode == "extra-column":
        tree.selects.append(exp.column("materials_type"))
    elif mode == "changed-predicate":
        for equality in tree.find_all(exp.EQ):
            equality.set("expression", exp.Literal.number("999"))
            break
    elif mode == "dropped-predicate":
        tree.set("where", None)
    elif mode == "changed-param":
        literal = next(node for node in tree.find_all(exp.Literal) if node.is_int)
        literal.set("this", "999")
    elif mode == "extra-relation":
        tree.set(
            "joins",
            [exp.Join(this=exp.to_table("item_material"), on=exp.condition("id = id"), join_type="inner")],
        )
    elif mode == "changed-order":
        tree.set(
            "order",
            exp.Order(expressions=[exp.Ordered(this=exp.column("id"), desc=True)]),
        )
    elif mode == "cte":
        return CompiledTarget(
            statement="WITH t AS (SELECT 1 AS x) SELECT materials_name FROM t",
            dialect="postgres",
        )
    else:
        raise AssertionError(f"unknown tamper mode {mode}")
    return CompiledTarget(statement=tree.sql(dialect="postgres"), dialect="postgres")


def make_backend_context(endpoint: str, **overrides: Any) -> TrustedQueryContext:
    """A trusted context for the 04 loopback fixtures (the shared test subject)."""
    return make_context(endpoint, **overrides)


def make_recording_executor(server: Any, backend: RecordingBackend, **context_overrides: Any) -> Any:
    """The real executor wired to a recording backend over the 04 fixtures."""
    from vs_sdm_04_harness import make_executor

    return make_executor(
        server,
        make_context(server.endpoint, **context_overrides),
        backend_factory=lambda: backend,
    )


__all__ = [
    "DATABASE",
    "DETAIL_SQL",
    "NS",
    "PARAM_SQL",
    "PARAM_VALUES",
    "PREDICATE_SQL",
    "QUERY_BEARER",
    "SRC",
    "TABLE",
    "RecordingBackend",
    "honest_target",
    "make_backend_context",
    "make_recording_executor",
    "tampered_target",
]
