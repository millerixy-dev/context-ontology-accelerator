# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Key staging and relation registration for SDM ontology binding (VS-SDM-03).

The workflow combines the native catalog key editor with verified SDM
evidence; it never re-implements either. A composite key candidate that
:mod:`sdm_connector.binding_evidence` accepted is staged through the native
``PATCH .../tables/{tableId}/keys`` route — steward intent stays authoritative
because the route stamps ``STEWARD_SPECIFIED`` — and the stored pair is read
back verbatim: a read-back that does not match the candidate stops the binding
instead of silently adjusting it.

Foreign keys from the SDM relation document are registered on the REFERENCING
table only (the side whose own contract declares the outbound relation). An
inbound declaration is a cross-check of the counterpart's outbound; an
inbound whose referencing side never declares it cannot be reliably restored,
so it stays pending for steward review. The registration patch carries the
steward's existing foreign keys alongside the new verified ones — the native
route replaces the whole list — and is skipped entirely when any relation is
pending or nothing new was verified: an SDM document with empty declarations
must never clear the manual relationships an empty ``foreignKeys`` list would.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sdm_connector.binding_evidence import BindingRefused, KeyEvidence

_PATCH_KEYS_RESOURCE = "/namespaces/{namespaceId}/sources/{sourceId}/tables/{tableId}/keys"
_GET_TABLE_RESOURCE = "/namespaces/{namespaceId}/sources/{sourceId}/tables/{tableId}"


def primary_key_patch_body(candidate: Sequence[str]) -> dict[str, Any]:
    """The keys PATCH body for an approved composite key candidate.

    ``foreignKeys`` is deliberately absent — an omitted field leaves steward
    relationships untouched, while an explicit empty list clears them.
    """
    return {"primaryKey": {"columns": list(candidate)}}


@dataclass(frozen=True)
class ForeignKeyEntry:
    """One foreign key to register, in the native PATCH body's shape."""

    column: str
    target_table: str
    target_column: str

    def as_body(self) -> dict[str, str]:
        """The native foreignKeys entry for this relation."""
        return {"column": self.column, "targetTable": self.target_table, "targetColumn": self.target_column}


@dataclass(frozen=True)
class PendingRelation:
    """A verified relation the workflow refuses to register automatically."""

    column: str
    target_table: str
    target_column: str
    reason: str

    def describe(self) -> str:
        """One reviewer-readable line for the pending list."""
        return f"{self.column} -> {self.target_table}.{self.target_column}: {self.reason}"


@dataclass(frozen=True)
class ForeignKeyPlan:
    """What one relation document contributes to its table's key editor."""

    register: tuple[ForeignKeyEntry, ...]
    pending: tuple[PendingRelation, ...]


@dataclass(frozen=True)
class RegisteredKeys:
    """The table's keys as the native read-back returns them."""

    table_id: str
    primary_key: tuple[str, ...]
    primary_key_source: str | None
    foreign_keys: tuple[dict[str, Any], ...]


def plan_foreign_keys(
    relations: Mapping[str, Any],
    *,
    table_name: str,
    known_targets: Mapping[str, Collection[str]] = {},
    existing_foreign_keys: Sequence[Mapping[str, Any]] = (),
    counterpart_outbounds: Collection[tuple[str, str, str]] = (),
) -> ForeignKeyPlan:
    """Decide which verified relations may be registered, and which wait.

    ``relations`` is the relation document's ``relations`` body for ONE table.
    Only ``VERIFIED`` outbound entries on THIS table register — the referencing
    side holds the foreign-key column. ``known_targets`` maps an approved,
    visible target table to its approved, visible columns; anything outside it
    is an unconfirmed target. ``existing_foreign_keys`` are the keys as read
    back (steward edits win, and an already-registered relation is not
    registered a second time). ``counterpart_outbounds`` carries the outbound
    triples other tables' relation documents declare, so a verified inbound on
    this table can tell whether its referencing side is confirmed.
    """
    register: list[ForeignKeyEntry] = []
    pending: list[PendingRelation] = []
    existing: set[tuple[str, str, str]] = set()
    by_column: dict[str, tuple[str, str, str]] = {}
    for fk in existing_foreign_keys:
        triple = (str(fk.get("column", "")), str(fk.get("targetTable", "")), str(fk.get("targetColumn") or ""))
        existing.add(triple)
        by_column.setdefault(triple[0], triple)

    seen: set[tuple[str, str, str]] = set()
    for entry in relations.get("outbound") or []:
        if not isinstance(entry, Mapping) or str(entry.get("status", "")) != "VERIFIED":
            continue  # declared candidates never auto-register; SDM-02 already carried them
        column = str(entry.get("column", ""))
        target_table = str(entry.get("targetTable", ""))
        target_column = str(entry.get("targetColumn") or "")
        triple = (column, target_table, target_column)
        if triple in seen:
            continue
        seen.add(triple)
        if target_table not in known_targets:
            pending.append(PendingRelation(column, target_table, target_column, "unconfirmed-target"))
        elif target_column not in known_targets[target_table]:
            pending.append(PendingRelation(column, target_table, target_column, "target-column-not-visible"))
        elif column in by_column and by_column[column] != triple:
            pending.append(PendingRelation(column, target_table, target_column, "manual-conflict"))
        elif triple in existing:
            continue  # already on the table; registering again would only re-stamp it
        else:
            register.append(ForeignKeyEntry(column, target_table, target_column))

    for entry in relations.get("inbound") or []:
        if not isinstance(entry, Mapping) or str(entry.get("status", "")) != "VERIFIED":
            continue
        referenced_column = str(entry.get("column", ""))
        referrer = str(entry.get("targetTable", ""))
        referrer_column = str(entry.get("targetColumn") or "")
        # An inbound on this table names the REFERENCING side; the mirror is
        # how the referrer's own outbound would declare it. This table holds
        # the referenced column, so it never registers the relation itself.
        mirror = (referrer_column, table_name, referenced_column)
        if mirror not in counterpart_outbounds:
            pending.append(
                PendingRelation(
                    referrer_column,
                    table_name,
                    referenced_column,
                    f"unconfirmed-referencing-side: {referrer} does not declare the outbound",
                )
            )

    return ForeignKeyPlan(register=tuple(register), pending=tuple(pending))


class NativeSources:
    """Proxy-event adapter over the unmodified native sources handler.

    The workflow speaks the same wire contract the console does: one handler
    callable (the native ``sources_handler.handler``, optionally behind the
    dedicated entry's guard), API-Gateway-style events in, JSON responses out.
    A non-2xx response becomes a :class:`BindingRefused` that names the route
    and the native error — the workflow never retries or works around a
    native refusal.
    """

    def __init__(self, handler: Callable[[dict[str, Any], Any], dict[str, Any]]) -> None:
        """Wrap one native handler callable; nothing else is configured."""
        self._handler = handler

    def patch_table_keys(self, namespace_id: str, source_id: str, table_id: str, body: dict[str, Any]) -> None:
        """Send one keys PATCH; a non-2xx becomes a :class:`BindingRefused`."""
        self._call(
            "PATCH",
            _PATCH_KEYS_RESOURCE,
            {"namespaceId": namespace_id, "sourceId": source_id, "tableId": table_id},
            body,
        )

    def get_table(self, namespace_id: str, source_id: str, table_id: str) -> dict[str, Any]:
        """Read one table's stored keys back from the native route."""
        return self._call(
            "GET",
            _GET_TABLE_RESOURCE,
            {"namespaceId": namespace_id, "sourceId": source_id, "tableId": table_id},
            None,
        )

    def _call(
        self, method: str, resource: str, path_parameters: dict[str, str], body: dict[str, Any] | None
    ) -> dict[str, Any]:
        path = resource
        for name, value in path_parameters.items():
            path = path.replace(f"{{{name}}}", value)
        event = {
            "resource": resource,
            "path": path,
            "httpMethod": method,
            "headers": {},
            "queryStringParameters": {},
            "pathParameters": path_parameters,
            "requestContext": {"authorizer": {"principalId": "sdm-binding-workflow", "context": {}}},
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        }
        response = self._handler(event, None)
        status = int(response.get("statusCode", 500))
        payload = json.loads(response.get("body") or "{}")
        if status >= 300:
            raise BindingRefused(
                f"native sources API returned {status} for {method} {path}",
                [str(payload.get("error", payload))],
            )
        return payload


def _fk_entries(table: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    entries = table.get("foreignKeys") or ()
    return tuple(entries)


class BindingWorkflow:
    """Stage verified keys through the native editor, then read them back."""

    def __init__(self, sources: NativeSources) -> None:
        """Compose the workflow over one native sources adapter."""
        self._sources = sources

    def stage_composite_key(
        self, *, namespace_id: str, source_id: str, table_id: str, evidence: KeyEvidence
    ) -> RegisteredKeys:
        """Write the approved candidate as the table's primary key and read it back.

        A candidate the evidence check refused never reaches the editor, and a
        stored pair that does not match the candidate — in content or order —
        stops the binding: the steward decides, no fallback column is picked.
        """
        if not evidence.accepted:
            raise BindingRefused("key evidence does not support publication", evidence.reasons)
        self._sources.patch_table_keys(
            namespace_id, source_id, table_id, primary_key_patch_body(evidence.candidate_columns)
        )
        return self._read_back(namespace_id, source_id, table_id, expected=evidence.candidate_columns)

    def register_foreign_keys(
        self, *, namespace_id: str, source_id: str, table_id: str, plan: ForeignKeyPlan
    ) -> RegisteredKeys:
        """Register verified outbound relations; never touch anything on refusal.

        Any pending relation defers the WHOLE registration to steward review —
        a partial automatic registration could pair a verified relation with a
        state the steward has not seen. With nothing to register, the patch is
        skipped entirely, so manual relationships survive untouched.
        """
        if plan.pending:
            raise BindingRefused(
                "foreign-key registration deferred to steward review",
                [pending.describe() for pending in plan.pending],
            )
        current = self._sources.get_table(namespace_id, source_id, table_id)
        existing = _fk_entries(current)
        if not plan.register:
            return _registered(table_id, current, existing)
        merged: dict[tuple[str, str, str], dict[str, Any]] = {
            (str(fk.get("column", "")), str(fk.get("targetTable", "")), str(fk.get("targetColumn") or "")): dict(fk)
            for fk in existing
        }
        for entry in plan.register:
            merged.setdefault((entry.column, entry.target_table, entry.target_column), entry.as_body())
        body = {"foreignKeys": [fk for fk in merged.values()]}
        self._sources.patch_table_keys(namespace_id, source_id, table_id, body)
        updated = self._sources.get_table(namespace_id, source_id, table_id)
        return _registered(table_id, updated, _fk_entries(updated))

    def _read_back(
        self, namespace_id: str, source_id: str, table_id: str, *, expected: Sequence[str]
    ) -> RegisteredKeys:
        table = self._sources.get_table(namespace_id, source_id, table_id)
        pk = table.get("primaryKey") or {}
        stored = tuple(str(column) for column in pk.get("columns") or ())
        if stored != tuple(expected):
            raise BindingRefused(
                "stored primary key does not match the verified candidate",
                [f"expected {list(expected)}, read back {list(stored)}"],
            )
        return _registered(table_id, table, _fk_entries(table))

    def publish_candidate(
        self,
        *,
        namespace_id: str,
        source_id: str,
        code: str,
        table_name: str,
        evidence: KeyEvidence,
        rows: Sequence[Mapping[str, Any]],
        ontology_prefix: str,
        catalog_reader: Any,
        inducer: Any,
        deployer: Any,
        manifest: Any,
        snapshot: Mapping[str, Any],
    ) -> Any:
        """Run the publish chain over the APPROVED catalog; record only on success.

        Re-reads the approved projection and re-checks the candidate (visible
        keys, unchanged pair, manifest version), binds the publish to the exact
        discovery snapshot the scan produced, induces — or reuses a
        structurally identical proposal, which does NOT skip the checks — then
        verifies the R2RML subject template, the subject cardinality against
        the evidence, and the property mappings, deploys the candidate release
        WITHOUT activating it, and only then conditionally records the
        manifest entry. Every refusal leaves the current deployment and the
        manifest untouched.
        """
        from rdflib import Graph

        from sdm_connector.binding_candidate import (  # noqa: PLC0415 — avoids an import cycle
            BindingCandidate,
            approved_table,
            extract_subject_template,
            mint_subjects,
            verify_business_properties,
            verify_candidate_binding,
            verify_subject_minting,
            verify_subject_template,
        )

        catalog = catalog_reader.read_approved(namespace_id=namespace_id, source_id=source_id)
        approved = approved_table(catalog, table_name)
        verify_candidate_binding(
            evidence, approved, manifest_candidate=manifest.candidate(namespace_id, source_id, code)
        )
        # The recorded approval must cite the exact discovery snapshot; the
        # manifest version gate above already refuses cross-version republish,
        # so these reference gates guard the same-version path.
        _verify_snapshot_binding(
            snapshot,
            approved=approved,
            evidence=evidence,
            manifest_candidate=manifest.candidate(namespace_id, source_id, code),
        )
        artifacts = inducer.induce(catalog=catalog, ontology_prefix=ontology_prefix, code=code)

        r2rml_graph = Graph()
        r2rml_graph.parse(data=artifacts.r2rml_turtle, format="turtle")
        template = extract_subject_template(r2rml_graph, table_name=table_name)
        template = verify_subject_template(
            template,
            ontology_prefix=ontology_prefix,
            table_name=table_name,
            candidate_columns=evidence.candidate_columns,
        )
        verify_subject_minting(mint_subjects(template, rows), evidence)

        ontology_graph = Graph()
        ontology_graph.parse(data=artifacts.ontology_turtle, format="turtle")
        verify_business_properties(
            ontology_graph,
            ontology_prefix=ontology_prefix,
            table_name=table_name,
            expected_columns=approved.columns,
        )

        release = deployer.deploy(
            code=code,
            model_version=evidence.model_version,
            ontology_turtle=artifacts.ontology_turtle,
            r2rml_turtle=artifacts.r2rml_turtle,
        )
        candidate = BindingCandidate(
            code=code,
            model_version=evidence.model_version,
            table_id=approved.table_id,
            primary_key=evidence.candidate_columns,
            foreign_keys=approved.foreign_keys,
            proposal_id=artifacts.proposal_id,
            structural_fingerprint=artifacts.structural_fingerprint,
            reused=artifacts.reused,
            ontology_prefix=ontology_prefix,
            subject_template=template,
            approved_columns=approved.columns,
            release=release,
        )
        manifest.record_candidate(
            {
                "namespaceId": namespace_id,
                "sourceId": source_id,
                "code": code,
                "modelVersion": candidate.model_version,
                "tableId": candidate.table_id,
                "primaryKey": list(candidate.primary_key),
                "foreignKeys": [dict(fk) for fk in candidate.foreign_keys],
                "proposalId": candidate.proposal_id,
                "structuralFingerprint": candidate.structural_fingerprint,
                "reused": candidate.reused,
                "duplicateOf": artifacts.duplicate_of,
                "ontologyPrefix": candidate.ontology_prefix,
                "subjectTemplate": candidate.subject_template,
                "approvedColumns": list(candidate.approved_columns),
                "release": candidate.release,
                "discoveryDigest": str(snapshot["contractDigest"]),
            }
        )
        return candidate


def _registered(table_id: str, table: Mapping[str, Any], foreign_keys: tuple[dict[str, Any], ...]) -> RegisteredKeys:
    pk = table.get("primaryKey") or {}
    return RegisteredKeys(
        table_id=table_id,
        primary_key=tuple(str(column) for column in pk.get("columns") or ()),
        primary_key_source=pk.get("source"),
        foreign_keys=foreign_keys,
    )


def _verify_snapshot_binding(
    snapshot: Mapping[str, Any],
    *,
    approved: Any,
    evidence: KeyEvidence,
    manifest_candidate: Mapping[str, Any] | None,
) -> str:
    """Bind the publish to the exact discovery snapshot the scan produced.

    The snapshot must name the published version and granularity the evidence
    was verified against, its public columns must all survive into the
    approved projection (a renamed, retyped or dropped field is a contract
    change that needs its own review), and a recorded candidate from a
    DIFFERENT snapshot of the same version cannot inherit its approval — the
    new contract must be rescanned and re-reviewed. Returns the digest the
    candidate will cite.
    """
    digest = str(snapshot.get("contractDigest", ""))
    if not digest:
        raise BindingRefused(
            "discovery snapshot carries no contract digest",
            ["a publish must cite the exact immutable snapshot the scan recorded"],
        )
    if str(snapshot.get("publishedVersion", "")) != evidence.model_version:
        raise BindingRefused(
            "key evidence does not match the discovery snapshot's published version",
            [f"snapshot holds {snapshot.get('publishedVersion')!r}, evidence verified {evidence.model_version!r}"],
        )
    if snapshot.get("granularity") and evidence.granularity != str(snapshot["granularity"]):
        raise BindingRefused(
            "key evidence does not match the discovery snapshot's granularity",
            [f"snapshot holds {snapshot['granularity']!r}, evidence verified {evidence.granularity!r}"],
        )
    snapshot_columns = [str(column.get("name", "")) for column in snapshot.get("columns") or ()]
    missing = [column for column in snapshot_columns if column not in approved.columns]
    if missing:
        raise BindingRefused(
            "approved projection does not match the discovery snapshot",
            [f"{column} left the approved projection since the scan" for column in missing],
        )
    if manifest_candidate is not None and str(manifest_candidate.get("modelVersion", "")) == evidence.model_version:
        recorded_digest = str(manifest_candidate.get("discoveryDigest", ""))
        if recorded_digest and recorded_digest != digest:
            raise BindingRefused(
                "recorded approval references a different discovery snapshot",
                [
                    "the same model version changed checksum, columns or relations; "
                    "rescan and re-review the new contract before publishing"
                ],
            )
    return digest
