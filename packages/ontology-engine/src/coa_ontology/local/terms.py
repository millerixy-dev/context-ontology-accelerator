# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Business-term ownership, declaration type and cross-graph reference checks (VS01).

Design "命名图与业务概念": every business class and property is identified by its
**full IRI**, and in one release exactly one graph may *declare* it. Other graphs
may reference that IRI — the customer graph declares ``ex:placed`` whose range is
the ``ex:Order`` declared by the sales graph. Ownership is therefore decided by
full IRI only: two terms sharing a prefix may legitimately live in different
graphs, and nothing here ever groups terms by prefix or label.

Nothing is fetched. A reference to a vocabulary outside the release resolves only
against :data:`ALLOWED_EXTERNAL_NAMESPACES` and :data:`STANDARD_DATATYPES`; an
unregistered external IRI is a missing target, not a licence to dereference it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from rdflib import Graph, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

RDF_TYPE = RDF.type
RDFS_DOMAIN = RDFS.domain
RDFS_RANGE = RDFS.range
RDFS_SUBCLASS_OF = RDFS.subClassOf
RDFS_SUBPROPERTY_OF = RDFS.subPropertyOf


class TermKind(StrEnum):
    """What a business term is declared to be."""

    CLASS = "class"
    OBJECT_PROPERTY = "object-property"
    DATATYPE_PROPERTY = "datatype-property"
    ANNOTATION_PROPERTY = "annotation-property"


# The declaration types VS01 recognizes. A term's kind is decided by its
# rdf:type, never by which graph it sits in or by its label.
_DECLARATION_TYPES: dict[URIRef, TermKind] = {
    OWL.Class: TermKind.CLASS,
    OWL.ObjectProperty: TermKind.OBJECT_PROPERTY,
    OWL.DatatypeProperty: TermKind.DATATYPE_PROPERTY,
    OWL.AnnotationProperty: TermKind.ANNOTATION_PROPERTY,
}

_PROPERTY_KINDS = frozenset({TermKind.OBJECT_PROPERTY, TermKind.DATATYPE_PROPERTY, TermKind.ANNOTATION_PROPERTY})

# External vocabularies a release may reference without declaring them. This is a
# closed allowlist on purpose: "禁止自动联网解析依赖" means an unknown external IRI
# must fail as a missing target rather than be fetched or silently accepted.
ALLOWED_EXTERNAL_NAMESPACES: frozenset[str] = frozenset(
    {
        str(RDF),
        str(RDFS),
        str(OWL),
        str(XSD),
        "http://www.w3.org/2004/02/skos/core#",
        "http://purl.org/dc/terms/",
        "http://purl.org/dc/elements/1.1/",
        "http://www.w3.org/ns/shacl#",
    }
)

# Standard datatypes a datatype property may take as its range. Listed explicitly
# rather than by iterating the XSD namespace: iterating a DefinedNamespace walks
# every code point looking for defined terms, which is slow and warns for each
# undefined one.
_XSD_DATATYPE_NAMES = (
    "anyURI",
    "base64Binary",
    "boolean",
    "byte",
    "date",
    "dateTime",
    "dateTimeStamp",
    "decimal",
    "double",
    "duration",
    "float",
    "gDay",
    "gMonth",
    "gMonthDay",
    "gYear",
    "gYearMonth",
    "hexBinary",
    "int",
    "integer",
    "language",
    "long",
    "negativeInteger",
    "nonNegativeInteger",
    "nonPositiveInteger",
    "normalizedString",
    "positiveInteger",
    "short",
    "string",
    "time",
    "token",
    "unsignedByte",
    "unsignedInt",
    "unsignedLong",
    "unsignedShort",
)

STANDARD_DATATYPES: frozenset[str] = frozenset(
    {
        *(f"{XSD}{name}" for name in _XSD_DATATYPE_NAMES),
        str(RDF.langString),
        str(RDFS.Literal),
    }
)


class TermIssueCode(StrEnum):
    """Why a release failed term validation."""

    DUPLICATE_OWNERSHIP = "duplicate-ownership"
    CONFLICTING_DECLARATION = "conflicting-declaration"
    MISSING_TARGET = "missing-target"
    WRONG_TARGET_TYPE = "wrong-target-type"
    INVALID_REFERENCE = "invalid-reference"


@dataclass(frozen=True)
class TermIssue:
    """One validation failure, carrying enough to locate the offending graph and term."""

    code: TermIssueCode
    message: str
    term: str
    ontology_ids: tuple[str, ...] = ()

    def __str__(self) -> str:
        """Render the issue with its code, term, offending graphs and reason."""
        where = f" (graphs: {', '.join(self.ontology_ids)})" if self.ontology_ids else ""
        return f"[{self.code}] {self.term}{where}: {self.message}"


class TermValidationError(Exception):
    """A release failed term validation; every failure is reported, not just the first."""

    def __init__(self, issues: Iterable[TermIssue]) -> None:
        """Collect every failure and render them into the exception message.

        Args:
            issues: the failures found while validating one release.
        """
        self.issues: tuple[TermIssue, ...] = tuple(issues)
        super().__init__("; ".join(str(issue) for issue in self.issues))


@dataclass(frozen=True)
class TermReference:
    """One reference from a declared term to another IRI."""

    subject: str
    predicate: str
    target: str


@dataclass(frozen=True)
class GraphTerms:
    """The terms one graph declares and the references it makes.

    Attributes:
        ontology_id: the ontology this graph belongs to.
        graph_iri: the graph's stable named-graph IRI.
        declarations: full term IRI to every kind it is declared as in this graph.
            A term typed two ways keeps both kinds, so the conflict stays visible
            to validation instead of being resolved by iteration order.
        references: every domain / range / subClassOf / subPropertyOf reference.
    """

    ontology_id: str
    graph_iri: str
    declarations: Mapping[str, frozenset[TermKind]] = field(default_factory=dict)
    references: tuple[TermReference, ...] = ()


_REFERENCE_PREDICATES = frozenset({RDFS_DOMAIN, RDFS_RANGE, RDFS_SUBCLASS_OF, RDFS_SUBPROPERTY_OF})


def collect_terms(ontology_id: str, graph_iri: str, graph: Graph) -> GraphTerms:
    """Extract the declarations and references of one parsed graph.

    Blank nodes are not business terms — they carry no stable full IRI, so they
    are neither declared nor resolved here.

    Args:
        ontology_id: owning ontology ID.
        graph_iri: the graph's stable named-graph IRI.
        graph: a parsed single-graph Turtle document.

    Returns:
        The graph's declarations and references.
    """
    declarations: dict[str, set[TermKind]] = {}
    for subject in set(graph.subjects(RDF_TYPE, None)):
        if not isinstance(subject, URIRef):
            continue
        kinds = {
            _DECLARATION_TYPES[o]
            for o in graph.objects(subject, RDF_TYPE)
            if isinstance(o, URIRef) and o in _DECLARATION_TYPES
        }
        if kinds:
            declarations.setdefault(str(subject), set()).update(kinds)

    references: list[TermReference] = []
    for predicate in _REFERENCE_PREDICATES:
        for subject, target in graph.subject_objects(predicate):
            if not isinstance(subject, URIRef):
                continue
            references.append(
                TermReference(
                    subject=str(subject),
                    predicate=str(predicate),
                    target=str(target) if isinstance(target, URIRef) else "",
                )
            )

    return GraphTerms(
        ontology_id=ontology_id,
        graph_iri=graph_iri,
        declarations={term: frozenset(kinds) for term, kinds in declarations.items()},
        references=tuple(references),
    )


def _is_allowed_external(iri: str) -> bool:
    return any(iri.startswith(namespace) for namespace in ALLOWED_EXTERNAL_NAMESPACES)


def _is_standard_datatype(iri: str) -> bool:
    return iri in STANDARD_DATATYPES


def _expected_kind(predicate: str, subject_kinds: frozenset[TermKind]) -> TermKind | None:
    """Return the kind a reference target must have, or None when any declared term will do."""
    if predicate == str(RDFS_SUBCLASS_OF):
        return TermKind.CLASS
    if predicate == str(RDFS_SUBPROPERTY_OF):
        return None
    if predicate == str(RDFS_DOMAIN):
        return TermKind.CLASS
    if predicate == str(RDFS_RANGE):
        return TermKind.CLASS if TermKind.OBJECT_PROPERTY in subject_kinds else None
    return None


def validate_release_terms(graphs: Iterable[GraphTerms]) -> None:
    """Validate ownership, declaration type and cross-graph references of one release.

    Checks, in this order:

    1. **Ownership** — a term IRI may be declared by at most one graph.
    2. **Declaration type** — a term IRI may not be declared as two different kinds.
    3. **References** — every domain / range / subClassOf / subPropertyOf target
       must be declared in the release with a compatible kind, or be an allowed
       external vocabulary IRI / standard datatype.

    Args:
        graphs: the collected terms of every graph in the release.

    Raises:
        TermValidationError: one or more checks failed. Every failure is collected
            so the developer can locate all conflicting graphs and terms at once.
    """
    collected = list(graphs)
    issues: list[TermIssue] = []

    owners: dict[str, list[str]] = {}
    kinds: dict[str, set[TermKind]] = {}
    for entry in collected:
        for term, term_kinds in entry.declarations.items():
            owners.setdefault(term, []).append(entry.ontology_id)
            kinds.setdefault(term, set()).update(term_kinds)

    for term, ontology_ids in sorted(owners.items()):
        if len(ontology_ids) > 1:
            issues.append(
                TermIssue(
                    code=TermIssueCode.DUPLICATE_OWNERSHIP,
                    message=f"declared by {len(ontology_ids)} graphs; one release allows exactly one declaring graph",
                    term=term,
                    ontology_ids=tuple(sorted(ontology_ids)),
                )
            )
        if len(kinds[term]) > 1:
            issues.append(
                TermIssue(
                    code=TermIssueCode.CONFLICTING_DECLARATION,
                    message=f"declared as {', '.join(sorted(kinds[term]))}",
                    term=term,
                    ontology_ids=tuple(sorted(ontology_ids)),
                )
            )

    for entry in collected:
        for reference in entry.references:
            subject_kinds = entry.declarations.get(reference.subject, frozenset())
            if not reference.target:
                issues.append(
                    TermIssue(
                        code=TermIssueCode.INVALID_REFERENCE,
                        message=f"{reference.predicate} target is not an IRI",
                        term=reference.subject,
                        ontology_ids=(entry.ontology_id,),
                    )
                )
                continue

            declared_kinds = kinds.get(reference.target)
            if declared_kinds is None:
                if _is_standard_datatype(reference.target) or _is_allowed_external(reference.target):
                    continue
                issues.append(
                    TermIssue(
                        code=TermIssueCode.MISSING_TARGET,
                        message=(
                            f"{reference.predicate} points at an IRI no graph in this release declares "
                            "and which is not an allowed external vocabulary"
                        ),
                        term=reference.subject,
                        ontology_ids=(entry.ontology_id,),
                    )
                )
                continue

            if reference.predicate == str(RDFS_RANGE) and TermKind.DATATYPE_PROPERTY in subject_kinds:
                if not _is_standard_datatype(reference.target):
                    issues.append(
                        TermIssue(
                            code=TermIssueCode.WRONG_TARGET_TYPE,
                            message="a datatype property's range must be a standard datatype",
                            term=reference.subject,
                            ontology_ids=(entry.ontology_id,),
                        )
                    )
                continue

            expected = _expected_kind(reference.predicate, subject_kinds)
            if expected is not None and expected not in declared_kinds:
                issues.append(
                    TermIssue(
                        code=TermIssueCode.WRONG_TARGET_TYPE,
                        message=(
                            f"{reference.predicate} target is declared as "
                            f"{', '.join(sorted(declared_kinds))}, expected {expected}"
                        ),
                        term=reference.subject,
                        ontology_ids=(entry.ontology_id,),
                    )
                )
            elif reference.predicate == str(RDFS_SUBPROPERTY_OF) and not (declared_kinds & _PROPERTY_KINDS):
                issues.append(
                    TermIssue(
                        code=TermIssueCode.WRONG_TARGET_TYPE,
                        message="subPropertyOf target is not declared as a property",
                        term=reference.subject,
                        ontology_ids=(entry.ontology_id,),
                    )
                )

    if issues:
        raise TermValidationError(issues)


__all__ = [
    "ALLOWED_EXTERNAL_NAMESPACES",
    "STANDARD_DATATYPES",
    "GraphTerms",
    "TermIssue",
    "TermIssueCode",
    "TermKind",
    "TermReference",
    "TermValidationError",
    "collect_terms",
    "validate_release_terms",
]
