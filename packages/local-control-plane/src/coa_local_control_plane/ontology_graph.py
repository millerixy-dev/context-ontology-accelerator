# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task-status polling and the read-only snapshot graph adapter (task 3.6).

Two read surfaces, both served offline from the one storage binding:

- **Ingest status** mirrors the D2 semantics: the task row is read through
  the native path and its real state is reported verbatim — a dependency
  outage surfaces as 503, never as a fabricated ``failed``. A job id that
  does not exist, or belongs to another ontology in the same namespace, is a
  404 that leaks nothing.
- **Graph reads** never touch an online triple store. The registered,
  digest-verified snapshot is parsed with :func:`parse_single_graph` (the
  3.4-governed content), and the projection reuses the native shapes: the
  overview groups classes / object properties / datatype properties with
  independent totals and paging, ``sample`` returns a bounded taxonomy seed
  without properties, and the class lookup builds the ``GraphVertex`` shape
  (types, labels, comments, edges) from the snapshot triples — including the
  property edges whose domain or range is the class. A same-domain same-IRI
  ambiguity must be resolved by naming the registration.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from coa_model_runtime.graphs import DEFAULT_GRAPH_BASE, parse_single_graph
from rdflib import OWL, RDF, RDFS, Graph, URIRef
from rdflib.namespace import SKOS

_RESULT_KEY_ORDER = ("jobId", "ontologyId", "status", "error", "result")

_KIND_CLASS = "class"
_KIND_OBJECT_PROPERTY = "object-property"
_KIND_DATATYPE_PROPERTY = "datatype-property"


class GraphReadError(Exception):
    """A caller-safe read failure ("not_found" | "ambiguous" | "unavailable")."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which caller-safe reason applies."""
        super().__init__(message)
        self.kind = kind


def graph_iri_for(namespace: str, ontology_id: str) -> str:
    """The stable local graph name for one registered ontology (offline)."""
    return f"{DEFAULT_GRAPH_BASE}/{namespace}/{quote(ontology_id, safe='')}"


# ----------------------------------------------------------------------
# Ingest status: D2 semantics


def read_ingest_status(storage: Any, namespace: str, ontology_id: str, job_id: str) -> dict[str, Any]:
    """The task's real state, verbatim; storage failures propagate (503 upstream).

    A missing row — or a row for another ontology in the same namespace — is
    a 404 that does not confirm which of the two failed, and the terminal
    ``failed`` is only ever the row's own state, never a fabricated one.
    """
    task = storage.get_task(job_id, namespace)
    if task is None or task.get("ontology_id") != ontology_id:
        raise GraphReadError("not_found", f"No ingest job {job_id!r} for ontology {ontology_id!r}.")
    result = task.get("result")
    payload: dict[str, Any] = {
        "jobId": job_id,
        "ontologyId": ontology_id,
        "status": task.get("status"),
    }
    if task.get("error"):
        payload["error"] = task["error"]
    if isinstance(result, dict):
        class_count = result.get("classCount")
        # DynamoDB returns numeric attributes as Decimal; the gate serializes
        # this payload with JSONResponse, which cannot encode Decimal. Status
        # reads must stay stable from pending through the terminal result.
        if class_count is not None:
            class_count = int(class_count)
        payload["result"] = {
            "ontologyId": ontology_id,
            "classCount": class_count,
            "embeddingCount": 0,  # the local executor never fabricates vector counts
        }
    return payload


# ----------------------------------------------------------------------
# Snapshot-backed read-only graph projection


def _first_literal(graph: Graph, subject: URIRef, predicate: URIRef) -> str | None:
    for value in graph.objects(subject, predicate):
        return str(value)
    return None


def _load_registration_snapshot(storage: Any, namespace: str, registration: dict[str, Any]) -> Graph:
    """Parse the registered snapshot offline; a broken snapshot is a hard error."""
    snapshot_key = registration.get("snapshotKey")
    if not snapshot_key:
        raise GraphReadError("unavailable", "The registration carries no snapshot reference.")
    content = storage.get_snapshot(str(snapshot_key))
    try:
        return parse_single_graph(content)
    except Exception as error:  # OntologyParseError — a digest-verified snapshot must parse
        raise GraphReadError("unavailable", f"The registered snapshot failed to parse: {error}") from error


def _registration_for(storage: Any, namespace: str, ontology_id: str) -> dict[str, Any]:
    registration = storage.get_registration(namespace, ontology_id)
    if registration is None or registration.get("parseStatus") != "loaded":
        raise GraphReadError("not_found", f"No registered ontology {ontology_id!r} in this namespace.")
    return registration


def read_overview(
    storage: Any,
    namespace: str,
    ontology_id: str,
    *,
    limit: int | None = None,
    offset: int = 0,
    sample: bool = False,
) -> dict[str, Any]:
    """The native overview shape, projected from the snapshot (never the registry)."""
    registration = _registration_for(storage, namespace, ontology_id)
    graph = _load_registration_snapshot(storage, namespace, registration)

    classes: list[dict[str, Any]] = []
    object_properties: list[dict[str, Any]] = []
    datatype_properties: list[dict[str, Any]] = []
    class_iris: set[str] = set()

    for subject in set(graph.subjects(RDF.type, OWL.Class)):
        if not isinstance(subject, URIRef):
            continue
        class_iris.add(str(subject))
        classes.append(
            {
                "uri": str(subject),
                "label": _first_literal(graph, subject, RDFS.label),
                "comment": _first_literal(graph, subject, RDFS.comment),
                "subClassOf": sorted(str(o) for o in graph.objects(subject, RDFS.subClassOf)),
            }
        )
    classes.sort(key=lambda c: c["uri"])

    for prop_type, bucket in ((OWL.ObjectProperty, object_properties), (OWL.DatatypeProperty, datatype_properties)):
        for subject in set(graph.subjects(RDF.type, prop_type)):
            if not isinstance(subject, URIRef):
                continue
            domain = _first_literal(graph, subject, RDFS.domain)
            range_ = _first_literal(graph, subject, RDFS.range)
            bucket.append(
                {
                    "uri": str(subject),
                    "label": _first_literal(graph, subject, RDFS.label),
                    "domain": domain,
                    "range": range_,
                }
            )
        bucket.sort(key=lambda p: p["uri"])

    if sample:
        # The bounded taxonomy seed: a few root classes, no properties.
        roots = [c for c in classes if not any(parent in class_iris for parent in c["subClassOf"])]
        return {
            "ontologyId": ontology_id,
            "namespace": namespace,
            "graphUri": graph_iri_for(namespace, ontology_id),
            "classes": roots[:5],
            "objectProperties": [],
            "datatypeProperties": [],
            "totalClasses": len(classes),
            "totalObjectProperties": 0,
            "totalDatatypeProperties": 0,
        }

    def _page(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return items[offset : offset + limit] if limit is not None else items[offset:]

    return {
        "ontologyId": ontology_id,
        "namespace": namespace,
        "graphUri": graph_iri_for(namespace, ontology_id),
        "classes": _page(classes),
        "objectProperties": _page(object_properties),
        "datatypeProperties": _page(datatype_properties),
        "totalClasses": len(classes),
        "totalObjectProperties": len(object_properties),
        "totalDatatypeProperties": len(datatype_properties),
    }


def _vertex_kind(graph: Graph, subject: URIRef) -> str:
    if (subject, RDF.type, OWL.ObjectProperty) in graph:
        return _KIND_OBJECT_PROPERTY
    if (subject, RDF.type, OWL.DatatypeProperty) in graph:
        return _KIND_DATATYPE_PROPERTY
    return _KIND_CLASS


def _neighbor_kind(graph: Graph, node: Any) -> str:
    if not isinstance(node, URIRef):
        return "literal"
    if (node, RDF.type, OWL.ObjectProperty) in graph:
        return _KIND_OBJECT_PROPERTY
    if (node, RDF.type, OWL.DatatypeProperty) in graph:
        return _KIND_DATATYPE_PROPERTY
    if (node, RDF.type, OWL.Class) in graph:
        return _KIND_CLASS
    return "unknown"


def _schema_edge(graph: Graph, predicate: URIRef, value: Any, direction: str) -> dict[str, Any]:
    """One native GraphVertex edge, shared by direct and property-derived edges."""
    return {
        "predicate": str(predicate),
        "predicateLabel": str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1],
        "direction": direction,
        "neighbor": {
            "uri": str(value),
            "label": _first_literal(graph, value, RDFS.label) if isinstance(value, URIRef) else str(value),
            "kind": _neighbor_kind(graph, value),
        },
    }


def _edges_for(graph: Graph, subject: URIRef) -> list[dict[str, Any]]:
    """The outgoing schema edges (subClassOf / domain / range / seeAlso)."""
    edge_predicates = (RDFS.subClassOf, RDFS.domain, RDFS.range, RDFS.seeAlso, SKOS.exactMatch, SKOS.closeMatch)
    return [
        _schema_edge(graph, predicate, value, "outgoing")
        for predicate in edge_predicates
        for value in graph.objects(subject, predicate)
    ]


def _property_edges_for(graph: Graph, subject: URIRef) -> list[dict[str, Any]]:
    """Class relationships recovered from properties that use the class.

    Snapshot properties are separate subjects, so ``rdfs:domain``/``rdfs:range``
    do not appear as outgoing edges of the class. Project them the same way as
    the graph seed: domain → range is outgoing on the domain class and incoming
    on the range class.
    """
    if not any((subject, RDF.type, class_type) in graph for class_type in (OWL.Class, RDFS.Class)):
        return []
    subject_iri = str(subject)
    edges: list[dict[str, Any]] = []
    property_types = (RDF.Property, OWL.ObjectProperty, OWL.DatatypeProperty)
    for prop_type in property_types:
        for prop in set(graph.subjects(RDF.type, prop_type)):
            if not isinstance(prop, URIRef):
                continue
            if any(str(value) == subject_iri for value in graph.objects(prop, RDFS.domain)):
                for value in graph.objects(prop, RDFS.range):
                    edges.append(_schema_edge(graph, prop, value, "outgoing"))
            if any(str(value) == subject_iri for value in graph.objects(prop, RDFS.range)):
                for value in graph.objects(prop, RDFS.domain):
                    edges.append(_schema_edge(graph, prop, value, "incoming"))
    edges.sort(key=lambda edge: (edge["predicate"], edge["direction"], edge["neighbor"]["uri"]))
    return edges


def read_class(storage: Any, namespace: str, uri: str, *, registration_id: str | None = None) -> dict[str, Any]:
    """One class vertex in the native GraphVertex shape, from snapshots only.

    A same-domain same-IRI ambiguity (two registered ontologies defining the
    same class IRI) is refused until the caller names the registration.
    """
    candidates: list[tuple[dict[str, Any], Graph]] = []
    for registration in storage._native.list_ontologies_registry(namespace):
        if registration.get("parseStatus") != "loaded":
            continue
        if registration_id is not None and registration.get("registrationId") != registration_id:
            continue
        candidates.append((registration, _load_registration_snapshot(storage, namespace, registration)))

    hits = [reg for reg, graph in candidates if next(graph.triples((URIRef(uri), None, None)), None) is not None]
    if not hits:
        raise GraphReadError("not_found", f"Class {uri!r} is not in any registered snapshot of this namespace.")
    if len(hits) > 1 and registration_id is None:
        raise GraphReadError(
            "ambiguous",
            f"Class {uri!r} is defined in {len(hits)} registered ontologies; name the registration to disambiguate.",
        )
    registration, graph = next((reg, g) for reg, g in candidates if reg in hits)
    subject = URIRef(uri)
    return {
        "uri": uri,
        "kind": _vertex_kind(graph, subject),
        "namespace": namespace,
        "types": sorted(str(o) for o in graph.objects(subject, RDF.type)),
        "labels": sorted(str(o) for o in graph.objects(subject, RDFS.label)),
        "comments": sorted(str(o) for o in graph.objects(subject, RDFS.comment)),
        "altLabels": sorted(str(o) for o in graph.objects(subject, SKOS.altLabel)),
        "graphUris": [graph_iri_for(namespace, str(registration.get("ontology_id") or ""))],
        "isMapped": False,  # governed markers are stripped at ingest; the marker cannot be caller-supplied
        "edges": _edges_for(graph, subject) + _property_edges_for(graph, subject),
    }
