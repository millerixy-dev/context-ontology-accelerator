# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Federated plan policy for same-source multi-model JOIN plans (VS-SDM-06, EP6).

A decorator over the EP4 :class:`SingleModelPolicy`: a single-table statement
delegates to the wrapped policy unchanged, a multi-table statement is approved
as one federated plan. Before any business read, the policy verifies for every
participant the approval chain, the live api-protocol, the approved order keys
and the column grants, and validates the join structure — exactly one explicit
equi-join (INNER or LEFT) between exactly two distinct approved logical tables
of the same trusted source, backed by foreign-key evidence recorded in either
participant's approved binding candidate. Same-name columns never imply a
relation: without declared evidence the plan is refused.

The policy returns the same :class:`ApprovedPlan` the EP4 policy returns, with
one read spec per participant; the executor, the native strategy loop and the
MCP tool surface stay untouched. Any participant failure, revocation, drift or
overrun cancels the whole request — partial results are never delivered.

EP10.1 (VS-SDM-10): participants are resolved per plan. The policy is seeded
with the primary the dispatch verified and binds a companion only when the
statement names its table, so a model that is not ready blocks only the plans
that reference it — never the primary's single-table path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sdm_connector.execution_backend import freeze_logical_plan
from sdm_connector.query_executor import (
    ApprovedPlan,
    ModelReadSpec,
    SdmExecutionRefused,
    SingleModelPolicy,
    TrustedQueryContext,
    _bind_placeholders,
    _brief,
    _check_allowed_functions,
    execution_path,
    verify_scope_path,
)
from sdm_connector.registry import ConnectorBinding
from sdm_connector.scope_resolution import ModelScopeEvidence


@dataclass(frozen=True)
class FederatedParticipant:
    """One trusted model in a federated plan: its EP4 policy and published manifest."""

    code: str
    manifest_entry: Mapping[str, Any]
    policy: SingleModelPolicy


def _declared_foreign_keys(candidate_reader: Callable[[], Any]) -> tuple[Mapping[str, Any], ...]:
    """The foreign keys one participant's approved binding candidate declares.

    Read at approval time, before any business read. A candidate that cannot
    be read or that carries no usable foreignKeys list declares nothing.
    """
    try:
        candidate = candidate_reader()
    except SdmExecutionRefused:
        raise
    except Exception as exc:  # noqa: BLE001 — any read failure is a refusal
        raise SdmExecutionRefused(
            "approval-unreadable", f"the recorded binding candidate could not be read: {_brief(exc)}"
        ) from exc
    if not isinstance(candidate, Mapping):
        raise SdmExecutionRefused(
            "no-approved-binding", "no approved binding candidate references this model's discovery snapshot"
        )
    entries = candidate.get("foreignKeys")
    if not isinstance(entries, (list, tuple)):
        return ()
    return tuple(entry for entry in entries if isinstance(entry, Mapping))


class JoinValidator:
    """The join structure and approved-relation checks over EP3 evidence.

    Only one explicit equi-join between the two approved participants is
    allowed, with the ON pair declared as a foreign key on either side's
    recorded binding candidate. Nothing is inferred from column names.
    """

    def __init__(self, *, foreign_keys_of: Mapping[str, tuple[Mapping[str, Any], ...]]) -> None:
        """Bind the participants' declared foreign keys."""
        self._foreign_keys = foreign_keys_of

    def verify(self, tree: Any) -> tuple[str, str]:
        """Validate the join structure and return the two joined logical tables."""
        from sqlglot import exp

        table_nodes = list(tree.find_all(exp.Table))
        if len(table_nodes) != 2:
            raise SdmExecutionRefused(
                "unsupported-join-structure", "a federated plan references exactly two logical tables"
            )
        joins = list(tree.find_all(exp.Join))
        if len(joins) != 1:
            raise SdmExecutionRefused("unsupported-join-structure", "a federated plan allows exactly one explicit join")
        join = joins[0]
        side = (join.side or "").upper()
        kind = (join.kind or "").upper()
        if side == "":
            if kind not in ("", "INNER"):
                raise SdmExecutionRefused(
                    "unsupported-join-structure", "only explicit INNER or LEFT joins are approved"
                )
        elif side != "LEFT" or kind not in ("", "OUTER"):
            raise SdmExecutionRefused("unsupported-join-structure", "only explicit INNER or LEFT joins are approved")
        on = join.args.get("on")
        if not isinstance(on, exp.EQ):
            raise SdmExecutionRefused(
                "unsupported-join-structure", "the join condition must be a single column equality"
            )
        if not isinstance(on.this, exp.Column) or not isinstance(on.expression, exp.Column):
            raise SdmExecutionRefused("unsupported-join-structure", "the join condition must compare two columns")
        by_qualifier: dict[str, str] = {}
        for node in table_nodes:
            qualifier = (node.alias or node.name).lower()
            if qualifier in by_qualifier:
                raise SdmExecutionRefused(
                    "unsupported-join-structure", "each participant table must appear exactly once"
                )
            by_qualifier[qualifier] = node.name.lower()
        left_table = self._resolve_join_table(on.this, by_qualifier)
        right_table = self._resolve_join_table(on.expression, by_qualifier)
        if left_table == right_table:
            raise SdmExecutionRefused(
                "unsupported-join-structure", "the join condition must compare the two participants"
            )
        self.verify_relation(left_table, on.this.name, right_table, on.expression.name)
        return left_table, right_table

    def _resolve_join_table(self, column: Any, by_qualifier: Mapping[str, str]) -> str:
        """The logical table a qualified ON column belongs to."""
        qualifier = (column.table or "").lower()
        if not qualifier:
            raise SdmExecutionRefused("unsupported-join-structure", "join columns must name their table or alias")
        table = by_qualifier.get(qualifier)
        if table is None:
            raise SdmExecutionRefused(
                "relation-scope", f"join column qualifier '{column.table}' names no approved table"
            )
        return table

    def verify_relation(self, table_a: str, column_a: str, table_b: str, column_b: str) -> None:
        """The ON pair must be declared as a foreign key on either side."""
        a, b = table_a.lower(), table_b.lower()
        ca, cb = column_a.lower(), column_b.lower()
        for source, source_column, target, target_column in ((a, ca, b, cb), (b, cb, a, ca)):
            for entry in self._foreign_keys.get(source, ()):
                if (
                    str(entry.get("column", "")).lower() == source_column
                    and str(entry.get("refTable", "")).lower() == target
                    and str(entry.get("refColumn", "")).lower() == target_column
                ):
                    return
        raise SdmExecutionRefused(
            "unapproved-relation",
            "the join columns carry no approved foreign-key declaration on either side",
        )


class CompanionModel(Protocol):
    """The assembly-level facts of one companion model (EP10.1).

    Nothing here is a per-request fact: a readiness record, a scope and a
    proof are bound only when a plan names the model.
    """

    @property
    def code(self) -> str:
        """The model code."""
        ...

    @property
    def manifest_entry(self) -> Mapping[str, Any]:
        """The published manifest entry."""
        ...

    @property
    def protocol_reader(self) -> Callable[[], Any]:
        """The live api-protocol reader."""
        ...

    @property
    def activation_reader(self) -> Callable[[], str | None]:
        """The active release reader."""
        ...

    @property
    def candidate_reader(self) -> Callable[[], Any]:
        """The approved binding candidate reader."""
        ...


def approved_columns_of(record: Mapping[str, Any]) -> frozenset[str]:
    """The approval projection of one readiness record the dispatch verified."""
    return frozenset(str(column) for column in record["fingerprint"]["approvedColumns"])


class ParticipantResolver:
    """EP10.1/EP10.2 — binds the participants one plan actually references.

    Seeded with the primary participant the dispatch verified at entry. A
    companion is bound only when a plan names its table: its readiness record
    is re-verified through ``record_of`` and its policy, scope and proof bound
    through ``bind`` — either hook refusing cancels the whole plan before any
    read. Nothing is cached across plans: a corrected plan re-resolves every
    participant it names, so a model withdrawn between two attempts of the
    same request is caught (EP10.3).
    """

    def __init__(
        self,
        *,
        primary: FederatedParticipant,
        primary_record: Mapping[str, Any],
        primary_scope: ModelScopeEvidence,
        primary_proof: Any,
        companions: tuple[CompanionModel, ...],
        record_of: Callable[[str], Mapping[str, Any]],
        bind: Callable[[CompanionModel, Mapping[str, Any]], tuple[FederatedParticipant, ModelScopeEvidence, Any]],
        primary_candidate_reader: Callable[[], Any],
    ) -> None:
        """Seed the primary's verified facts; companions stay unbound until a plan names them."""
        self._primary = primary
        self._participants: dict[str, FederatedParticipant] = {primary.code: primary}
        self._approved: dict[str, frozenset[str]] = {primary.code: approved_columns_of(primary_record)}
        self._scopes: dict[str, ModelScopeEvidence] = {primary.code: primary_scope}
        self._proofs: dict[str, Any] = {primary.code: primary_proof}
        self._candidate_readers: dict[str, Callable[[], Any]] = {primary.code: primary_candidate_reader}
        self._companions: dict[str, CompanionModel] = {
            str(model.manifest_entry["table"]).lower(): model for model in companions
        }
        self._record_of = record_of
        self._bind = bind

    def resolve(self, tree: Any) -> tuple[FederatedParticipant, ...]:
        """Bind the participants the statement's tables name; a named companion is bound now."""
        from sqlglot import exp

        participants = [self._primary]
        primary_table = str(self._primary.manifest_entry["table"]).lower()
        for table in sorted({node.name.lower() for node in tree.find_all(exp.Table)}):
            model = self._companions.get(table)
            if model is None or table == primary_table:
                continue
            record = self._record_of(model.code)
            participant, scope, proof = self._bind(model, record)
            self._participants[participant.code] = participant
            self._approved[participant.code] = approved_columns_of(record)
            self._scopes[participant.code] = scope
            self._proofs[participant.code] = proof
            self._candidate_readers[participant.code] = model.candidate_reader
            participants.append(participant)
        return tuple(participants)

    def approved_of(self, code: str) -> frozenset[str]:
        """The approval projection bound for one participant."""
        return self._approved[code]

    def require_scope(self, code: str) -> ModelScopeEvidence:
        """The participant's bound scope evidence; an unbound model is a refusal."""
        scope = self._scopes.get(code)
        if scope is None:
            raise SdmExecutionRefused(
                "scope-evidence-missing", f"model '{code}' carries no resolved scope evidence for this request"
            )
        return scope

    def candidate_reader(self, code: str) -> Callable[[], Any]:
        """The approval-evidence reader bound for one participant."""
        return self._candidate_readers[code]

    def verify_scope_path(self, code: str, path: str) -> None:
        """The per-model path proof against the proof bound for this participant."""
        verify_scope_path(self._proofs, code, path)


class FederatedPlanPolicy:
    """Decorator plan policy: single-table delegates, multi-table federates.

    Built per request when the deployment enables multi-model queries. A
    single-table statement replays the primary policy byte-identically —
    permissions, budget and refusal semantics are the default path's, and no
    companion is consulted. A multi-table statement is approved as one plan
    over the participants the statement names (EP10.1): every participant's
    activation is verified, the join structure and its approved relation are
    validated, and every referenced column is checked against its own model's
    approved columns before the plan freezes.
    """

    def __init__(
        self, *, primary: FederatedParticipant, resolver: ParticipantResolver, binding: ConnectorBinding
    ) -> None:
        """Bind the primary, the on-demand participant resolver and the trusted binding."""
        self._primary = primary
        self._resolver = resolver
        self._binding = binding

    def approve(
        self,
        statement: str,
        params: Mapping[str, Any] | None,
        max_rows: int,
        context: TrustedQueryContext,
    ) -> ApprovedPlan:
        """Approve the final plan, or raise :class:`SdmExecutionRefused`."""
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
        if list(tree.find_all(exp.Subquery)):
            raise SdmExecutionRefused("unsupported-construct", "subqueries are not in the approved subset")
        if len(list(tree.find_all(exp.Table))) == 1:
            return self._primary.policy.approve(statement, params, max_rows, context)
        return self._approve_join(tree, params, max_rows, context)

    def declared_columns(self) -> list[tuple[str, str]]:
        """The primary participant's published (name, data-type) pairs."""
        return self._primary.policy.declared_columns()

    def _approve_join(
        self,
        tree: Any,
        params: Mapping[str, Any] | None,
        max_rows: int,
        context: TrustedQueryContext,
    ) -> ApprovedPlan:
        """Verify every participant the statement names, the join and the column grants, then freeze."""
        from sqlglot import exp

        participants = self._resolver.resolve(tree)
        participants_by_table, activations = self._check_shared_scope(context, participants)
        path = execution_path(tree)
        for participant in participants:
            self._resolver.verify_scope_path(participant.code, path)
        self._check_statement_tables(tree, participants_by_table)
        foreign_keys = {
            str(participant.manifest_entry["table"]).lower(): _declared_foreign_keys(
                self._resolver.candidate_reader(participant.code)
            )
            for participant in participants
        }
        validator = JoinValidator(foreign_keys_of=foreign_keys)
        validator.verify(tree)
        referenced = self._check_join_columns(tree, participants_by_table, participants)
        if not any(referenced.values()):
            raise SdmExecutionRefused("no-columns", "the statement references no readable column")
        _bind_placeholders(tree, params)
        for node in tree.find_all(exp.Table):
            node.set("db", None)
            node.set("catalog", None)
        # EP11.1 — the caller-side plan is frozen before engine-dialect rendering.
        logical = freeze_logical_plan(
            tree=tree,
            params=params,
            column_map={table: referenced[code] for table, code in participants_by_table.items()},
            approval={
                participant.code: self._resolver.candidate_reader(participant.code)() or {}
                for participant in participants
            },
        )
        final_statement = tree.sql(dialect="postgres")
        self._finalize(final_statement, referenced, participants_by_table)
        return self._plan(final_statement, referenced, max_rows, context, activations, participants, logical)

    def _check_shared_scope(
        self, context: TrustedQueryContext, participants: tuple[FederatedParticipant, ...]
    ) -> tuple[dict[str, str], dict[str, tuple[dict[str, Any], tuple[str, ...]]]]:
        """The shared context, then every resolved participant's activation; zero reads on refusal.

        Returns each participant's logical table name by table, plus the live
        protocol and approved order keys per participant code.
        """
        if context.namespace_id not in self._binding.namespaces:
            raise SdmExecutionRefused(
                "namespace-not-listed", "the trusted binding does not list the request's namespace"
            )
        if not context.authorized_columns:
            raise SdmExecutionRefused("no-authorized-columns", "the request grants no columns to read")
        if not context.credential_scope_columns <= context.authorized_columns:
            raise SdmExecutionRefused(
                "credential-cannot-enforce-scope",
                "the query credential reaches columns beyond the caller's grant; the source cannot restrict "
                "returned rows to the authorized columns before delivery",
            )
        if not context.snapshot_basis:
            raise SdmExecutionRefused(
                "no-snapshot-basis",
                "no snapshot basis was declared; a multi-model full rowset needs a fixed batch, "
                "a repeatable snapshot or a proven read-only window",
            )
        participants_by_table: dict[str, str] = {}
        activations: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {}
        for participant in participants:
            code = participant.code
            if not self._resolver.approved_of(code):
                raise SdmExecutionRefused("no-authorized-columns", f"model '{code}' carries no approved columns")
            scope = self._resolver.require_scope(code)
            public = frozenset(str(column["name"]) for column in participant.manifest_entry.get("columns", []))
            if not scope.credential_scope_columns <= public:
                raise SdmExecutionRefused(
                    "credential-scope-out-of-contract",
                    f"model '{code}'s query credential reaches columns outside the published contract",
                )
            activations[code] = participant.policy.verify_activation(context)
            keys = activations[code][1]
            if any(key not in scope.credential_scope_columns for key in keys):
                raise SdmExecutionRefused(
                    "order-key-out-of-scope",
                    f"model '{code}'s approved key is outside its query credential's scope; "
                    "the page order cannot be verified",
                )
            table = str(participant.manifest_entry["table"]).lower()
            if table in participants_by_table:
                raise SdmExecutionRefused(
                    "unsupported-join-structure",
                    "the federated participants must publish distinct logical tables",
                )
            participants_by_table[table] = code
        return participants_by_table, activations

    def _check_statement_tables(self, tree: Any, participants_by_table: Mapping[str, str]) -> None:
        """Every referenced table is an approved participant of this trusted source."""
        from sqlglot import exp

        for node in tree.find_all(exp.Table):
            name = node.name.lower()
            if name not in participants_by_table:
                raise SdmExecutionRefused("unapproved-relation", f"table '{node.name}' is not an approved participant")
            if (node.db or "").lower() != self._binding.database.lower():
                raise SdmExecutionRefused(
                    "relation-scope",
                    f"only '{self._binding.database}.{node.name}' is approved for this execution",
                )

    def _check_join_columns(
        self,
        tree: Any,
        participants_by_table: Mapping[str, str],
        participants: tuple[FederatedParticipant, ...],
    ) -> dict[str, frozenset[str]]:
        """Every referenced column must sit inside its own model's proven scopes.

        The per-model grant is the approval projection intersected with that
        model's subject grant and published contract; the credential check
        then requires the source to actually return every referenced column.
        One evidence record per model — a column name shared by two models
        authorizes nothing across them, and a column published only by a model
        the statement does not name authorizes nothing either. Returns the
        referenced column set per participant code. A bare star reads beyond
        any per-model contract in a joined plan and is refused.
        """
        from sqlglot import exp

        manifests = {participant.code: participant.manifest_entry for participant in participants}
        public = {
            code: frozenset(str(column["name"]) for column in manifest.get("columns", []))
            for code, manifest in manifests.items()
        }
        grant = {
            code: self._resolver.approved_of(code)
            & public[code]
            & self._resolver.require_scope(code).authorized_columns
            for code in manifests
        }
        output_aliases = {alias.alias for alias in tree.find_all(exp.Alias)}
        if any(star.find_ancestor(exp.AggFunc) is None for star in tree.find_all(exp.Star)):
            raise SdmExecutionRefused(
                "star-not-authorized", "'*' is not in the approved federated subset; list the columns per model"
            )
        referenced: dict[str, set[str]] = {code: set() for code in manifests}
        alias_to_table = {(node.alias or node.name).lower(): node.name.lower() for node in tree.find_all(exp.Table)}
        for column in tree.find_all(exp.Column):
            if column.name in output_aliases and column.find_ancestor(exp.Order) is not None:
                continue  # an ORDER BY reference to the statement's own output alias
            qualifier = (column.table or "").lower()
            if qualifier:
                table = alias_to_table.get(qualifier)
                code = participants_by_table.get(table) if table is not None else None
                if code is None:
                    raise SdmExecutionRefused(
                        "relation-scope", f"column qualifier '{column.table}' names no approved table"
                    )
            else:
                candidates = [code for code in manifests if column.name in public[code]]
                if not candidates:
                    raise SdmExecutionRefused(
                        "column-not-authorized", f"column '{column.name}' is not in the caller's grant"
                    )
                if len(candidates) > 1:
                    raise SdmExecutionRefused(
                        "ambiguous-column",
                        f"column '{column.name}' exists in several participants; qualify it with a table alias",
                    )
                code = candidates[0]
            if column.name not in grant[code]:
                raise SdmExecutionRefused(
                    "column-not-authorized", f"column '{column.name}' is not in the caller's grant"
                )
            if column.name not in self._resolver.require_scope(code).credential_scope_columns:
                raise SdmExecutionRefused(
                    "column-outside-credential-scope",
                    f"column '{column.name}' is outside model '{code}'s query credential's scope; "
                    "the source cannot return it",
                )
            referenced[code].add(column.name)
        return {code: frozenset(columns) for code, columns in referenced.items()}

    def _finalize(
        self,
        final_statement: str,
        referenced: Mapping[str, frozenset[str]],
        participants_by_table: Mapping[str, str],
    ) -> None:
        """Audit the engine-dialect plan: same tables, join and column scope."""
        import sqlglot
        from sqlglot import exp

        try:
            final_tree = sqlglot.parse_one(final_statement, read="postgres")
        except Exception as exc:  # noqa: BLE001 — the final text must re-parse
            raise SdmExecutionRefused(
                "plan-transform-broke", f"the engine-dialect plan does not re-parse: {_brief(exc)}"
            ) from exc
        final_tables = list(final_tree.find_all(exp.Table))
        if (
            len(final_tables) != len(participants_by_table)
            or {node.name.lower() for node in final_tables} != set(participants_by_table)
            or any(node.db for node in final_tables)
        ):
            raise SdmExecutionRefused(
                "plan-transform-broke", "the transformed plan no longer names the approved participant tables"
            )
        if len(list(final_tree.find_all(exp.Join))) != 1:
            raise SdmExecutionRefused(
                "plan-transform-broke", "the transformed plan no longer carries the approved join"
            )
        final_columns = frozenset(column.name for column in final_tree.find_all(exp.Column))
        output_aliases = {alias.alias for alias in final_tree.find_all(exp.Alias)}
        for column in final_tree.find_all(exp.Column):
            if column.name in output_aliases and column.find_ancestor(exp.Order) is not None:
                final_columns = frozenset(final_columns - {column.name})
        if final_columns != frozenset().union(*referenced.values()):
            raise SdmExecutionRefused("plan-transform-broke", "the transformed plan changed the referenced column set")
        _check_allowed_functions(final_tree)

    def _plan(
        self,
        final_statement: str,
        referenced: Mapping[str, frozenset[str]],
        max_rows: int,
        context: TrustedQueryContext,
        activations: Mapping[str, tuple[dict[str, Any], tuple[str, ...]]],
        participants: tuple[FederatedParticipant, ...],
        logical: Any = None,
    ) -> ApprovedPlan:
        """Freeze the unified plan: top-level primary facts, one spec per resolved participant."""
        specs: list[ModelReadSpec] = []
        for participant in participants:
            manifest = participant.manifest_entry
            approved, order_keys = activations[participant.code]
            specs.append(
                ModelReadSpec(
                    relation=str(manifest["table"]),
                    model_code=str(manifest["code"]),
                    published_version=str(manifest["publishedVersion"]),
                    checksum=str(manifest.get("checksum", "")),
                    query_path=str(approved["queryPath"]),
                    sort=",".join(f"{column}:asc" for column in order_keys),
                    order_keys=order_keys,
                    page_size=int(approved["maxPageSize"]),
                    snapshot_basis=context.snapshot_basis,
                    referenced_columns=referenced[participant.code],
                    declared_columns=tuple(participant.policy.declared_columns()),
                )
            )
        primary_manifest = self._primary.manifest_entry
        return ApprovedPlan(
            statement=final_statement,
            relation=str(primary_manifest["table"]),
            model_code=str(primary_manifest["code"]),
            published_version=str(primary_manifest["publishedVersion"]),
            checksum=str(primary_manifest.get("checksum", "")),
            query_path=specs[0].query_path,
            sort=specs[0].sort,
            order_keys=specs[0].order_keys,
            page_size=specs[0].page_size,
            snapshot_basis=context.snapshot_basis,
            referenced_columns=frozenset().union(*referenced.values()),
            max_rows=max_rows,
            declared_columns=tuple(self._primary.policy.declared_columns()),
            participants=tuple(specs),
            logical=logical,
        )
