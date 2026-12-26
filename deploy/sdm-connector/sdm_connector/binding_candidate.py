# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Candidate verification for SDM ontology binding (VS-SDM-03, publish phase).

After the native key editor holds the approved pair and the steward approved
the catalog, :func:`verify_candidate_binding` re-reads the APPROVED projection
and confirms the verified candidate still holds — key columns visible, the
staged pair unchanged by review, and the model version consistent with the
recorded binding. Induction then runs over that projection; the artifacts are
checked with :func:`verify_subject_template`, :func:`verify_subject_minting`
and :func:`verify_business_properties` BEFORE anything is deployed: the
subject template must be the composite key in order (no first-column
fallback), the material rows must mint one subject per key (the array
expansion must not merge them), and every approved column the vocabulary needs
must have a property bound to the induced class.

These checks run on reused proposals too — a structural-fingerprint match only
saves induction work; the key, projection and version gates always run.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from coa_common import sql_ident
from coa_ontology.inducer.strategies.base import to_camel, to_pascal
from rdflib import OWL, RDF, RDFS, Graph, Namespace, URIRef

from sdm_connector.binding_evidence import BindingRefused, KeyEvidence

_TEMPLATE_PLACEHOLDER = re.compile(r'\{"([^"]+)"\}')

_RR = "http://www.w3.org/ns/r2rml#"


@dataclass(frozen=True)
class InductionArtifacts:
    """What one induction run (or proposal reuse) handed back."""

    proposal_id: str
    structural_fingerprint: str
    ontology_turtle: str
    r2rml_turtle: str
    duplicate_of: str | None = None

    @property
    def reused(self) -> bool:
        """True when an accepted proposal with the same structure was reused."""
        return self.duplicate_of is not None


@dataclass(frozen=True)
class BindingCandidate:
    """A verified, deployable binding candidate — the manifest's record shape."""

    code: str
    model_version: str
    table_id: str
    primary_key: tuple[str, ...]
    foreign_keys: tuple[dict[str, Any], ...]
    proposal_id: str
    structural_fingerprint: str
    reused: bool
    ontology_prefix: str
    subject_template: str
    approved_columns: tuple[str, ...]
    release: str


@dataclass(frozen=True)
class ApprovedTable:
    """One table as the approved catalog projects it."""

    table_id: str
    name: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    primary_key_source: str | None
    foreign_keys: tuple[dict[str, Any], ...]


def approved_table(catalog: Mapping[str, Any], table_name: str) -> ApprovedTable:
    """Extract one table from the approved-only catalog projection.

    The catalog already gates tables and columns on approval, so absence IS
    the refusal: a table the steward rejected (or a source whose catalog is
    empty) simply is not there.
    """
    for database in catalog.get("databases") or []:
        for table in database.get("tables") or []:
            if str(table.get("name", "")) != table_name:
                continue
            primary_key = table.get("primaryKey") or {}
            return ApprovedTable(
                table_id=str(table.get("fullyQualifiedName") or f"{database.get('name', '')}.{table_name}"),
                name=table_name,
                columns=tuple(str(column.get("name", "")) for column in table.get("columns") or []),
                primary_key=tuple(str(column) for column in primary_key.get("columns") or ()),
                primary_key_source=primary_key.get("source"),
                foreign_keys=tuple(dict(fk) for fk in table.get("foreignKeys") or ()),
            )
    raise BindingRefused(
        "table is not in the approved catalog projection",
        [f"{table_name} is absent (unapproved tables and columns are filtered out)"],
    )


def verify_candidate_binding(
    evidence: KeyEvidence,
    approved: ApprovedTable,
    *,
    manifest_candidate: Mapping[str, Any] | None,
) -> None:
    """Re-check the verified candidate against the approved projection.

    Three gates, all re-run even when induction reused an existing proposal:
    every key column must still be approved-visible (the scan-time projection
    and the catalog can drift apart), the staged pair must have survived
    review unchanged (the steward may have edited keys since), and a recorded
    binding must agree on the model version it was verified against.
    """
    hidden = [column for column in evidence.candidate_columns if column not in approved.columns]
    if hidden:
        raise BindingRefused(
            "key columns are not in the approved catalog projection",
            [f"{column} is not an approved column of {approved.table_id}" for column in hidden],
        )
    if tuple(approved.primary_key) != tuple(evidence.candidate_columns):
        raise BindingRefused(
            "approved primary key does not match the verified candidate",
            [f"catalog holds {list(approved.primary_key)}, candidate is {list(evidence.candidate_columns)}"],
        )
    if manifest_candidate is not None:
        recorded_version = str(manifest_candidate.get("modelVersion", ""))
        if recorded_version and recorded_version != evidence.model_version:
            raise BindingRefused(
                "binding manifest records a different model version",
                [f"manifest holds {recorded_version}, candidate was verified against {evidence.model_version}"],
            )


def _bare_table_name(literal: str) -> str:
    """The table a ``rr:tableName`` literal addresses.

    The builder emits SQL-delimited identifiers (``sql_ident``), bare for a
    unique name and ``"schema"."table"`` when datasources share one — so the
    delimiting quotes are stripped and the last dotted segment compared.
    """
    return literal.replace('"', "").rsplit(".", 1)[-1]


def extract_subject_template(r2rml_graph: Graph, *, table_name: str) -> str | None:
    """The subject template of the table's TriplesMap, found via its rr:tableName."""
    for tmap in set(r2rml_graph.subjects(None, None)):
        table_literal = None
        for logical_table in r2rml_graph.objects(tmap, URIRef(f"{_RR}logicalTable")):
            for name in r2rml_graph.objects(logical_table, URIRef(f"{_RR}tableName")):
                table_literal = name
        if table_literal is None or _bare_table_name(str(table_literal)) != table_name:
            continue
        for subject_map in r2rml_graph.objects(tmap, URIRef(f"{_RR}subjectMap")):
            for template in r2rml_graph.objects(subject_map, URIRef(f"{_RR}template")):
                return str(template)
    return None


def verify_subject_template(
    template: str | None,
    *,
    ontology_prefix: str,
    table_name: str,
    candidate_columns: Sequence[str],
) -> str:
    """The template must mint subjects from the verified composite, in order.

    The native builder joins every PK column (``{prefix}{table}/{"col1"}/
    {"col2"}``); anything else — a reordered pair, a single hub column, the
    first-column fallback — would fuse or split the material rows and is
    refused here before deployment.
    """
    expected_tail = "/".join(f"{{{sql_ident(column)}}}" for column in candidate_columns)
    expected = f"{ontology_prefix}{table_name}/{expected_tail}"
    if template is None:
        raise BindingRefused("R2RML mapping has no subject template for the table", [f"expected {expected}"])
    if template != expected:
        raise BindingRefused(
            "subject template does not mint subjects from the verified composite key",
            [f"expected {expected}, mapping holds {template}"],
        )
    return template


def mint_subjects(template: str, rows: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Apply the R2RML template to each authorized result row."""
    subjects: list[str] = []
    for index, row in enumerate(rows):
        subject = template
        for column in _TEMPLATE_PLACEHOLDER.findall(template):
            if column not in row:
                raise BindingRefused(
                    "subject template references a column the evidence rows lack",
                    [f"row {index} lacks {column}"],
                )
            subject = subject.replace(f'{{"{column}"}}', str(row[column]))
        subjects.append(subject)
    return tuple(subjects)


def verify_subject_minting(subjects: Sequence[str], evidence: KeyEvidence) -> None:
    """One distinct subject per distinct verified key — the array must not merge.

    The S00017H expansion puts two materials under one Hub id: a template that
    mints both rows into one subject (or splits one key into two) contradicts
    the evidence the key was accepted on.
    """
    distinct_subjects = len(set(subjects))
    if distinct_subjects != evidence.distinct_keys:
        raise BindingRefused(
            "subject minting does not match the verified key cardinality",
            [
                f"{len(subjects)} rows minted {distinct_subjects} distinct subjects, "
                f"evidence verified {evidence.distinct_keys} distinct keys"
            ],
        )


def verify_business_properties(
    ontology_graph: Graph,
    *,
    ontology_prefix: str,
    table_name: str,
    expected_columns: Collection[str],
) -> None:
    """Every approved column the vocabulary needs must bind to the induced class.

    The property IRIs follow the ``table_to_ontology`` naming scheme
    (``{prefix}{camel(table)}_{camel(column)}`` with ``rdfs:domain`` the class
    ``{prefix}{Pascal(table)}``); a reused proposal induced from an older,
    narrower projection is caught here because its property set is missing.
    """
    namespace = Namespace(ontology_prefix)
    class_iri = namespace[to_pascal(table_name)]
    property_local_base = to_camel(table_name)
    missing: list[str] = []
    for column in expected_columns:
        property_iri = namespace[f"{property_local_base}_{to_camel(column)}"]
        types = set(ontology_graph.objects(property_iri, RDF.type))
        if not types & {OWL.DatatypeProperty, OWL.ObjectProperty}:
            missing.append(f"{column}: no property {property_iri}")
            continue
        if (property_iri, RDFS.domain, class_iri) not in ontology_graph:
            missing.append(f"{column}: {property_iri} does not bind to {class_iri}")
    if missing:
        raise BindingRefused(
            "induced ontology does not map every approved column the vocabulary needs",
            missing,
        )
