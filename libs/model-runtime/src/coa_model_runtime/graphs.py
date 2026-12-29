# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Named-graph IRI resolution and single-graph Turtle parsing (VS01).

Design "命名图与业务概念": the server derives a graph IRI from a controlled
base, the registered domain key and the ontology ID encoded as a single path
segment. The IRI stays stable across revisions, carries no version number and
is never taken from the caller. Import, export and deployment all resolve the
name through this module, so they cannot disagree about which graph they mean.

Parsing is deliberately hermetic: a document is parsed from memory against an
explicit base IRI, and nothing is ever fetched. An ``owl:imports`` or a remote
vocabulary reference therefore cannot reach a published revision, which is what
task 2.1 requires of an external dependency.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from coa_common import validate_namespace_name
from rdflib import OWL, RDF, RDFS, Graph

# Controlled base for every VS01 named graph. Design's registration example
# uses https://coa.local/retail/sales, so the base is fixed rather than read
# from the environment: a deployment must not be able to point two domains at
# the same graph by changing a variable.
DEFAULT_GRAPH_BASE = "https://coa.local"

TURTLE_FORMAT = "turtle"


class OntologyParseError(Exception):
    """A Turtle document could not be parsed into a single RDF graph."""


def _validate_ontology_segment(ontology_id: str) -> None:
    """Accept any non-empty business ID that stays one encoded path segment."""
    if (
        not isinstance(ontology_id, str)
        or not ontology_id
        or ontology_id in {".", ".."}
        or "/" in ontology_id
        or "\\" in ontology_id
    ):
        raise ValueError(f"Invalid ontology id segment {ontology_id!r}")


def graph_iri_for(domain_key: str, ontology_id: str, *, base: str = DEFAULT_GRAPH_BASE) -> str:
    """Return the stable named-graph IRI of one ontology inside one domain.

    Args:
        domain_key: registered local domain key. Must be a safe single path segment.
        ontology_id: business ontology identifier inside the domain. It may be
            a URN; it is percent-encoded so it stays one path segment.
        base: controlled graph base. Defaults to :data:`DEFAULT_GRAPH_BASE`.

    Returns:
        ``<base>/<domain_key>/<ontology_id>``. The IRI carries no revision, so a
        new revision replaces the graph's content without moving the name.

    Raises:
        ValueError: either segment is not a safe single path segment.
    """
    validate_namespace_name(domain_key)
    _validate_ontology_segment(ontology_id)
    return f"{base.rstrip('/')}/{domain_key}/{quote(ontology_id, safe='')}"


def parse_single_graph(data: str | bytes, *, base_iri: str = DEFAULT_GRAPH_BASE) -> Graph:
    """Parse one Turtle document into a single RDF graph, offline.

    The document is parsed from memory against *base_iri*; no remote resource is
    resolved, so an ``owl:imports`` or an absolute vocabulary reference is kept
    as a plain IRI and can never be dereferenced into the published revision.

    Args:
        data: Turtle source text or bytes.
        base_iri: base used to resolve any relative IRI in the document.

    Returns:
        The parsed graph.

    Raises:
        OntologyParseError: the document is not well-formed Turtle. rdflib
            reports malformed input through several unrelated exception types
            (``BadSyntax``, ``IndexError``, ``AssertionError``), so every
            failure is normalized here rather than leaking a parser detail.
    """
    graph = Graph()
    try:
        graph.parse(data=data, format=TURTLE_FORMAT, publicID=base_iri)
    except Exception as exc:  # noqa: BLE001 - rdflib raises unrelated types for malformed input
        raise OntologyParseError(f"Not well-formed Turtle: {type(exc).__name__}: {exc}") from exc
    return graph


def project_schema(terms: dict[str, dict[str, set[str]]]) -> dict[str, dict[str, Any]]:
    """Project the same class/property contract from either read backend."""

    def describe(uri: str, facts: dict[str, set[str]]) -> dict[str, str]:
        item = {"uri": uri, "label": min(facts.get(str(RDFS.label), {uri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]}))}
        for predicate, key in ((RDFS.comment, "description"), (RDFS.range, "range")):
            if values := facts.get(str(predicate)):
                item[key] = min(values)
        return item

    classes: dict[str, dict[str, Any]] = {}
    for uri, facts in sorted(terms.items()):
        if str(OWL.Class) in facts.get(str(RDF.type), set()):
            item = describe(uri, facts)
            if parents := facts.get(str(RDFS.subClassOf)):
                item["parentClass"] = min(parents)
            classes[uri] = {**item, "properties": []}
    properties = {str(OWL.ObjectProperty), str(OWL.DatatypeProperty)}
    for uri, facts in sorted(terms.items()):
        if properties.intersection(facts.get(str(RDF.type), set())):
            for domain in facts.get(str(RDFS.domain), set()):
                if domain in classes:
                    classes[domain]["properties"].append(describe(uri, facts))
    return classes


__all__ = [
    "project_schema",
    "DEFAULT_GRAPH_BASE",
    "TURTLE_FORMAT",
    "OntologyParseError",
    "graph_iri_for",
    "parse_single_graph",
]
