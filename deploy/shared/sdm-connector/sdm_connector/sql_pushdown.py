# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Trusted whole-plan pushdown to the approved SDM SQL service (VS-SDM-12, EP12).

The console-proven ``execute-sql`` interface computes over model codes; this
module adapts an *approved* plan to it without widening what the approval
chain verified. Three internal pieces:

- **EP12.1** :class:`SdmSqlClient` — one POST of the whole read-only plan to
  the deployment-configured SQL path on the approved origin, carrying the
  query credential the EP7.3 provider resolves per submission. The body is
  the real API's single ``{"sql": <statement>}`` (SQL mode): the plan's
  relations were renamed to their published codes by the compiler, and the
  real service ignores ``maxRows``-style parameters, so none are sent. The
  address comes from the serve configuration only — never from tool input, a
  redirect or a console sample — and a redirect is refused instead of
  followed, so the credential never leaves the approved origin.
- **EP12.2** :class:`SdmSqlCompiler` — renders the frozen logical plan into
  the proven Postgres dialect subset (a top-level read-only ``SELECT`` whose
  shape the approved SDM service accepts) and, only *after* the executor
  re-verified that target against the frozen plan, renames the approved
  logical relations to their per-model published codes for the submission.
  The rename is proven equivalent by renaming back and comparing canonical
  SQL. Parameters arrive bound as literals from the frozen plan; no user text
  is ever concatenated and no physical table is ever addressed.
- **EP12.3** envelope verification — the real API's response carries ordered
  ``columns``, array-form ``rows`` and a ``row_count``; it has **no**
  ``columnTypes``, no ``hasMore`` and no participant echo. Array rows are
  normalized to record rows positionally (width must match the columns), and
  types are cited from the plan's approval-frozen manifest declaration where
  one exists — declared columns deliver their audited type, derived columns
  of the approved statement (aggregate aliases) deliver none, and nothing is
  fabricated from response values or defaults. The result's column set must
  equal the approved projection. Binding and version drift are gated by the
  pre-submission live-protocol check; the response-side echo window is a
  documented reduced guarantee, not evidence. The boundary is decided
  fail-closed from ``row_count``: at the service's hard row cap, at the
  plan's delivery ceiling, or at the statement's own LIMIT, completeness
  cannot be proven and the whole query refuses; more rows than the plan
  ceiling are capped (and marked truncated) by the executor. Internal fields
  such as ``semantic_sql`` are dropped, never forwarded.

Failure handling: transport failures, HTTP 401/403/5xx, decode failures,
envelope or boundary drift and an exhausted deadline all raise
:class:`~sdm_connector.query_executor.SdmExecutionFailed` with stable reasons.
Nothing falls back to a page read or another engine, no alternative credential
is tried, and no detail path or SQL text reaches the client body (CWE-209).
Cancellation rides the transport: the submission carries the request's
remaining deadline as its timeout, so an aborted request drops the connection.
The envelope below mirrors the real ``POST /v1/sql/query`` contract measured
against the deployed service on 2026-12-28 (see VS-SDM-09's upstream
feedback); the service's hard row cap is an observed constant pending the
upstream asks registered there.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sdm_connector.api_client import DEFAULT_TIMEOUT_SECONDS, SdmApiError, post_sdm_json
from sdm_connector.credentials import CredentialResolutionError
from sdm_connector.execution_backend import BackendResult, CompiledTarget, LogicalPlan
from sdm_connector.query_credentials import QueryCredentialProvider
from sdm_connector.query_executor import SdmExecutionFailed, SdmExecutionRefused, _brief

if TYPE_CHECKING:
    from sdm_connector.execution_backend import BackendExecutionContext
    from sdm_connector.query_executor import ModelReadSpec

SDM_BACKEND_NAME = "sdm"

_CALLER_DIALECT = "trino"
_ENGINE_DIALECT = "postgres"
_SUBMIT_STAGE = "sql-pushdown"

# The real service appends a hard LIMIT 500 and overrides the statement's own
# LIMIT (measured 2026-12-28). A row_count landing exactly on a boundary the
# connector cannot see past refuses the whole result instead of guessing.
SERVICE_ROW_CAP = 500

_SQL_RESULT_COLUMNS = "sql-result-columns"
_SQL_RESULT_ROWS = "sql-result-rows"
_SQL_RESULT_END = "sql-result-end"
_SQL_SUBMIT_UNREACHABLE = "sql-service-unavailable"
_SQL_SUBMIT_REFUSED = "sql-service-refused"

_NON_READ_STATEMENTS: tuple[type[Any], ...]


def _load_non_read_types() -> tuple[type[Any], ...]:
    """The statement constructs a pushdown target may never contain."""
    from sqlglot import exp

    return (
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Merge,
        exp.Create,
        exp.Drop,
        exp.Alter,
        exp.TruncateTable,
        exp.Command,
        exp.Set,
        exp.Use,
        exp.Transaction,
        exp.Commit,
        exp.Rollback,
        exp.Grant,
        exp.Analyze,
        exp.Copy,
    )


_NON_READ_STATEMENTS = _load_non_read_types()


class SdmSqlCompiler:
    """Render the frozen plan into the pushdown target and the submission text."""

    def prepare(self, plan: LogicalPlan) -> CompiledTarget:
        """Compile the frozen plan into the PG-dialect target; zero business reads.

        The target must be a top-level read-only ``SELECT`` in the proven
        dialect subset. The executor re-verifies the returned target against
        the frozen plan before any read, so equivalence of predicates,
        aggregates, join direction, aliases, NULL handling and numeric
        precision is proven canonically there.
        """
        import sqlglot
        from sqlglot import exp

        try:
            tree = sqlglot.parse_one(plan.normalized_statement, read=_CALLER_DIALECT)
        except Exception as exc:  # noqa: BLE001 — an unreadable plan is a refusal
            raise SdmExecutionRefused(
                "backend-plan-unreadable", f"the approved plan does not re-parse: {_brief(exc)}"
            ) from exc
        if not isinstance(tree, exp.Select):
            raise SdmExecutionRefused("backend-plan-unreadable", "only a top-level read-only SELECT may be pushed down")
        if any(isinstance(node, _NON_READ_STATEMENTS) for node in tree.walk()):
            raise SdmExecutionRefused(
                "backend-plan-unreadable", "the plan carries a statement construct no pushdown may submit"
            )
        statement = tree.sql(dialect=_ENGINE_DIALECT)
        try:
            rendered = sqlglot.parse_one(statement, read=_ENGINE_DIALECT)
        except Exception as exc:  # noqa: BLE001 — the compiled text must re-parse
            raise SdmExecutionRefused(
                "backend-plan-unreadable", f"the pushdown target does not re-parse: {_brief(exc)}"
            ) from exc
        if rendered.sql(dialect=_ENGINE_DIALECT) != statement:
            raise SdmExecutionRefused("backend-plan-unreadable", "the pushdown target does not render back to itself")
        return CompiledTarget(statement=statement, dialect=_ENGINE_DIALECT)

    def render_submission(self, target: CompiledTarget, specs: tuple[ModelReadSpec, ...]) -> str:
        """Rename the approved relations to their published codes; prove equivalence.

        The executor verified ``target`` against the frozen plan by logical
        table name. The submission addresses the same relations by their
        per-model published codes; the rename is proven equivalent by mapping
        the codes back and comparing canonical SQL — any divergence refuses
        before the client submits anything.
        """
        from sqlglot import exp

        relation_to_code = {spec.relation.lower(): spec.model_code for spec in specs}
        code_to_relation = {spec.model_code.lower(): spec.relation for spec in specs}
        tree = self._parse(target.statement, target.dialect, "the verified target does not re-parse")
        if not tree.find_all(exp.Table):
            raise SdmExecutionRefused("backend-target-invalid", "the verified target names no relation")
        for node in tree.find_all(exp.Table):
            code = relation_to_code.get(node.name.lower())
            if code is None:
                raise SdmExecutionRefused(
                    "backend-target-invalid", "the verified target names a relation outside the approved plan"
                )
            node.this.set("this", code)
        submission = tree.sql(dialect=target.dialect)
        round_trip = self._parse(submission, target.dialect, "the submission does not re-parse")
        for node in round_trip.find_all(exp.Table):
            relation = code_to_relation.get(node.name.lower())
            if relation is None:
                raise SdmExecutionRefused(
                    "backend-target-invalid", "the submission names a relation outside the approved plan"
                )
            node.this.set("this", relation)
        if round_trip.sql(dialect=target.dialect) != self._parse(
            target.statement, target.dialect, "the verified target does not re-parse"
        ).sql(dialect=target.dialect):
            raise SdmExecutionRefused(
                "backend-target-divergence", "the submission's code rename changed the approved plan"
            )
        return submission

    def _parse(self, statement: str, dialect: str, detail: str) -> Any:
        """Parse once and refuse anything unreadable."""
        import sqlglot

        try:
            return sqlglot.parse_one(statement, read=dialect)
        except Exception as exc:  # noqa: BLE001 — an unreadable statement is a refusal
            raise SdmExecutionRefused("backend-target-invalid", f"{detail}: {_brief(exc)}") from exc


class SdmSqlClient:
    """One POST of a whole approved plan to the deployment's SQL service."""

    def __init__(
        self,
        endpoint: str,
        sql_path: str,
        *,
        credential_provider: QueryCredentialProvider,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Bind the approved origin, the configured SQL path and the EP7.3 provider.

        The path is an operator-configured constant on the approved origin —
        never derived from a request value, a redirect or a console sample.
        The credential is resolved per submission through the same provider
        the paged reader uses; no alternative identity is tried.
        """
        self._endpoint = endpoint.rstrip("/")
        self._sql_path = sql_path
        self._credential_provider = credential_provider
        self.timeout = timeout

    def submit(
        self,
        statement: str,
        *,
        timeout: float,
    ) -> dict[str, Any]:
        """Submit the whole plan once and return the verified JSON envelope.

        The body is the real SQL API's single ``{"sql": ...}`` (SQL mode): the
        service resolves model codes in ``FROM`` semantically, so the compiler
        has already renamed the approved relations to their published codes.
        No paging, participant or ceiling parameter exists on this interface.

        Raises:
            SdmExecutionFailed: the credential cannot be resolved, the
                transport or HTTP request fails, or the response is not a
                JSON object. The detail never carries SQL text or row values.
        """
        try:
            credential = self._credential_provider.resolve()
        except CredentialResolutionError as error:
            raise SdmExecutionFailed(
                "query-credential-unavailable",
                f"the query credential could not be resolved: {_brief(error)}",
            ) from None
        headers = (
            {"Authorization": credential} if self._credential_provider.kind == "bearer" else {"X-API-Key": credential}
        )
        body = {"sql": statement}
        try:
            payload = post_sdm_json(
                self._endpoint,
                self._sql_path,
                _SUBMIT_STAGE,
                headers=headers,
                timeout=timeout,
                body=body,
            )
        except SdmApiError as error:
            if error.status in (401, 403):
                raise SdmExecutionFailed(
                    _SQL_SUBMIT_REFUSED,
                    f"the SQL service rejected the request credential (HTTP {error.status})",
                ) from None
            raise SdmExecutionFailed(
                _SQL_SUBMIT_UNREACHABLE,
                f"the SQL service request failed (HTTP {error.status})",
            ) from None
        if not isinstance(payload, dict):
            raise SdmExecutionFailed(_SQL_RESULT_COLUMNS, "the SQL service response is not a JSON object")
        return payload


def projection_columns(plan: LogicalPlan | None) -> tuple[str, ...] | None:
    """The output column names the frozen plan's projection declares, or ``None``.

    ``None`` means the names cannot be proven from the statement alone (no
    frozen plan, or a projection without a derivable name), so no column
    check is applied.
    """
    import sqlglot

    if plan is None:
        return None
    try:
        tree = sqlglot.parse_one(plan.normalized_statement, read=_CALLER_DIALECT)
    except Exception:  # noqa: BLE001 — an unreadable plan is refused elsewhere
        return None
    projections = getattr(tree, "expressions", None)
    if not projections:
        return None
    names: list[str] = []
    for projection in projections:
        name = projection.alias_or_name
        if not name:
            return None
        names.append(name)
    return tuple(names)


def _statement_limit(logical: LogicalPlan | None) -> int | None:
    """The statement's own top-level ``LIMIT`` as a literal, or ``None``.

    The boundary rules need to know whether the approved statement could
    truncate on its own. A ``LIMIT`` that is not a plain positive integer
    literal (parameters are frozen as literals, so this should not happen)
    refuses the execution — its truncation point cannot be proven.
    """
    import sqlglot
    from sqlglot import exp

    if logical is None:
        return None
    try:
        tree = sqlglot.parse_one(logical.normalized_statement, read=_CALLER_DIALECT)
    except Exception as exc:  # noqa: BLE001 — an unreadable plan is refused elsewhere
        raise SdmExecutionRefused(
            "backend-plan-unreadable", f"the approved plan does not re-parse: {_brief(exc)}"
        ) from exc
    limit = tree.find(exp.Limit)
    if limit is None:
        return None
    literal = limit.expression.this if isinstance(limit.expression, exp.Literal) else None
    if not isinstance(literal, str) or not literal.isdigit() or int(literal) < 1:
        raise SdmExecutionRefused("backend-plan-unreadable", "the plan's LIMIT is not a plain integer literal")
    return int(literal)


def _verified_envelope(
    payload: Mapping[str, Any],
    *,
    plan_max_rows: int,
    expected_columns: tuple[str, ...] | None = None,
    approved_types: Mapping[str, str],
    statement_limit: int | None,
) -> tuple[list[str], dict[str, str], list[dict[str, Any]]]:
    """Verify the real SQL API's envelope; return only the native result facts.

    The response carries ordered ``columns``, array-form ``rows`` and a
    ``row_count``; it has no ``columnTypes`` (types are cited from the
    approval-frozen manifest where declared — derived columns of the approved
    statement deliver no claimed type and nothing is fabricated), no
    ``hasMore`` and no participant echo (drift is gated by the pre-submission
    live-protocol check). The boundary is fail-closed: ``row_count`` landing
    exactly on the service's hard cap, the plan's delivery ceiling or the
    statement's own LIMIT cannot prove completeness and refuses the whole
    query. More rows than the plan ceiling pass through here — the executor
    caps them and marks the result truncated.
    """
    columns = payload.get("columns")
    if (
        not isinstance(columns, list)
        or not columns
        or any(not isinstance(column, str) or not column.strip() for column in columns)
        or len(set(columns)) != len(columns)
    ):
        raise SdmExecutionFailed(_SQL_RESULT_COLUMNS, "the SQL result carries no usable ordered columns")
    row_count = payload.get("row_count")
    if not isinstance(row_count, int) or isinstance(row_count, bool) or row_count < 0:
        raise SdmExecutionFailed(_SQL_RESULT_ROWS, "the SQL result carries no row count")
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        raise SdmExecutionFailed(_SQL_RESULT_ROWS, "the SQL result carries no row array")
    rows: list[dict[str, Any]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) != len(columns):
            raise SdmExecutionFailed(_SQL_RESULT_ROWS, "the SQL result rows do not match the declared columns")
        rows.append(dict(zip(columns, raw_row, strict=True)))
    if row_count != len(rows):
        raise SdmExecutionFailed(_SQL_RESULT_ROWS, "the SQL result's row count disagrees with its rows")
    types: dict[str, str] = {}
    for column in columns:
        declared = approved_types.get(column)
        if isinstance(declared, str) and declared.strip():
            types[column] = declared
    if row_count in (SERVICE_ROW_CAP, plan_max_rows) or (statement_limit is not None and statement_limit == row_count):
        raise SdmExecutionFailed(
            _SQL_RESULT_END,
            "the SQL result's boundary cannot distinguish truncation from completeness",
        )
    if expected_columns is not None and list(columns) != list(expected_columns):
        raise SdmExecutionFailed(_SQL_RESULT_COLUMNS, "the SQL result's columns are not the plan's projection")
    return list(columns), types, rows


class SdmPushdownEngine:
    """The EP11.2 backend that submits one approved plan whole to the SQL service."""

    def __init__(self, *, client: SdmSqlClient, compiler: SdmSqlCompiler | None = None) -> None:
        """Bind the SQL client and the target compiler the deployment provides."""
        self._client = client
        self._compiler = compiler or SdmSqlCompiler()

    def prepare(self, plan: LogicalPlan) -> CompiledTarget:
        """Compile the frozen plan into the pushdown target; zero business reads."""
        return self._compiler.prepare(plan)

    async def execute(self, target: CompiledTarget, context: BackendExecutionContext) -> BackendResult:
        """Submit the verified target once and return the verified result facts.

        Zero page reads and zero in-process compute: the service computes over
        the bound contracts, and this execution's resources are one HTTP
        request. The submission is the real API's single ``sql`` body; the
        verified rows pass through whole (the executor caps them at the
        plan's ceiling and marks truncation from the row evidence), and the
        remaining request deadline bounds the wait.
        """
        statement = await asyncio.to_thread(self._compiler.render_submission, target, context.specs)
        statement_limit = _statement_limit(context.plan.logical)
        remaining = context.deadline - time.monotonic()
        if remaining <= 0:
            raise SdmExecutionFailed("timeout", "the execution deadline passed before the SQL submission")
        payload = await asyncio.to_thread(
            self._client.submit,
            statement,
            timeout=min(self._client.timeout, remaining),
        )
        columns, column_types, rows = _verified_envelope(
            payload,
            plan_max_rows=context.plan.max_rows,
            expected_columns=projection_columns(context.plan.logical),
            approved_types=context.plan.approved_column_types,
            statement_limit=statement_limit,
        )
        return BackendResult(columns=columns, column_types=column_types, rows=rows)

    async def aclose(self) -> None:
        """Release this execution's resources; the request left nothing open."""
        return None
