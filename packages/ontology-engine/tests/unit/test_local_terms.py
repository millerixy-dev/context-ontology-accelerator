# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for single-graph Turtle parsing and release-time term validation.

Covers tasks 2.1 and 2.6 of openspec/changes/vs01-neo4j-model-discovery: a local
command validates the business domain and parses one Turtle document per graph,
malformed RDF and unregistered external dependencies cannot reach a published
revision, and term ownership / declaration type / cross-graph references are
checked by full IRI before a release may be published.

Everything runs offline against in-memory documents: no network, no login, no
cloud authorization.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local.graphs import (
    DEFAULT_GRAPH_BASE,
    OntologyParseError,
    graph_iri_for,
    parse_single_graph,
)
from coa_ontology.local.terms import (
    TermIssueCode,
    TermKind,
    TermValidationError,
    collect_terms,
    validate_release_terms,
)
from rdflib.namespace import OWL

from .vs01_fixtures import (
    CUSTOMER_V1,
    ONTOLOGY_IDS,
    RELEASE_A_SOURCES,
    RELEASE_B_SOURCES,
    RELEASE_C_SOURCES,
    SALES_V1,
    SALES_V2,
)

DOMAIN = "retail"


def build(sources: dict[str, str]):
    """Parse every graph of a release and collect its terms."""
    return [
        collect_terms(ontology_id, graph_iri_for(DOMAIN, ontology_id), parse_single_graph(turtle))
        for ontology_id, turtle in sources.items()
    ]


# ── graph IRI resolution ─────────────────────────────────────────────────────


def test_graph_iri_is_derived_from_domain_and_ontology():
    assert graph_iri_for("retail", "sales") == "https://coa.local/retail/sales"
    assert graph_iri_for("retail", "customer") == "https://coa.local/retail/customer"


def test_graph_iri_percent_encodes_urn_ontology_id():
    """A URN is a valid business ID and becomes one encoded graph segment."""
    assert graph_iri_for("retail", "urn:sales:order:live") == "https://coa.local/retail/urn%3Asales%3Aorder%3Alive"


def test_graph_iri_carries_no_revision():
    """A new revision must not move the graph's name."""
    assert "v1" not in graph_iri_for("retail", "sales")
    assert "v2" not in graph_iri_for("retail", "sales")


def test_graph_iri_differs_per_domain():
    assert graph_iri_for("retail", "sales") != graph_iri_for("logistics", "sales")


@pytest.mark.parametrize("bad", [".", "..", "a/b", "../escape", "a\\b", "", "retail/../other"])
def test_illegal_segments_are_rejected(bad):
    with pytest.raises(ValueError):
        graph_iri_for(bad, "sales")
    with pytest.raises(ValueError):
        graph_iri_for("retail", bad)


def test_graph_base_is_controlled():
    """The base is a fixed constant, not an environment lookup."""
    assert DEFAULT_GRAPH_BASE == "https://coa.local"


# ── single-graph parsing ─────────────────────────────────────────────────────


def test_parse_returns_the_document_triples():
    graph = parse_single_graph(SALES_V1)
    subjects = {str(s) for s in graph.subjects()}
    assert "https://example.org/sales#Order" in subjects
    assert "https://example.org/sales#Line" in subjects


@pytest.mark.parametrize(
    "malformed",
    [
        "@prefix ex: <https://e/> . ex:a ex:b",  # truncated statement
        "this is not turtle at all",
        '<> <#p> "unterminated',
    ],
)
def test_malformed_turtle_is_rejected(malformed):
    with pytest.raises(OntologyParseError):
        parse_single_graph(malformed)


def test_parse_error_does_not_leak_a_parser_type():
    """rdflib raises unrelated types; the caller sees one normalized error."""
    with pytest.raises(OntologyParseError) as excinfo:
        parse_single_graph("this is not turtle at all")
    assert "Not well-formed Turtle" in str(excinfo.value)


def test_external_import_is_never_dereferenced():
    """An owl:imports stays a plain IRI: nothing is fetched to parse the document."""
    turtle = """\
@prefix ex:  <https://example.org/sales#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

<https://coa.local/retail/sales> a owl:Ontology ;
    owl:imports <https://unregistered.example.org/remote> .

ex:Order a owl:Class .
"""
    graph = parse_single_graph(turtle)

    # Exactly the three triples the document states: the ontology type, the import
    # and ex:Order's class type. A dereferenced import would have added triples
    # from the remote vocabulary, or raised on the fetch.
    assert len(graph) == 3
    imports = list(graph.objects(None, OWL.imports))
    assert [str(i) for i in imports] == ["https://unregistered.example.org/remote"]


def test_unregistered_external_reference_fails_validation():
    """A reference to an unregistered external vocabulary is a missing target."""
    turtle = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:Order a owl:Class ;
    rdfs:subClassOf <https://unregistered.example.org/remote#Thing> .
"""
    terms = [collect_terms("sales", graph_iri_for(DOMAIN, "sales"), parse_single_graph(turtle))]
    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)
    assert excinfo.value.issues[0].code is TermIssueCode.MISSING_TARGET


# ── release A and B validate ─────────────────────────────────────────────────


def test_release_a_validates():
    validate_release_terms(build(RELEASE_A_SOURCES))


def test_release_b_validates():
    validate_release_terms(build(RELEASE_B_SOURCES))


def test_release_a_declares_the_four_graphs():
    terms = build(RELEASE_A_SOURCES)
    assert [t.ontology_id for t in terms] == list(ONTOLOGY_IDS)
    assert [t.graph_iri for t in terms] == [graph_iri_for(DOMAIN, oid) for oid in ONTOLOGY_IDS]


def test_cross_graph_reference_is_accepted():
    """ex:placed is declared by customer; its range ex:Order is declared by sales."""
    terms = {t.ontology_id: t for t in build(RELEASE_A_SOURCES)}
    assert "https://example.org/sales#placed" in terms["customer"].declarations
    assert "https://example.org/sales#Order" in terms["sales"].declarations
    assert "https://example.org/sales#Order" not in terms["customer"].declarations


def test_b_adds_a_class_and_a_property_to_sales_only():
    a = {t.ontology_id: t for t in build(RELEASE_A_SOURCES)}
    b = {t.ontology_id: t for t in build(RELEASE_B_SOURCES)}

    assert "https://example.org/sales#Return" not in a["sales"].declarations
    assert "https://example.org/sales#Return" in b["sales"].declarations
    assert "https://example.org/sales#returnReason" in b["sales"].declarations

    for unchanged in ("customer", "product", "supplier"):
        assert a[unchanged].declarations == b[unchanged].declarations


def test_b_removes_the_a_only_test_annotation():
    a_annotations = parse_single_graph(SALES_V1)
    b_annotations = parse_single_graph(SALES_V2)
    marker = "VS01 fixture annotation, removed in v2"
    assert any(marker in str(o) for _, _, o in a_annotations)
    assert not any(marker in str(o) for _, _, o in b_annotations)


# ── the invalid candidate C ──────────────────────────────────────────────────


def test_release_c_is_rejected_with_a_locatable_issue():
    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(build(RELEASE_C_SOURCES))

    issues = excinfo.value.issues
    assert len(issues) == 1
    assert issues[0].code is TermIssueCode.MISSING_TARGET
    assert issues[0].term == "https://example.org/sales#placed"
    assert issues[0].ontology_ids == ("customer",)


# ── ownership is decided by full IRI, never by prefix ────────────────────────


def test_same_prefix_different_iri_may_live_in_different_graphs():
    """Two terms sharing ex: legitimately belong to different graphs."""
    terms = {t.ontology_id: t for t in build(RELEASE_A_SOURCES)}
    assert "https://example.org/sales#Customer" in terms["customer"].declarations
    assert "https://example.org/sales#Order" in terms["sales"].declarations
    assert "https://example.org/sales#Product" in terms["product"].declarations
    assert "https://example.org/sales#Supplier" in terms["supplier"].declarations
    validate_release_terms(list(terms.values()))


def test_duplicate_ownership_across_graphs_is_rejected():
    """Two graphs declaring the same full IRI is a conflict, whatever the prefix."""
    duplicate = """\
@prefix ex:  <https://example.org/sales#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

ex:Order a owl:Class .
"""
    terms = build(RELEASE_A_SOURCES)
    terms.append(collect_terms("orders", graph_iri_for(DOMAIN, "orders"), parse_single_graph(duplicate)))

    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)

    duplicate_issues = [i for i in excinfo.value.issues if i.code is TermIssueCode.DUPLICATE_OWNERSHIP]
    assert len(duplicate_issues) == 1
    assert duplicate_issues[0].term == "https://example.org/sales#Order"
    assert set(duplicate_issues[0].ontology_ids) == {"sales", "orders"}


def test_conflicting_declaration_inside_one_graph_is_rejected():
    """A term typed as both a class and a property cannot be published."""
    conflicted = """\
@prefix ex:  <https://example.org/sales#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

ex:Thing a owl:Class , owl:ObjectProperty .
"""
    terms = [collect_terms("sales", graph_iri_for(DOMAIN, "sales"), parse_single_graph(conflicted))]

    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)

    assert excinfo.value.issues[0].code is TermIssueCode.CONFLICTING_DECLARATION
    assert excinfo.value.issues[0].term == "https://example.org/sales#Thing"


def test_changing_a_class_into_a_property_is_rejected():
    """Spec: turning ex:Order into a property while ex:placed points at it fails."""
    as_property = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:Order a owl:ObjectProperty ;
    rdfs:domain ex:Customer ;
    rdfs:range ex:Line .
"""
    sources = dict(RELEASE_A_SOURCES)
    sources["sales"] = as_property
    # customer still declares ex:Customer, so the domain resolves; the range target
    # ex:Line is now missing because sales no longer declares it as a class.
    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(build(sources))

    codes = {i.code for i in excinfo.value.issues}
    assert TermIssueCode.WRONG_TARGET_TYPE in codes


# ── target types ─────────────────────────────────────────────────────────────


def test_object_property_range_must_be_a_class():
    turtle = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:Customer a owl:Class .
ex:amount a owl:DatatypeProperty .
ex:placed a owl:ObjectProperty ;
    rdfs:domain ex:Customer ;
    rdfs:range ex:amount .
"""
    terms = [collect_terms("sales", graph_iri_for(DOMAIN, "sales"), parse_single_graph(turtle))]

    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)

    wrong = [i for i in excinfo.value.issues if i.code is TermIssueCode.WRONG_TARGET_TYPE]
    assert wrong and wrong[0].term == "https://example.org/sales#placed"


def test_datatype_property_range_must_be_a_standard_datatype():
    turtle = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:Customer a owl:Class .
ex:amount a owl:DatatypeProperty ;
    rdfs:domain ex:Customer ;
    rdfs:range ex:Customer .
"""
    terms = [collect_terms("sales", graph_iri_for(DOMAIN, "sales"), parse_single_graph(turtle))]

    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)

    wrong = [i for i in excinfo.value.issues if i.code is TermIssueCode.WRONG_TARGET_TYPE]
    assert wrong and wrong[0].term == "https://example.org/sales#amount"


@pytest.mark.parametrize(
    "datatype",
    ["xsd:string", "xsd:integer", "xsd:date", "xsd:decimal", "xsd:boolean", "xsd:dateTime"],
)
def test_standard_datatypes_are_allowed_as_a_range(datatype):
    turtle = f"""\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

ex:Customer a owl:Class .
ex:amount a owl:DatatypeProperty ;
    rdfs:domain ex:Customer ;
    rdfs:range {datatype} .
"""
    terms = [collect_terms("sales", graph_iri_for(DOMAIN, "sales"), parse_single_graph(turtle))]
    validate_release_terms(terms)


def test_allowed_external_vocabulary_may_be_referenced():
    turtle = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .

ex:Customer a owl:Class ;
    rdfs:subClassOf skos:Concept .
"""
    terms = [collect_terms("customer", graph_iri_for(DOMAIN, "customer"), parse_single_graph(turtle))]
    validate_release_terms(terms)


# ── declared kinds ───────────────────────────────────────────────────────────


def test_declared_kinds_are_read_from_rdf_type():
    terms = {t.ontology_id: t for t in build(RELEASE_A_SOURCES)}

    assert terms["customer"].declarations["https://example.org/sales#Customer"] == frozenset({TermKind.CLASS})
    assert terms["customer"].declarations["https://example.org/sales#placed"] == frozenset({TermKind.OBJECT_PROPERTY})
    assert terms["customer"].declarations["https://example.org/sales#customerId"] == frozenset(
        {TermKind.DATATYPE_PROPERTY}
    )


def test_every_failure_is_reported_not_just_the_first():
    """A developer must be able to locate all conflicting graphs and terms at once."""
    duplicate = """\
@prefix ex:  <https://example.org/sales#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

ex:Order a owl:Class .
ex:Product a owl:Class .
"""
    terms = build(RELEASE_A_SOURCES)
    terms.append(collect_terms("orders", graph_iri_for(DOMAIN, "orders"), parse_single_graph(duplicate)))

    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)

    duplicated = {i.term for i in excinfo.value.issues if i.code is TermIssueCode.DUPLICATE_OWNERSHIP}
    assert duplicated == {"https://example.org/sales#Order", "https://example.org/sales#Product"}


def test_issue_names_the_offending_graphs():
    terms = build(RELEASE_C_SOURCES)
    with pytest.raises(TermValidationError) as excinfo:
        validate_release_terms(terms)
    assert excinfo.value.issues[0].ontology_ids == ("customer",)


def test_customer_fixture_is_the_cross_graph_case():
    """Guards the fixture: ex:placed's range really is declared elsewhere."""
    terms = {t.ontology_id: t for t in build(RELEASE_A_SOURCES)}
    ranges = [r for r in terms["customer"].references if r.subject == "https://example.org/sales#placed"]
    assert {r.predicate for r in ranges} == {
        "http://www.w3.org/2000/01/rdf-schema#domain",
        "http://www.w3.org/2000/01/rdf-schema#range",
    }
    assert "https://example.org/sales#Order" in {r.target for r in ranges}
    assert CUSTOMER_V1  # the fixture text itself is the source of truth
