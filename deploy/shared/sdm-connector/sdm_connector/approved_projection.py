# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Per-source approved-catalog projection for the model handover (VS-ONTOLOGY-013).

The scan writes candidate tables into the native catalog, the steward reviews
tables, keys and relations there, and the binding workflow records verified
candidates in the :class:`~sdm_connector.binding_manifest.BindingManifest`.
Induction (VS-ONTOLOGY-014) must not re-derive any of that: it reads ONE
projection per ``(namespace, source)`` that states which models actually
carry modeling eligibility, which relations are approved between them, what
every approval cites, and one ``inputDigest`` fixing the whole effective
input.

The reader is a pure component over injected stores — the approved-only
catalog dict the existing catalog boundary already serves, the discovery
:class:`~sdm_connector.version_manifest.VersionManifest` and the binding
:class:`~sdm_connector.binding_manifest.BindingManifest`. It never touches
DynamoDB, DataZone or business rows, and it never widens what review approved:

* a catalog table with no verified binding candidate is **skipped** with its
  reasons (hub-only declaration, missing evidence, version or snapshot drift,
  key or column drift against the recorded approval) — the ``Missing`` state
  of the design; a pending (unapproved) table is absent entirely, so pending
  work never widens the digest; a table whose review status is no longer
  ``APPROVED`` is skipped too, so a revocation removes eligibility even if a
  caller hands over a catalog the boundary pre-filter already narrowed;
* relations come from the catalog's foreign keys gated on their own
  ``APPROVED`` review status, and join both ends into the projection only
  when BOTH ends are eligible; an approved single-column pair with matching
  types and a provably unique target column is marked executable (equi,
  retained side = the referencing side); anything else is recorded with the
  reason it cannot execute, never fabricated;
* ``inputDigest`` reuses :func:`sdm_connector.version_manifest.contract_digest`
  over the canonical body — domain binding, logical database, every eligible
  model (with its evidence versions and approval references) and every
  approved relation — models sorted by code, relations by their endpoint
  tuple, column and key order preserved. Re-reading the same stored state
  yields the same digest; timestamps and skipped items never take part.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sdm_connector.binding_manifest import BindingManifest
from sdm_connector.version_manifest import VersionManifest, contract_digest

_APPROVED_REVIEW = "APPROVED"


class ProjectionRefused(Exception):
    """The per-source projection cannot be stated from the stored facts.

    Raised only for binding-level contradictions — a catalog whose database
    does not match the source's bound domain, or duplicate approved tables —
    never for a model that merely lacks evidence (that is a skip with
    reasons, not a refusal).
    """

    def __init__(self, reason: str, details: list[str]) -> None:
        """Carry the refusal reason and its per-item details."""
        self.reason = reason
        self.details = tuple(details)
        super().__init__(f"{reason}: {'; '.join(self.details)}")


@dataclass(frozen=True)
class ProjectionModel:
    """One eligible model as 014 consumes it."""

    view_id: str
    code: str
    logical_table: str
    model_version: str
    release: str
    discovery_digest: str
    granularity: str
    primary_key: tuple[str, ...]
    columns: tuple[dict[str, Any], ...]
    approval: dict[str, Any]

    def as_body(self) -> dict[str, Any]:
        """The canonical digest form of this model."""
        return {
            "viewId": self.view_id,
            "code": self.code,
            "logicalTable": self.logical_table,
            "modelVersion": self.model_version,
            "release": self.release,
            "discoveryDigest": self.discovery_digest,
            "granularity": self.granularity,
            "primaryKey": list(self.primary_key),
            "columns": [dict(column) for column in self.columns],
            "approval": dict(self.approval),
        }


@dataclass(frozen=True)
class ProjectionRelation:
    """One approved relation between two eligible models."""

    referencing_code: str
    referenced_code: str
    referencing_digest: str
    referenced_digest: str
    column: str
    target_column: str
    direction: str
    target_unique: bool
    cardinality: str
    executable: bool
    retained_side: str | None
    refusal_reason: str | None
    approval: dict[str, Any]

    def as_body(self) -> dict[str, Any]:
        """The canonical digest form of this relation."""
        return {
            "referencingCode": self.referencing_code,
            "referencedCode": self.referenced_code,
            "referencingDigest": self.referencing_digest,
            "referencedDigest": self.referenced_digest,
            "column": self.column,
            "targetColumn": self.target_column,
            "direction": self.direction,
            "targetUnique": self.target_unique,
            "cardinality": self.cardinality,
            "executable": self.executable,
            "retainedSide": self.retained_side,
            "approval": dict(self.approval),
        }


@dataclass(frozen=True)
class ProjectionSkip:
    """A catalog-approved model that does not qualify, with its reasons."""

    code: str
    view_id: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class OmittedRelation:
    """A catalog foreign key that cannot join the projection, with its reason."""

    referencing_code: str
    column: str
    target_table: str
    target_column: str
    reason: str


@dataclass(frozen=True)
class ApprovedProjection:
    """The effective per-source input 014 reads."""

    namespace_id: str
    source_id: str
    domain_code: str
    logical_database: str
    models: tuple[ProjectionModel, ...]
    relations: tuple[ProjectionRelation, ...]
    omitted_relations: tuple[OmittedRelation, ...]
    skipped: tuple[ProjectionSkip, ...]
    input_digest: str

    def as_dict(self) -> dict[str, Any]:
        """The wire form: everything above, with the digest attached."""
        return {
            "namespaceId": self.namespace_id,
            "sourceId": self.source_id,
            "domainCode": self.domain_code,
            "logicalDatabase": self.logical_database,
            "models": [model.as_body() for model in self.models],
            "relations": [relation.as_body() for relation in self.relations],
            "omittedRelations": [
                {
                    "referencingCode": item.referencing_code,
                    "column": item.column,
                    "targetTable": item.target_table,
                    "targetColumn": item.target_column,
                    "reason": item.reason,
                }
                for item in self.omitted_relations
            ],
            "skipped": [
                {"code": item.code, "viewId": item.view_id, "reasons": list(item.reasons)} for item in self.skipped
            ],
            "inputDigest": self.input_digest,
        }


def approved_projection(
    *,
    namespace_id: str,
    source_id: str,
    domain_code: str,
    catalog: Mapping[str, Any],
    discovery: VersionManifest,
    binding: BindingManifest,
) -> ApprovedProjection:
    """Read one source's effective approved projection.

    ``catalog`` is the approved-only catalog dict the existing catalog
    boundary serves (``databases`` of approved tables with their approved
    columns, keys and reviewed foreign keys). ``domain_code`` is the SDM
    business-domain id the source is bound to; the catalog must present that
    domain as its one logical database.
    """
    databases = catalog.get("databases")
    if not isinstance(databases, list) or len(databases) != 1:
        raise ProjectionRefused(
            "domain-source-catalog-shape",
            [f"expected exactly one logical database for source {source_id}, got {len(databases or [])}"],
        )
    database = databases[0]
    if not isinstance(database, Mapping):
        raise ProjectionRefused("domain-source-catalog-shape", ["the catalog database entry is not an object"])
    logical_database = str(database.get("name", ""))
    if logical_database != domain_code:
        raise ProjectionRefused(
            "domain-binding-mismatch",
            [f"catalog holds database {logical_database!r}, source is bound to domain {domain_code!r}"],
        )

    tables = database.get("tables") or []
    models: dict[str, ProjectionModel] = {}
    skipped: list[ProjectionSkip] = []
    seen: set[str] = set()
    for raw_table in tables:
        if not isinstance(raw_table, Mapping):
            raise ProjectionRefused("domain-source-catalog-shape", ["a catalog table entry is not an object"])
        code = str(raw_table.get("name", ""))
        if not code:
            raise ProjectionRefused("domain-source-catalog-shape", ["a catalog table carries no name"])
        if code in seen:
            raise ProjectionRefused("domain-source-catalog-shape", [f"duplicate approved table name {code!r}"])
        seen.add(code)
        verdict = _model_verdict(
            raw_table,
            namespace_id=namespace_id,
            source_id=source_id,
            code=code,
            discovery=discovery,
            binding=binding,
        )
        if isinstance(verdict, ProjectionModel):
            models[code] = verdict
        else:
            skipped.append(verdict)

    relations, omitted = _relations(models, tables)
    models_sorted = tuple(models[code] for code in sorted(models))
    digest_body = {
        "namespaceId": namespace_id,
        "sourceId": source_id,
        "domainCode": domain_code,
        "logicalDatabase": logical_database,
        "models": [model.as_body() for model in models_sorted],
        "relations": [relation.as_body() for relation in relations],
    }
    return ApprovedProjection(
        namespace_id=namespace_id,
        source_id=source_id,
        domain_code=domain_code,
        logical_database=logical_database,
        models=models_sorted,
        relations=relations,
        omitted_relations=omitted,
        skipped=tuple(skipped),
        input_digest=contract_digest(digest_body),
    )


def _model_verdict(
    table: Mapping[str, Any],
    *,
    namespace_id: str,
    source_id: str,
    code: str,
    discovery: VersionManifest,
    binding: BindingManifest,
) -> ProjectionModel | ProjectionSkip:
    """One table's eligibility verdict: a projection model or its skip reasons."""
    biz = table.get("businessMetadata")
    review = str(biz.get("reviewStatus", "")) if isinstance(biz, Mapping) else ""
    if review != _APPROVED_REVIEW:
        return ProjectionSkip(
            code,
            "",
            (f"table review status is {review or 'absent'}, not APPROVED; a revocation removes eligibility",),
        )
    snapshot = discovery.entry(namespace_id, source_id, code)
    if snapshot is None:
        return ProjectionSkip(code, "", ("no discovery snapshot for this table",))
    if str(snapshot.get("table", "")) != code or str(snapshot.get("code", "")) != code:
        return ProjectionSkip(
            code,
            str(snapshot.get("viewId", "")),
            ("discovery snapshot names a different logical table",),
        )
    columns = snapshot.get("columns")
    if not isinstance(columns, list) or not columns:
        return ProjectionSkip(code, str(snapshot.get("viewId", "")), ("discovery snapshot carries no columns",))

    candidate = binding.candidate(namespace_id, source_id, code)
    if candidate is None:
        note = str(snapshot.get("primaryKeyEvidence", ""))
        detail = {
            "verified-constraint": "",
            "declared-hub-candidate": "the platform Hub declaration is not evidence",
            "none": "",
        }.get(note, "")
        reasons = ["no verified key evidence"]
        if detail:
            reasons.append(detail)
        return ProjectionSkip(code, str(snapshot.get("viewId", "")), tuple(reasons))

    reasons = _approval_gates(table, snapshot, candidate, code)
    if reasons:
        return ProjectionSkip(code, str(snapshot.get("viewId", "")), tuple(reasons))

    return ProjectionModel(
        view_id=str(snapshot.get("viewId", "")),
        code=code,
        logical_table=code,
        model_version=str(candidate.get("modelVersion", "")),
        release=str(candidate.get("release", "")),
        discovery_digest=str(candidate.get("discoveryDigest", "")),
        granularity=str(snapshot.get("granularity", "")),
        primary_key=tuple(str(column) for column in candidate.get("primaryKey") or ()),
        columns=_projection_columns(table, columns),
        approval={
            "manifestKey": str(candidate.get("manifestKey", "")),
            "proposalId": str(candidate.get("proposalId", "")),
        },
    )


def _approval_gates(
    table: Mapping[str, Any], snapshot: Mapping[str, Any], candidate: Mapping[str, Any], code: str
) -> list[str]:
    """Cross-checks the recorded approval must pass against the current facts.

    Every gate compares the CATALOG state and the DISCOVERY snapshot against
    what the steward's approval actually cites: same model version, same
    discovery snapshot, unchanged key pair and column surface. A same-version
    definition change (checksum, column set, order or type) therefore sends
    the model back to pending review instead of silently projecting stale
    approval.
    """
    reasons: list[str] = []
    version = str(snapshot.get("publishedVersion", ""))
    if version and str(candidate.get("modelVersion", "")) != version:
        reasons.append(f"approval records model version {candidate.get('modelVersion')!r}, domain holds {version!r}")
    digest = str(snapshot.get("contractDigest", ""))
    recorded = str(candidate.get("discoveryDigest", ""))
    if recorded and digest and recorded != digest:
        reasons.append("approval references a different discovery snapshot; rescan and re-review")

    catalog_columns = [str(column.get("name", "")) for column in table.get("columns") or []]
    snapshot_entries = columns_list(snapshot)
    snapshot_columns = [str(column.get("name", "")) for column in snapshot_entries]
    if catalog_columns != snapshot_columns:
        missing = [column for column in snapshot_columns if column not in catalog_columns]
        extra = [column for column in catalog_columns if column not in snapshot_columns]
        detail = []
        if missing:
            detail.append(f"left the approved projection: {missing}")
        if extra:
            detail.append(f"appeared after the scan: {extra}")
        if not detail:
            detail.append("column order drifted from the discovery snapshot")
        reasons.append("approved columns do not match the discovery snapshot (" + "; ".join(detail) + ")")
    else:
        snapshot_types = {str(column.get("name", "")): str(column.get("dataType", "")) for column in snapshot_entries}
        drifted = [
            f"{name}: catalog {str(entry.get('type', ''))!r} vs snapshot {snapshot_types.get(name)!r}"
            for name, entry in ((str(c.get("name", "")), c) for c in table.get("columns") or [])
            if name in snapshot_types and str(entry.get("type", "")) != snapshot_types.get(name)
        ]
        if drifted:
            reasons.append("column types drifted from the discovery snapshot: " + ", ".join(drifted))

    catalog_key = table.get("primaryKey") or {}
    stored_key = tuple(str(column) for column in catalog_key.get("columns") or ())
    candidate_key = tuple(str(column) for column in candidate.get("primaryKey") or ())
    if stored_key != candidate_key:
        reasons.append(
            f"approved primary key {list(stored_key)} does not match the verified candidate {list(candidate_key)}"
        )
    hidden = [column for column in candidate_key if column not in catalog_columns]
    if hidden:
        reasons.append(f"key columns left the approved projection: {hidden}")
    return reasons


def columns_list(snapshot: Mapping[str, Any]) -> list[Any]:
    """The snapshot's column entries, tolerating a malformed body."""
    columns = snapshot.get("columns")
    return columns if isinstance(columns, list) else []


def _projection_columns(table: Mapping[str, Any], snapshot_columns: list[Any]) -> tuple[dict[str, Any], ...]:
    """The approved column surface: name, type and role in approved order.

    Only whitelisted fields are carried — the catalog's column entries also
    hold distinct sample values, which must never reach the projection or its
    digest.
    """
    roles = {str(column.get("name", "")): str(column.get("role", "attribute")) for column in snapshot_columns}
    return tuple(
        {
            "name": str(column.get("name", "")),
            "type": str(column.get("type", "")),
            "role": roles.get(str(column.get("name", "")), "attribute"),
        }
        for column in table.get("columns") or []
    )


def _relations(
    models: Mapping[str, ProjectionModel], tables: list[Any]
) -> tuple[tuple[ProjectionRelation, ...], tuple[OmittedRelation, ...]]:
    """Approved relations between eligible models, plus what could not join.

    A catalog foreign key joins the projection only when its own review
    status is ``APPROVED`` and both ends are eligible models of this source.
    Executability is marked, never assumed: the pair must be single-column,
    type-compatible on both approved surfaces, and the target column must be
    the target's ENTIRE approved primary key — membership in a composite key
    proves nothing about uniqueness.
    """
    catalog_types = {}
    for table in tables:
        if isinstance(table, Mapping):
            catalog_types[str(table.get("name", ""))] = {
                str(column.get("name", "")): str(column.get("type", "")) for column in table.get("columns") or []
            }
    relations: list[ProjectionRelation] = []
    omitted: list[OmittedRelation] = []
    for table in tables:
        if not isinstance(table, Mapping):
            continue
        referencing = str(table.get("name", ""))
        owner = models.get(referencing)
        for fk in table.get("foreignKeys") or []:
            if not isinstance(fk, Mapping):
                continue
            column = str(fk.get("column", ""))
            target_table = str(fk.get("targetTable", ""))
            target_column = str(fk.get("targetColumn") or "")
            if str(fk.get("reviewStatus", "")) != _APPROVED_REVIEW:
                omitted.append(
                    OmittedRelation(referencing, column, target_table, target_column, "foreign key not approved")
                )
                continue
            if owner is None:
                omitted.append(
                    OmittedRelation(referencing, column, target_table, target_column, "referencing model not eligible")
                )
                continue
            target = models.get(target_table)
            if target is None:
                omitted.append(
                    OmittedRelation(referencing, column, target_table, target_column, "target model not eligible")
                )
                continue
            relations.append(_relation(owner, target, column, target_column, catalog_types))
    relations.sort(key=lambda r: (r.referencing_code, r.referenced_code, r.column, r.target_column))
    return tuple(relations), tuple(omitted)


def _relation(
    owner: ProjectionModel,
    target: ProjectionModel,
    column: str,
    target_column: str,
    catalog_types: Mapping[str, Mapping[str, str]],
) -> ProjectionRelation:
    """One approved relation with its conservative executability verdict."""
    owner_types = catalog_types.get(owner.code, {})
    target_types = catalog_types.get(target.code, {})
    source_type = owner_types.get(column, "")
    target_type = target_types.get(target_column, "")
    target_unique = tuple(target.primary_key) == (target_column,)
    reasons: list[str] = []
    if not column or not target_column:
        reasons.append("relation carries no usable column pair")
    if source_type and target_type and source_type != target_type:
        reasons.append(f"column types differ: {column} is {source_type!r}, {target_column} is {target_type!r}")
    if not target_unique:
        reasons.append(
            f"target uniqueness unproven: {target.code}'s approved key is {list(target.primary_key)}, "
            f"not exactly {target_column!r}"
        )
    executable = not reasons
    return ProjectionRelation(
        referencing_code=owner.code,
        referenced_code=target.code,
        referencing_digest=owner.discovery_digest,
        referenced_digest=target.discovery_digest,
        column=column,
        target_column=target_column,
        direction="outbound",
        target_unique=target_unique,
        cardinality="N:1" if target_unique else "unproven",
        executable=executable,
        retained_side="referencing" if executable else None,
        refusal_reason="; ".join(reasons) if reasons else None,
        approval={"manifestKey": owner.approval.get("manifestKey", "")},
    )
