# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local, versioned LPG contracts and checks against the active ontology release."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints
from rdflib import OWL, RDF, RDFS, XSD, Graph, URIRef

from .artifacts import LocalArtifacts
from .control import LocalControl
from .graphs import parse_single_graph

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
Version = Annotated[str, StringConstraints(min_length=1)]
ValueType = Literal["string", "integer", "date"]
_RANGES = {"string": XSD.string, "integer": XSD.integer, "date": XSD.date}


class MappingError(ValueError):
    """A mapping cannot be used with the active release and schema."""


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FieldSpec(_Contract):
    """The required type and units of one graph property."""

    type: ValueType
    required: bool = True
    unit: Literal["cent"] | None = None
    timezone: Literal["Asia/Shanghai"] | None = None
    minimum: int | None = None


class NodeSpec(_Contract):
    """A node label's business key and property definitions."""

    key: tuple[Name, ...]
    fields: dict[Name, FieldSpec]


class EdgeSpec(_Contract):
    """A directed edge and the endpoint requiring exactly one edge."""

    source: Name
    target: Name
    exactly_one: Literal["incoming", "outgoing"]


class GraphSchema(_Contract):
    """The operator-reviewed LPG schema for one revision."""

    version: Version
    nodes: dict[Name, NodeSpec]
    relationships: dict[Name, EdgeSpec]


class Term(_Contract):
    """An IRI and its declaration provenance in a release."""

    ontology: Version
    graph: Version
    revision: Version
    iri: Version


class NodeMapping(_Contract):
    """A class and its mapped datatype properties."""

    term: Term
    fields: dict[Name, Term]


class OntologyMapping(_Contract):
    """A physical mapping scoped to a domain, source and release."""

    version: Version
    domain: Version
    graph_source: Version
    release: Version
    schema_version: Version
    nodes: dict[Name, NodeMapping]
    relationships: dict[Name, Term]


class ImportMapping(_Contract):
    """Importer-side field names by LPG label and graph property."""

    version: Version
    schema_version: Version
    columns: dict[Name, dict[Name, Name]]


class MappingEvidence(_Contract):
    """The active deployment and term provenance verified for the mapping."""

    domain: str
    graph_source: str
    release: str
    deployment_seq: int
    manifest_sha256: str
    schema_version: str
    mapping_version: str
    terms: tuple[Term, ...]


def _require(condition: bool, rule: str, target: str) -> None:
    if not condition:
        raise MappingError(f"{rule}: {target}")


def validate_schema(schema: GraphSchema) -> None:
    """Check keys, typed fields and the endpoints needed by the verifier."""
    _require(bool(schema.nodes), "schema.empty", schema.version)
    for label, node in schema.nodes.items():
        _require(bool(node.key) and len(set(node.key)) == len(node.key), "key.invalid", label)
        for key in node.key:
            field = node.fields.get(key)
            _require(field is not None and field.required, "key.required", f"{label}.{key}")
        for name, field in node.fields.items():
            target = f"{label}.{name}"
            _require(field.unit is None or field.type == "integer", "field.unit", target)
            _require(field.timezone is None or field.type == "date", "field.timezone", target)
            _require(field.minimum is None or field.type == "integer", "field.minimum", target)
    for name, edge in schema.relationships.items():
        _require(edge.source in schema.nodes and edge.target in schema.nodes, "edge.endpoint", name)


def validate_import_mapping(schema: GraphSchema, mapping: ImportMapping) -> None:
    """Check importer coverage without coupling the ontology to source column names."""
    _require(mapping.schema_version == schema.version, "import.schema_version", mapping.version)
    _require(mapping.columns.keys() == schema.nodes.keys(), "import.labels", mapping.version)
    for label, columns in mapping.columns.items():
        _require(columns.keys() == schema.nodes[label].fields.keys(), "import.fields", label)


def validate_mapping(
    control: LocalControl,
    artifacts: LocalArtifacts,
    domain: str,
    graph_source: str,
    schema: GraphSchema,
    mapping: OntologyMapping,
) -> MappingEvidence:
    """Resolve one active deployment, checking term kind, ownership, range and direction."""
    validate_schema(schema)
    _require((mapping.domain, mapping.graph_source) == (domain, graph_source), "mapping.scope", mapping.version)
    _require(mapping.schema_version == schema.version, "mapping.schema_version", mapping.version)
    _require(mapping.nodes.keys() == schema.nodes.keys(), "mapping.labels", mapping.version)
    _require(mapping.relationships.keys() == schema.relationships.keys(), "mapping.edges", mapping.version)
    deployment = control.current_deployment(domain)
    if deployment is None or deployment.release != mapping.release:
        raise MappingError(f"mapping.active_release: {domain}")
    release = deployment.release
    digest = control.release_digest(domain, release)
    if not digest or artifacts.manifest_sha256(domain, release) != digest:
        raise MappingError(f"mapping.manifest_digest: {domain}/{release}")
    artifacts.verify_release(domain, release)

    graphs: dict[str, Graph] = {}
    entries = {entry.ontology_id: entry for entry in control.release_graphs(domain, release)}
    terms: set[tuple[str, str, str, str]] = set()

    def declared(term: Term, kind: URIRef) -> tuple[URIRef, Graph]:
        entry = entries.get(term.ontology)
        if entry is None or (entry.graph_iri, entry.revision) != (term.graph, term.revision):
            raise MappingError(f"term.graph_revision: {term.iri}")
        if term.ontology not in graphs:
            turtle = artifacts.read_revision_file(domain, term.ontology, term.revision, "ontology.ttl")
            if turtle is None:
                raise MappingError(f"term.artifact: {term.ontology}")
            graphs[term.ontology] = parse_single_graph(turtle)
        graph = graphs[term.ontology]
        iri = URIRef(term.iri)
        _require((iri, RDF.type, kind) in graph, "term.declaration", term.iri)
        terms.add((term.ontology, term.graph, term.revision, term.iri))
        return iri, graph

    classes = {label: declared(node.term, OWL.Class)[0] for label, node in mapping.nodes.items()}
    for label, node in mapping.nodes.items():
        _require(node.fields.keys() == schema.nodes[label].fields.keys(), "mapping.fields", label)
        for name, term in node.fields.items():
            iri, graph = declared(term, OWL.DatatypeProperty)
            _require(set(graph.objects(iri, RDFS.domain)) == {classes[label]}, "term.domain", term.iri)
            expected = _RANGES[schema.nodes[label].fields[name].type]
            _require(set(graph.objects(iri, RDFS.range)) == {expected}, "term.range", term.iri)
    for name, term in mapping.relationships.items():
        edge = schema.relationships[name]
        iri, graph = declared(term, OWL.ObjectProperty)
        _require(set(graph.objects(iri, RDFS.domain)) == {classes[edge.source]}, "edge.direction", name)
        _require(set(graph.objects(iri, RDFS.range)) == {classes[edge.target]}, "edge.target", name)
    _require(control.current_deployment(domain) == deployment, "mapping.deployment_changed", domain)
    return MappingEvidence(
        domain=domain,
        graph_source=graph_source,
        release=release,
        deployment_seq=deployment.update_seq,
        manifest_sha256=digest,
        schema_version=schema.version,
        mapping_version=mapping.version,
        terms=tuple(Term(ontology=o, graph=g, revision=r, iri=i) for o, g, r, i in sorted(terms)),
    )
