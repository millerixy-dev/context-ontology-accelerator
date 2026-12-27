# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Request-scoped query executor over SDM rowsets (VS-SDM-04, EP4).

Implements the native :class:`~coa_serve.clients.base.QueryExecutor` protocol
against the self-hosted SDM assembly: the approved outer SQL runs in a
request-level DataFusion session over the full, authorized rowsets the SDM
model APIs returned in pages — one model for a single-model plan, one
participant rowset per model for a federated plan (EP6). The native method
signature, keyword arguments and :class:`~coa_serve.clients.base.QueryResult`
are unchanged — callers never gain an identity parameter.

Identity and authorization live in an immutable
:class:`TrustedQueryContext` the assembly injects at construction, one per
user request. The executor never reads identity from user SQL, tool
arguments or globals. Every execution re-approves the final plan through the
injected :class:`PlanPolicy` (correction and probe requests share the
request's budget), re-checks authorization per page and again before
delivery, and fails the whole query — never a partial success — on drift,
revocation, timeout, protocol breaks or resource overrun.

Error contract: :class:`SdmExecutionRefused` is raised before any business
read (zero SDM ``/query`` requests happened); :class:`SdmExecutionFailed`
aborts an in-flight read and releases the request's session and data. Both
carry a stable ``reason`` and a caller-safe message — no row values, no
credential values, no endpoint.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from coa_serve.clients.base import QueryResult

from sdm_connector.envelope import PAGE_END_SEMANTICS
from sdm_connector.registry import ConnectorBinding

if TYPE_CHECKING:
    from sdm_connector.execution_backend import CompiledTarget, ExecutionBackend, LogicalPlan

MAX_TIMEOUT_SECONDS = 300
DEFAULT_MAX_FULL_ROWS = 50_000

_AGGREGATE_FUNCTIONS = {"count", "sum", "avg", "min", "max"}
_SCALAR_FUNCTIONS = {
    "cast",
    "upper",
    "lower",
    "coalesce",
    "abs",
    "length",
    "substring",
    "trim",
    "round",
    "concat",
    "nullif",
}

QUERY_PAGE_END_SEMANTICS = PAGE_END_SEMANTICS


class SdmExecutionRefused(RuntimeError):
    """The final plan was refused before any business read happened.

    ``reason`` is a stable machine code; ``message`` is caller-safe prose that
    names the refused fact, never row values, credentials or the endpoint.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Carry the stable refusal reason and the caller-safe message."""
        super().__init__(message)
        self.reason = reason
        self.message = message


class SdmExecutionFailed(RuntimeError):
    """An in-flight execution failed and the whole query is lost.

    Raised for version drift, page protocol breaks, type anomalies, timeouts,
    revocation and resource overrun. Partial success is never returned: the
    caller receives this error instead of rows.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Carry the stable failure reason and the caller-safe message."""
        super().__init__(message)
        self.reason = reason
        self.message = message


class ExecutorUnavailable(RuntimeError):
    """The executor was closed and can no longer serve queries."""


@dataclass
class RequestBudget:
    """The wall-clock and read budget one user request shares across executions.

    Correction and probe executions of the same user request spend the same
    budget: the deadline is fixed at request start and the cumulative SDM row
    counter only grows. Neither is renewable.
    """

    wall_clock_seconds: float
    max_total_rows: int = 200_000
    started_at: float = field(default_factory=time.monotonic)
    rows_read: int = 0
    pages_read: int = 0

    def remaining_seconds(self) -> float:
        """Seconds left before the request deadline passes."""
        return self.wall_clock_seconds - (time.monotonic() - self.started_at)

    def record_read(self, rows: int) -> None:
        """Count one delivered page; refuse the request once rows run out."""
        self.pages_read += 1
        self.rows_read += rows
        if self.rows_read > self.max_total_rows:
            raise SdmExecutionFailed("budget-exhausted", "the request's cumulative SDM read budget is exhausted")


PROOF_PATH_COMPUTATION = "sql-computation"
PROOF_PATH_DETAIL = "detail-fetch"


@dataclass(frozen=True)
class ModelScopeProof:
    """One participant's scope qualification across execution paths (EP8.4).

    Issued by the resolver from the request's evidence and carried by the
    request context. A computation permission (running the approved SQL over
    the registered rowsets) never implies permission to download detail rows:
    the detail-fetch path additionally requires the participant's grant to
    allow it.
    """

    model_code: str
    allowed_columns: frozenset[str]
    subject_version: str
    credential_version: str
    row_policy_ref: str
    detail_fetch_allowed: bool


def execution_path(tree: Any) -> str:
    """Which path the parsed statement runs: in-engine computation or detail fetch.

    Statements with aggregates, grouping or having compute over the registered
    rowsets; every other statement delivers rows drawn from the source.
    """
    from sqlglot import exp

    if tree.find(exp.AggFunc) is not None or tree.find(exp.Group) is not None or tree.find(exp.Having) is not None:
        return PROOF_PATH_COMPUTATION
    return PROOF_PATH_DETAIL


def verify_scope_path(proofs: Mapping[str, ModelScopeProof], model_code: str, path: str) -> None:
    """One participant must qualify for the executed path (EP8.4).

    Contexts assembled without scope proofs keep the column-level checks only;
    the serve always issues proofs. The detail-fetch path refuses unless the
    participant's own evidence grants detail reads — a computation permission
    is not one, and another model's permission says nothing about this model.
    """
    if not proofs:
        return
    proof = proofs.get(model_code)
    if proof is None:
        raise SdmExecutionRefused(
            "scope-path-unproven",
            f"model {model_code!r} carries no scope proof for the executed path",
        )
    if path == PROOF_PATH_DETAIL and not proof.detail_fetch_allowed:
        raise SdmExecutionRefused(
            "detail-fetch-unproven",
            f"model {model_code!r} grants SQL computation only; its detail rows may not be fetched",
        )


@dataclass(frozen=True)
class TrustedQueryContext:
    """The verified, immutable authorization context one user request runs under.

    The assembly resolves every member from the authenticated principal, the
    source record and the deployment's credential store — never from request
    payload. ``authorized_columns`` is the subject grant intersected with the
    approval projection — the widest set a plan may reference;
    ``credential_scope_columns`` is what the source-side query credential can
    actually return. Both come from independent scope evidence (EP8.1), and
    the resolver proves ``credential_scope_columns ⊆ authorized_columns``
    before the request runs: the credential cannot reach beyond the grant, so
    fetched rows are already limited to the authorized columns and no
    post-filtering of wider data happens. Every referenced column must sit
    inside BOTH scopes (EP8.2).
    """

    subject: str
    namespace_id: str
    source_id: str
    authorized_columns: frozenset[str]
    credential_scope_columns: frozenset[str]
    query_bearer: str
    snapshot_basis: str
    authorization_probe: Callable[[], None]
    budget: RequestBudget
    scope_proofs: Mapping[str, ModelScopeProof] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelReadSpec:
    """One participant model's read instructions inside an approved plan (EP6).

    A single-model plan derives exactly one spec from its own fields; a
    federated plan carries one per participant. The executor reads every
    participant's rowset page by page under its own approved order, then
    registers each logical relation exactly once before running the plan's
    final statement.
    """

    relation: str
    model_code: str
    published_version: str
    checksum: str
    query_path: str
    sort: str
    order_keys: tuple[str, ...]
    page_size: int
    snapshot_basis: str
    referenced_columns: frozenset[str]
    declared_columns: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ApprovedPlan:
    """The immutable execution plan an approval produced, checked before reads.

    ``statement`` is the exact text the engine runs: parameters bound, the
    catalog-qualified table rewritten to the bare logical name the DataFusion
    session registers, and the whole thing rendered in the engine dialect.
    ``order_keys`` is the approved composite total order — the verified key
    the binding recorded, never the Hub declaration alone. ``participants``
    lists the per-model read specs of a federated plan (EP6); a single-model
    plan leaves it empty and :meth:`read_specs` derives the one spec.
    ``logical`` is the EP11.1 frozen caller-side plan (EP11) when the policy
    supports it; plans without one keep the existing single-backend path.
    """

    statement: str
    relation: str
    model_code: str
    published_version: str
    checksum: str
    query_path: str
    sort: str
    order_keys: tuple[str, ...]
    page_size: int
    snapshot_basis: str
    referenced_columns: frozenset[str]
    max_rows: int
    declared_columns: tuple[tuple[str, str], ...] = ()
    participants: tuple[ModelReadSpec, ...] = ()
    logical: LogicalPlan | None = None

    def read_specs(self) -> tuple[ModelReadSpec, ...]:
        """One read spec per participating model, primary first."""
        if self.participants:
            return self.participants
        return (
            ModelReadSpec(
                relation=self.relation,
                model_code=self.model_code,
                published_version=self.published_version,
                checksum=self.checksum,
                query_path=self.query_path,
                sort=self.sort,
                order_keys=self.order_keys,
                page_size=self.page_size,
                snapshot_basis=self.snapshot_basis,
                referenced_columns=self.referenced_columns,
                declared_columns=self.declared_columns,
            ),
        )


@runtime_checkable
class PlanPolicy(Protocol):
    """The internal plan-check strategy an executor delegates approval to."""

    def approve(
        self,
        statement: str,
        params: Mapping[str, Any] | None,
        max_rows: int,
        context: TrustedQueryContext,
    ) -> ApprovedPlan:
        """Approve the final plan, or raise :class:`SdmExecutionRefused`."""
        ...

    def declared_columns(self) -> list[tuple[str, str]]:
        """The published (name, data-type) pairs, in manifest ordinal order."""
        ...


class SingleModelPolicy:
    """Default plan policy: exactly one logical model, no external access.

    Built by the assembly from the deployment's trusted binding, the discovery
    manifest entry, the recorded binding candidate and a live api-protocol
    reader. Approval first binds the request to the approval chain — the
    candidate must cite this manifest entry's discovery snapshot, carry the
    approved composite key inside the published contract, and be the ACTIVE
    release the activation reader reports — then parses the caller SQL (the
    native generator speaks Trino), binds parameters, renders the engine
    dialect and re-audits the transformed plan. EP6 (federated plans) widens
    access by replacing this policy; the executor never learns whether
    federation is enabled.
    """

    def __init__(
        self,
        *,
        binding: ConnectorBinding,
        manifest_entry: Mapping[str, Any],
        protocol_reader: Callable[[], Any],
        binding_candidate: Mapping[str, Any] | None,
        activation_reader: Callable[[], str | None],
    ) -> None:
        """Bind the trusted binding, the manifest entry, the approval and the active-release read."""
        self._binding = binding
        self._manifest = manifest_entry
        self._protocol_reader = protocol_reader
        self._candidate = binding_candidate
        self._activation_reader = activation_reader

    def approve(
        self,
        statement: str,
        params: Mapping[str, Any] | None,
        max_rows: int,
        context: TrustedQueryContext,
    ) -> ApprovedPlan:
        """Verify approval, identity, scope and the transformed plan, then freeze the plan.

        Raises:
            SdmExecutionRefused: approval, identity, scope, protocol, statement
                or transform checks failed. Zero business reads have happened.
        """
        self._check_approval()
        self._check_scope(context)
        approved = self._check_live_protocol()
        order_keys = self._order_keys(context)
        tree, columns = self._parse_and_audit(statement, params, context)
        verify_scope_path(context.scope_proofs, str(self._manifest["code"]), execution_path(tree))
        # EP11.1 — the caller-side plan is frozen before engine-dialect rendering.
        from sdm_connector.execution_backend import freeze_logical_plan

        logical = freeze_logical_plan(
            tree=tree,
            params=params,
            column_map={str(self._manifest["table"]): columns},
            approval={str(self._manifest["code"]): self._candidate or {}},
        )
        final_statement, final_columns = self._finalize(tree, columns)
        return ApprovedPlan(
            statement=final_statement,
            relation=str(self._manifest["table"]),
            model_code=str(self._manifest["code"]),
            published_version=str(self._manifest["publishedVersion"]),
            checksum=str(self._manifest.get("checksum", "")),
            query_path=str(approved["queryPath"]),
            sort=",".join(f"{column}:asc" for column in order_keys),
            order_keys=order_keys,
            page_size=int(approved["maxPageSize"]),
            snapshot_basis=context.snapshot_basis,
            referenced_columns=final_columns,
            max_rows=max_rows,
            declared_columns=tuple(self.declared_columns()),
            logical=logical,
        )

    def verify_activation(self, context: TrustedQueryContext) -> tuple[dict[str, Any], tuple[str, ...]]:
        """The per-model activation a federated plan checks before any read.

        Federation entry point (EP6): the approval chain, the approved query
        declaration the live protocol must still match, and the approved order
        keys of ONE participant. The caller-side statement checks stay with
        the federated policy; the default :meth:`approve` keeps its own check
        order for the single-model path. The returned declaration is the
        approved one — the federated plan cites it, never the live document.
        """
        self._check_approval()
        approved = self._check_live_protocol()
        order_keys = self._order_keys(context)
        return approved, order_keys

    def _check_approval(self) -> None:
        """The recorded binding candidate must cite this exact contract, actively.

        A missing candidate, a cross-domain or cross-source record, a version
        drift, a missing or stale discovery-snapshot reference, a key outside
        the published contract, or a release that is not the currently active
        one all refuse before any business read.
        """
        candidate = self._candidate
        if not candidate:
            raise SdmExecutionRefused(
                "no-approved-binding",
                "no approved binding candidate references this model's discovery snapshot",
            )
        for key in ("namespaceId", "sourceId", "code"):
            if str(candidate.get(key, "")) != str(self._manifest.get(key, "")):
                raise SdmExecutionRefused(
                    "approval-source-mismatch",
                    f"the recorded binding candidate and the discovery manifest disagree on {key}",
                )
        if str(candidate.get("modelVersion", "")) != str(self._manifest["publishedVersion"]):
            raise SdmExecutionRefused(
                "approval-version-mismatch",
                "the recorded binding candidate was verified against a different model version",
            )
        digest = str(self._manifest.get("contractDigest", ""))
        if not digest or not str(candidate.get("discoveryDigest", "")):
            raise SdmExecutionRefused(
                "missing-approval-reference",
                "the approval chain does not cite an immutable discovery snapshot",
            )
        if str(candidate["discoveryDigest"]) != digest:
            raise SdmExecutionRefused(
                "approval-reference-drift",
                "the recorded approval cites a different discovery snapshot; rescan and re-review",
            )
        key_columns = tuple(str(column) for column in candidate.get("primaryKey") or ())
        if not key_columns:
            raise SdmExecutionRefused(
                "no-approved-order-key",
                "the recorded binding candidate carries no approved key columns",
            )
        public = self._public_columns()
        if any(column not in public for column in key_columns):
            raise SdmExecutionRefused(
                "approval-key-out-of-contract",
                "the approved key reaches columns outside the published contract",
            )
        active = self._read_active_release()
        if active != str(candidate.get("release", "")):
            raise SdmExecutionRefused(
                "not-activated",
                "the approved candidate release is not the deployment's active release",
            )

    def _read_active_release(self) -> str | None:
        """The deployment's current active release, as the assembly reports it."""
        try:
            return self._activation_reader()
        except SdmExecutionRefused:
            raise
        except Exception as exc:  # noqa: BLE001 — any read failure is a refusal
            raise SdmExecutionRefused(
                "activation-unreadable", f"the active release could not be read: {_brief(exc)}"
            ) from exc

    def _check_scope(self, context: TrustedQueryContext) -> None:
        """The context's subject, source, grant and credential must line up."""
        if context.namespace_id not in self._binding.namespaces:
            raise SdmExecutionRefused(
                "namespace-not-listed", "the trusted binding does not list the request's namespace"
            )
        if not context.authorized_columns:
            raise SdmExecutionRefused("no-authorized-columns", "the request grants no columns to read")
        public = self._public_columns()
        if not context.credential_scope_columns <= public:
            raise SdmExecutionRefused(
                "credential-scope-out-of-contract",
                "the query credential reaches columns outside the published contract",
            )
        if not context.credential_scope_columns <= context.authorized_columns:
            raise SdmExecutionRefused(
                "credential-cannot-enforce-scope",
                "the query credential reaches columns beyond the caller's grant; the source cannot restrict "
                "returned rows to the authorized columns before delivery",
            )
        if not context.snapshot_basis:
            raise SdmExecutionRefused(
                "no-snapshot-basis",
                "no snapshot basis was declared; a multi-page full rowset needs a fixed batch, "
                "a repeatable snapshot or a proven read-only window",
            )

    def _check_live_protocol(self) -> dict[str, Any]:
        """The approved declaration must survive the live api-protocol read.

        The approved declaration comes from the discovery snapshot the
        approval chain cites — it is validated locally first, so a manifest
        without one refuses before any request is sent. The live document is
        then checked for the same identity discovery enforced, compared field
        by field against the approved declaration — a same-version path,
        pagination, page-end or sort change refuses before any value is
        interpreted and before any page is read — and only then re-checked for
        the usable read surface. The approved declaration — never the live
        one — is what the plan cites.
        """
        approved = self._approved_declaration()
        try:
            protocol = self._protocol_reader()
        except SdmExecutionRefused:
            raise
        except Exception as exc:  # noqa: BLE001 — any read failure is a refusal
            raise SdmExecutionRefused(
                "protocol-unreadable", f"the live api-protocol could not be read: {_brief(exc)}"
            ) from exc
        if not isinstance(protocol, dict):
            raise SdmExecutionRefused("protocol-unreadable", "the live api-protocol is not a JSON object")
        for key, expected in (
            ("viewId", self._manifest.get("viewId", self._manifest["code"])),
            ("code", self._manifest["code"]),
            ("publishedVersion", self._manifest["publishedVersion"]),
            ("checksum", self._manifest.get("checksum", "")),
        ):
            if str(protocol.get(key, "")) != str(expected):
                raise SdmExecutionRefused(
                    "protocol-version-mismatch",
                    f"the live api-protocol's {key} does not match the discovered manifest entry",
                )
        if str(protocol.get("status", "")) != "PUBLISHED":
            raise SdmExecutionRefused("protocol-not-published", "the live api-protocol is not in PUBLISHED status")
        api_protocol = protocol.get("apiProtocol")
        if not isinstance(api_protocol, dict):
            raise SdmExecutionRefused("protocol-incomplete", "the live api-protocol carries no apiProtocol block")
        self._compare_declarations(api_protocol, approved)
        query_path = api_protocol.get("queryPath")
        if not isinstance(query_path, str) or not query_path.startswith("/"):
            raise SdmExecutionRefused("protocol-incomplete", "the live api-protocol's queryPath is not a path")
        if api_protocol.get("sortRequired") is not True:
            raise SdmExecutionRefused("protocol-incomplete", "the live api-protocol does not require a sort key")
        if api_protocol.get("pageEndSemantics") != QUERY_PAGE_END_SEMANTICS:
            raise SdmExecutionRefused(
                "protocol-incomplete", f"the live api-protocol's page-end semantics is not '{QUERY_PAGE_END_SEMANTICS}'"
            )
        max_page_size = api_protocol.get("maxPageSize")
        if not isinstance(max_page_size, int) or isinstance(max_page_size, bool) or not 1 <= max_page_size <= 1000:
            raise SdmExecutionRefused("protocol-incomplete", "the live api-protocol's maxPageSize is not a page size")
        return approved

    def _approved_declaration(self) -> dict[str, Any]:
        """The approved query declaration recorded in the discovery snapshot.

        Raises:
            SdmExecutionRefused: the manifest entry carries no query
                declaration, or the declaration is not a usable approved read
                surface. The policy never guesses an address from the live
                service.
        """
        approved = self._manifest.get("queryProtocol")
        if not isinstance(approved, dict) or not isinstance(approved.get("queryPath"), str):
            raise SdmExecutionRefused(
                "missing-approved-query-path",
                "the discovery snapshot carries no approved query declaration; rescan and re-review the binding",
            )
        query_path = approved["queryPath"]
        if not query_path.startswith("/") or "?" in query_path or "#" in query_path:
            raise SdmExecutionRefused(
                "missing-approved-query-path",
                "the approved query declaration carries no usable query path",
            )
        max_page_size = approved.get("maxPageSize")
        if not isinstance(max_page_size, int) or isinstance(max_page_size, bool) or not 1 <= max_page_size <= 1000:
            raise SdmExecutionRefused(
                "missing-approved-page-size", "the approved query declaration carries no page ceiling"
            )
        if not str(approved.get("pageEndSemantics") or "").strip():
            raise SdmExecutionRefused(
                "missing-approved-page-end", "the approved query declaration carries no page-end semantics"
            )
        return approved

    def _compare_declarations(self, live: Mapping[str, Any], approved: Mapping[str, Any]) -> None:
        """Refuse any same-version change between the live and approved declarations."""
        import json

        for key in sorted(set(live) | set(approved)):
            left = json.dumps(live.get(key), ensure_ascii=False, sort_keys=True)
            right = json.dumps(approved.get(key), ensure_ascii=False, sort_keys=True)
            if left != right:
                raise SdmExecutionRefused(
                    "protocol-declaration-drift",
                    f"the live query declaration changed '{key}' at the same published version; "
                    "the approved snapshot stays authoritative",
                )

    def _parse_and_audit(
        self,
        statement: str,
        params: Mapping[str, Any] | None,
        context: TrustedQueryContext,
    ) -> tuple[Any, frozenset[str]]:
        """Parse, bind parameters and audit the caller-side plan.

        Returns the mutated tree (parameters bound, table rewritten to the
        bare logical name) together with the referenced column set.
        """
        import sqlglot
        from sqlglot import exp

        if not statement or not statement.strip():
            raise SdmExecutionRefused("unparseable", "the statement is empty")
        try:
            statements = sqlglot.parse(statement.strip(), read="trino")
        except Exception as exc:  # noqa: BLE001 — any parse failure is a refusal
            raise SdmExecutionRefused("unparseable", f"the statement is not readable Trino: {_brief(exc)}") from exc
        if len(statements) != 1:
            raise SdmExecutionRefused("multi-statement", "exactly one statement is allowed")
        tree = statements[0]
        if not isinstance(tree, exp.Select):
            raise SdmExecutionRefused("not-a-select", "only a single SELECT is allowed")
        if tree.find(exp.With) is not None or tree.args.get("with"):
            raise SdmExecutionRefused(
                "unsupported-construct", "common table expressions are not in the approved subset"
            )
        subqueries = [s for s in tree.find_all(exp.Subquery)]
        if subqueries:
            raise SdmExecutionRefused("unsupported-construct", "subqueries are not in the approved subset")
        self._check_functions(tree)
        self._check_tables(tree)
        self._bind_params(tree, params)
        columns = self._check_columns(tree, context)
        return tree, columns

    def _check_functions(self, tree: Any) -> None:
        """Only the approved aggregate and scalar functions may appear."""
        _check_allowed_functions(tree)

    def _check_tables(self, tree: Any) -> str:
        """Exactly the bound logical table may be referenced, nothing else."""
        from sqlglot import exp

        logical = str(self._manifest["table"])
        database = self._binding.database
        tables = list(tree.find_all(exp.Table))
        if len(tables) != 1:
            raise SdmExecutionRefused("relation-scope", "exactly one table may be referenced")
        table = tables[0]
        if table.name.lower() != logical.lower() or (table.db or "").lower() != database.lower():
            raise SdmExecutionRefused(
                "relation-scope",
                f"only '{database}.{logical}' is approved for this execution",
            )
        table.set("db", None)
        table.set("catalog", None)
        return logical

    def _bind_params(self, tree: Any, params: Mapping[str, Any] | None) -> None:
        """Bind named placeholders to typed literals from ``params``."""
        _bind_placeholders(tree, params)

    def _check_columns(self, tree: Any, context: TrustedQueryContext) -> frozenset[str]:
        """Every referenced column must be inside the caller's grant."""
        from sqlglot import exp

        authorized = context.authorized_columns
        output_aliases = {alias.alias for alias in tree.find_all(exp.Alias)}
        # A star inside an aggregate (COUNT(*)) contributes a count, not column
        # values — only a bare star reads the whole published contract.
        star = next(
            (candidate for candidate in tree.find_all(exp.Star) if candidate.find_ancestor(exp.AggFunc) is None),
            None,
        )
        referenced: set[str] = set()
        for column in tree.find_all(exp.Column):
            name = column.name
            if name in output_aliases and column.find_ancestor(exp.Order) is not None:
                continue  # an ORDER BY reference to the statement's own output alias
            if name not in authorized:
                raise SdmExecutionRefused("column-not-authorized", f"column '{name}' is not in the caller's grant")
            if name not in context.credential_scope_columns:
                raise SdmExecutionRefused(
                    "column-outside-credential-scope",
                    f"column '{name}' is outside the query credential's scope; the source cannot return it",
                )
            referenced.add(name)
        if star is not None:
            if not (authorized == context.credential_scope_columns == self._public_columns()):
                raise SdmExecutionRefused(
                    "star-not-authorized",
                    "'*' needs the caller's grant to cover the whole published contract",
                )
            referenced |= self._public_columns()
        if not referenced:
            raise SdmExecutionRefused("no-columns", "the statement references no readable column")
        return frozenset(referenced)

    def _finalize(self, tree: Any, columns: frozenset[str]) -> tuple[str, frozenset[str]]:
        """Render the engine dialect and audit the transformed plan.

        The transformed plan must keep exactly the same access scope: one bare
        logical table and the same referenced columns. Any drift refuses
        before the first business read.
        """
        import sqlglot
        from sqlglot import exp

        final_statement = tree.sql(dialect="postgres")
        try:
            final_tree = sqlglot.parse_one(final_statement, read="postgres")
        except Exception as exc:  # noqa: BLE001 — the final text must re-parse
            raise SdmExecutionRefused(
                "plan-transform-broke", f"the engine-dialect plan does not re-parse: {_brief(exc)}"
            ) from exc
        tables = list(final_tree.find_all(exp.Table))
        if len(tables) != 1 or tables[0].name.lower() != str(self._manifest["table"]).lower() or tables[0].db:
            raise SdmExecutionRefused(
                "plan-transform-broke", "the transformed plan no longer names the single logical table"
            )
        final_columns = frozenset(column.name for column in final_tree.find_all(exp.Column))
        output_aliases = {alias.alias for alias in final_tree.find_all(exp.Alias)}
        for column in final_tree.find_all(exp.Column):
            if column.name in output_aliases and column.find_ancestor(exp.Order) is not None:
                final_columns = frozenset(final_columns - {column.name})
        if final_columns != columns:
            raise SdmExecutionRefused("plan-transform-broke", "the transformed plan changed the referenced column set")
        self._check_functions(final_tree)
        return final_statement, columns

    def _order_keys(self, context: TrustedQueryContext) -> tuple[str, ...]:
        """The approved composite key backs the verified total order for paging.

        The order is the recorded candidate's approved key — never the Hub
        declaration alone — and every key column must sit inside the query
        credential's scope, or the page order cannot be verified for this
        request. The caller's grant is covered transitively: the scope check
        already refuses a credential reaching beyond the grant, so any key
        inside the scope is inside the grant.
        """
        order_keys = tuple(str(column) for column in (self._candidate or {}).get("primaryKey") or ())
        if not order_keys:
            raise SdmExecutionRefused(
                "no-approved-order-key",
                "the approval records no key columns; a stable total order cannot be established",
            )
        outside_scope = [column for column in order_keys if column not in context.credential_scope_columns]
        if outside_scope:
            raise SdmExecutionRefused(
                "order-key-out-of-scope",
                "the approved key is outside the query credential's scope; the page order cannot be verified",
            )
        return order_keys

    def _public_columns(self) -> frozenset[str]:
        """The manifest's public column names."""
        return frozenset(str(column["name"]) for column in self._manifest.get("columns", []))

    def declared_columns(self) -> list[tuple[str, str]]:
        """The published (name, data-type) pairs, in manifest ordinal order."""
        columns = sorted(self._manifest.get("columns", []), key=lambda column: int(column["ordinal"]))
        return [(str(column["name"]), str(column["dataType"])) for column in columns]


class SdmQueryExecutor:
    """Execute approved SQL over the full authorized SDM rowsets.

    One instance serves one user request: the context, page-reader factory
    and session factory arrive at construction. Each :meth:`execute` call
    re-approves the plan, reads every participant's pages under the shared
    request budget, registers each logical relation once, runs the final
    statement in an exclusive DataFusion session and always closes that
    session — on success, failure and cancellation alike.
    """

    def __init__(
        self,
        *,
        context: TrustedQueryContext,
        policy: PlanPolicy,
        page_reader_factory: Callable[[str], Any],
        session_factory: Callable[[], Any],
        health_reader: Callable[[], Any] | None = None,
        max_full_rows: int = DEFAULT_MAX_FULL_ROWS,
        backend_factory: Callable[[], ExecutionBackend] | None = None,
    ) -> None:
        """Bind the request's trusted context and the injected dependencies.

        ``backend_factory`` (EP11.2) builds the ExecutionBackend each
        execution delegates to; without it, or for plans the policy froze no
        logical plan for, the executor keeps its existing single-backend path.
        """
        self._context = context
        self._policy = policy
        self._page_reader_factory = page_reader_factory
        self._session_factory = session_factory
        self._health_reader = health_reader
        self._max_full_rows = max_full_rows
        self._backend_factory = backend_factory
        self._closed = False

    async def execute(
        self,
        sql: str,
        *,
        namespace: str,
        data_source_id: str,
        params: dict[str, Any] | None = None,
        max_rows: int = 1000,
        timeout_seconds: int = 10,
    ) -> QueryResult:
        """Execute authorized SQL against the request's approved model."""
        if self._closed:
            raise ExecutorUnavailable("this executor was closed")
        start = time.monotonic()
        if (
            not isinstance(timeout_seconds, int)
            or isinstance(timeout_seconds, bool)
            or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS
        ):
            raise ValueError(f"timeout_seconds must be 1-{MAX_TIMEOUT_SECONDS}, got {timeout_seconds}")
        if not isinstance(max_rows, int) or isinstance(max_rows, bool) or not 1 <= max_rows <= 100_000:
            raise ValueError(f"max_rows must be 1-100000, got {max_rows}")
        if namespace != self._context.namespace_id or data_source_id != self._context.source_id:
            raise SdmExecutionRefused(
                "identity-mismatch", "the request's namespace or source does not match the verified context"
            )
        deadline = self._deadline_for(timeout_seconds)
        plan = self._policy.approve(sql, params, max_rows, self._context)
        backend: Any = None
        try:
            if self._backend_factory is None or plan.logical is None:
                columns, column_types, result_rows = await self._run_legacy(plan, deadline)
            else:
                from sdm_connector.execution_backend import BackendExecutionContext

                backend = self._backend_factory()
                target = await asyncio.to_thread(backend.prepare, plan.logical)
                self._verify_target(plan.logical, target)
                await self._probe("before-first-read")
                result = await backend.execute(
                    target,
                    BackendExecutionContext(
                        plan=plan,
                        specs=plan.read_specs(),
                        reader=self._page_reader_factory(self._context.query_bearer),
                        budget=self._context.budget,
                        deadline=deadline,
                        max_full_rows=self._max_full_rows,
                        schema_scope=plan.referenced_columns,
                        probe=self._probe,
                    ),
                )
                columns, column_types, result_rows = result.columns, result.column_types, result.rows
            await self._probe("before-delivery")
            truncated = len(result_rows) > plan.max_rows
            capped = result_rows[: plan.max_rows]
            return QueryResult(
                rows=capped,
                columns=columns,
                row_count=len(capped),
                truncated=truncated,
                duration_ms=int((time.monotonic() - start) * 1000),
                engine="sdm",
                sql=plan.statement,
                column_types=column_types,
            )
        finally:
            if backend is not None:
                await backend.aclose()

    async def _run_legacy(
        self, plan: ApprovedPlan, deadline: float
    ) -> tuple[list[str], dict[str, str], list[dict[str, Any]]]:
        """The existing single-backend path: probe, read pages, run the session."""
        specs = plan.read_specs()
        await self._probe("before-first-read")
        rows_by_relation = await self._read_pages(specs, deadline)
        return await self._run_session(plan, specs, rows_by_relation, deadline)

    def _verify_target(self, logical: LogicalPlan, target: CompiledTarget) -> None:
        """EP11.2 — re-verify the backend's compiled target before any read.

        The target must stay inside the approved plan: a parsable statement in
        its declared dialect, no construct outside the approved subset, the
        approved functions, exactly the approved relations — and, canonically
        re-rendered, the same parameters, predicates, aggregates, joins, order
        and field semantics the frozen plan carries. Any divergence refuses
        before the backend executes anything.
        """
        import sqlglot
        from sqlglot import exp

        statement = getattr(target, "statement", None)
        dialect = getattr(target, "dialect", None)
        if not isinstance(statement, str) or not statement.strip() or not isinstance(dialect, str) or not dialect:
            raise SdmExecutionRefused("backend-target-invalid", "the backend returned no compiled target statement")
        try:
            tree = sqlglot.parse_one(statement, read=dialect)
        except Exception as exc:  # noqa: BLE001 — an unreadable target is a refusal
            raise SdmExecutionRefused(
                "backend-target-invalid", f"the backend target does not parse as {dialect}: {_brief(exc)}"
            ) from exc
        if tree.find(exp.With) is not None or tree.args.get("with"):
            raise SdmExecutionRefused(
                "backend-target-invalid", "common table expressions are not in the approved subset"
            )
        if list(tree.find_all(exp.Subquery)):
            raise SdmExecutionRefused("backend-target-invalid", "subqueries are not in the approved subset")
        _check_allowed_functions(tree)
        relations = {str(name).lower() for name in logical.column_map}
        tables = list(tree.find_all(exp.Table))
        if {node.name.lower() for node in tables} != relations or any(node.db for node in tables):
            raise SdmExecutionRefused(
                "backend-target-divergence", "the compiled target no longer names exactly the approved relations"
            )
        expected = sqlglot.parse_one(logical.normalized_statement, read="trino").sql(dialect=dialect)
        if tree.sql(dialect=dialect) != expected:
            raise SdmExecutionRefused(
                "backend-target-divergence",
                "the compiled target changed the plan's parameters, predicates, relations, fields or expression "
                "semantics",
            )

    async def health_check(self) -> dict[str, Any]:
        """Probe the live published protocol; returns a status dict, never raises."""
        if self._closed or self._health_reader is None:
            return {"ok": False, "reason": "closed" if self._closed else "health-unconfigured"}
        try:
            protocol = await asyncio.to_thread(self._health_reader)
        except Exception as exc:  # noqa: BLE001 — health is exception-safe
            return {"ok": False, "reason": _brief(exc)}
        return {
            "ok": True,
            "model": str(protocol.get("code", "")) if isinstance(protocol, dict) else "",
            "version": str(protocol.get("publishedVersion", "")) if isinstance(protocol, dict) else "",
        }

    async def close(self) -> None:
        """Release the executor; later executions report unavailability."""
        self._closed = True

    def _deadline_for(self, timeout_seconds: int) -> float:
        """The effective deadline: this execution's timeout or the request budget's."""
        remaining = self._context.budget.remaining_seconds()
        if remaining <= 0:
            raise SdmExecutionFailed("budget-exhausted", "the request's wall-clock budget is exhausted")
        return time.monotonic() + min(float(timeout_seconds), remaining)

    async def _probe(self, stage: str) -> None:
        """Re-check authorization; a probe failure aborts the whole query."""
        try:
            self._context.authorization_probe()
        except Exception as exc:  # noqa: BLE001 — any probe failure is a revocation
            raise SdmExecutionFailed("revoked", f"authorization failed at {stage}: {_brief(exc)}") from exc

    async def _read_pages(self, specs: tuple[ModelReadSpec, ...], deadline: float) -> dict[str, list[dict[str, Any]]]:
        """Read every participant's full authorized rowset page by page."""
        reader = self._page_reader_factory(self._context.query_bearer)
        return await read_all_pages(
            reader,
            specs,
            budget=self._context.budget,
            deadline=deadline,
            max_full_rows=self._max_full_rows,
            probe=self._probe,
        )

    async def _run_session(
        self,
        plan: ApprovedPlan,
        specs: tuple[ModelReadSpec, ...],
        rows_by_relation: dict[str, list[dict[str, Any]]],
        deadline: float,
    ) -> tuple[list[str], dict[str, str], list[dict[str, Any]]]:
        """Register each participant's rowset once and run the final plan."""
        return await register_and_run(
            session_factory=self._session_factory,
            specs=specs,
            rows_by_relation=rows_by_relation,
            statement=plan.statement,
            limit_rows=plan.max_rows + 1,
            deadline=deadline,
            schema_scope=plan.referenced_columns,
        )


async def read_all_pages(
    reader: Any,
    specs: tuple[ModelReadSpec, ...],
    *,
    budget: RequestBudget,
    deadline: float,
    max_full_rows: int,
    probe: Callable[[str], Awaitable[None]],
) -> dict[str, list[dict[str, Any]]]:
    """Read every participant's full authorized rowset page by page (EP11 shared path).

    One reader (one query credential) serves all participants. Every page
    re-checks its model's approved version, batch echo, page echo, column
    shape and the strictly ascending approved order tuple — rows that
    share a Hub value but differ in the next key column stay in place, on
    one page and across page boundaries alike. Any break fails the whole
    query. Page end follows the published ``page-returned-rows``
    semantics: a short page terminates a participant's read. The request
    budget is shared: a multi-model read spends exactly one budget.
    """
    collected: dict[str, list[dict[str, Any]]] = {}
    for spec in specs:
        collected[spec.relation] = await read_participant_pages(
            reader, spec, budget=budget, deadline=deadline, max_full_rows=max_full_rows, probe=probe
        )
    return collected


async def read_participant_pages(
    reader: Any,
    spec: ModelReadSpec,
    *,
    budget: RequestBudget,
    deadline: float,
    max_full_rows: int,
    probe: Callable[[str], Awaitable[None]],
) -> list[dict[str, Any]]:
    """One participant's paged read under its own approved total order."""
    collected: list[dict[str, Any]] = []
    row_keys: set[str] | None = None
    last_key: tuple[Any, ...] | None = None
    page = 1
    while True:
        _check_deadline(deadline)
        page_data = await asyncio.to_thread(
            reader.read_page,
            spec.query_path,
            page=page,
            page_size=spec.page_size,
            sort=spec.sort,
            batch=spec.snapshot_basis,
        )
        _check_deadline(deadline)
        if str(page_data.get("version", "")) != spec.published_version:
            raise SdmExecutionFailed(
                "version-drift",
                f"page {page} reports version '{page_data.get('version')}', not the approved one",
            )
        if str(page_data.get("batch", "")) != spec.snapshot_basis:
            raise SdmExecutionFailed("snapshot-basis-changed", f"page {page} did not echo the approved batch")
        page_echo = page_data.get("page")
        if page_echo is not None and page_echo != page:
            raise SdmExecutionFailed("query-page", f"page {page} was answered with page {page_echo}")
        rows = page_data["rows"]
        count = len(rows)
        if count > spec.page_size:
            raise SdmExecutionFailed("query-page", f"page {page} returned {count} rows over the page size")
        if rows:
            keys = set(rows[0])
            if row_keys is None:
                row_keys = keys
            elif keys != row_keys:
                raise SdmExecutionFailed("rowset-drift", f"page {page} changed the rowset's column shape")
            missing = spec.referenced_columns - keys
            if missing:
                raise SdmExecutionFailed(
                    "missing-columns", f"page {page} lacks approved columns: {', '.join(sorted(missing))}"
                )
            page_keys = [_order_tuple(row, spec.order_keys, page) for row in rows]
            try:
                if last_key is not None and page_keys[0] <= last_key:
                    raise SdmExecutionFailed(
                        "duplicate-page", f"page {page} repeats or reorders the approved order key"
                    )
                if any(later <= earlier for earlier, later in zip(page_keys, page_keys[1:], strict=False)):
                    raise SdmExecutionFailed("duplicate-page", f"page {page} is not in the approved order key order")
            except TypeError as exc:
                raise SdmExecutionFailed(
                    "order-key-type", f"page {page} carries order-key values that cannot be compared"
                ) from exc
            last_key = page_keys[-1]
        budget.record_read(count)
        if budget.rows_read > max_full_rows:
            raise SdmExecutionFailed(
                "resource-limit", f"the full rowset exceeds this executor's {max_full_rows}-row budget"
            )
        collected.extend(rows)
        await probe(f"between-pages-{page}")
        if count < spec.page_size:
            return collected
        page += 1


async def register_and_run(
    *,
    session_factory: Callable[[], Any],
    specs: tuple[ModelReadSpec, ...],
    rows_by_relation: dict[str, list[dict[str, Any]]],
    statement: str,
    limit_rows: int,
    deadline: float,
    schema_scope: frozenset[str],
) -> tuple[list[str], dict[str, str], list[dict[str, Any]]]:
    """Register each participant's rowset once and run the final plan (EP11 shared path).

    The session is exclusive to this execution and always closes — on
    success, failure and cancellation alike.
    """
    session = session_factory()
    try:
        for spec in specs:
            rows = rows_by_relation[spec.relation]
            row_keys = {key for row in rows for key in row} if rows else None
            await asyncio.to_thread(
                session.register, spec.relation, _schema_columns(spec, row_keys, schema_scope), rows
            )
        result = await asyncio.to_thread(session.execute, statement, limit_rows=limit_rows, deadline=deadline)
        return result.columns, result.column_types, result.rows
    finally:
        session.close()


def _schema_columns(spec: ModelReadSpec, row_keys: set[str] | None, scope: frozenset[str]) -> list[tuple[str, str]]:
    """The Arrow schema for one participant's registered relation.

    With rows, the schema is the model's manifest columns the rowset
    actually carries, in published ordinal order. Without rows (an empty
    rowset) the frozen plan's referenced columns keep the column structure:
    they are exactly what the engine still needs to compile, and they never
    reach beyond what the plan was approved to read.
    """
    if row_keys is None:
        return [(name, data_type) for name, data_type in spec.declared_columns if name in scope]
    return [(name, data_type) for name, data_type in spec.declared_columns if name in row_keys]


def _check_deadline(deadline: float) -> None:
    """Abort once the effective deadline has passed."""
    if time.monotonic() > deadline:
        raise SdmExecutionFailed("timeout", "the execution deadline passed before the query completed")


def _check_allowed_functions(tree: Any) -> None:
    """Only the approved aggregate and scalar functions may appear in the tree."""
    from sqlglot import exp

    allowed: list[type] = [
        function
        for name in (*_AGGREGATE_FUNCTIONS, *_SCALAR_FUNCTIONS)
        if (function := getattr(exp, name.capitalize(), None)) is not None
    ]
    allowed.append(exp.Case)  # CASE WHEN renders as a Func node in sqlglot
    for node in tree.walk():
        if isinstance(node, exp.Func) and not isinstance(node, tuple(allowed)):
            name = node.sql_name() if hasattr(node, "sql_name") else node.key
            raise SdmExecutionRefused("external-function", f"function '{name}' is not in the approved subset")


def _bind_placeholders(tree: Any, params: Mapping[str, Any] | None) -> None:
    """Bind named placeholders to typed literals from ``params``."""
    from sqlglot import exp

    placeholders = list(tree.find_all(exp.Placeholder))
    if not placeholders:
        if params:
            raise SdmExecutionRefused("param-unknown", "the statement takes no parameters but some were given")
        return
    if not params:
        raise SdmExecutionRefused("param-missing", "the statement carries placeholders but no parameters were given")
    for placeholder in placeholders:
        name = placeholder.name
        if name not in params:
            raise SdmExecutionRefused("param-missing", f"parameter '{name}' was not supplied")
        placeholder.replace(_literal_for(name, params[name]))


def _order_tuple(row: Mapping[str, Any], order_keys: tuple[str, ...], page: int) -> tuple[Any, ...]:
    """The comparable order tuple one row contributes, or a whole-query failure."""
    values: list[Any] = []
    for column in order_keys:
        if column not in row or row[column] is None:
            raise SdmExecutionFailed("order-key-null", f"page {page} carries a missing or null order key")
        values.append(row[column])
    return tuple(values)


def _literal_for(name: str, value: Any) -> Any:
    """A typed SQL literal for a bound parameter value."""
    from sqlglot import exp

    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(repr(value) if isinstance(value, float) else str(value))
    if isinstance(value, str):
        return exp.Literal.string(value)
    raise SdmExecutionRefused("param-type", f"parameter '{name}' carries an unsupported value type")


def _brief(exc: BaseException) -> str:
    """A short, single-line excerpt of an exception for client-safe messages."""
    return " ".join(str(exc).split())[:200]
