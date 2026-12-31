# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The active-TTL Explorer reader answers list, search and overview from one verified release."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from coa_common.constants import GOVERNED_METRICS_ONTOLOGY_ID, VOCAB_URI
from coa_common.label_language import LabelPreference
from coa_model_runtime.graphs import graph_iri_for
from coa_ontology.stores import factory
from coa_ontology.stores import ttl_explorer as explorer_module
from coa_ontology.stores.base import ExplorerUnavailable, GraphStoreUnavailable
from coa_ontology.stores.ttl_explorer import (
    ACTIVE_TTL_EXPLORER,
    ActiveTtlExplorerReader,
    ExplorerBackendConfigError,
    build_reader,
    validate_explorer_backend,
)
from coa_ontology.versions import registry

pytestmark = pytest.mark.unit

NS = "11111111-2222-4333-8444-555555555555"
OTHER_NS = "22222222-2222-4333-8444-555555555555"
DEPLOYMENT = "20261231T034718Z-610bf4f3"
VERSION = 10
SERVED = "http://coa.local/pc#"
EX = "http://coa.local/pc#"
BROKER = "http://coa.local/pc/ProductsAndServices/Broker"
MODELS = ("model_a", "model_b")

TURTLE = f"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix coa: <{VOCAB_URI}> .
@prefix ex: <{EX}> .

ex: a owl:Ontology ;
    rdfs:label "Product Catalog" .

ex:Document a owl:Class ;
    rdfs:label "Document" .

ex:Order a owl:Class ;
    rdfs:label "Order" ;
    rdfs:comment "An order." ;
    skos:altLabel "Purchase Order"@en ;
    coa:isMapped "true"^^xsd:boolean ;
    coa:supersededComment "An old description." ;
    rdfs:subClassOf ex:Document , [ a owl:Restriction ;
        owl:onProperty ex:hasLine ;
        owl:someValuesFrom ex:Order ] .

ex:Invoice a owl:Class ;
    rdfs:label "Invoice"@en , "請求書"@ja ;
    coa:groundedTo <https://schema.org/Invoice> .

ex:Claim a owl:Class ;
    rdfs:label "Claim" ;
    skos:exactMatch <https://schema.org/Claim> .

ex:Note a owl:Class ;
    rdfs:label "Note" ;
    skos:closeMatch <https://schema.org/Note> .

<{BROKER}> a owl:Class ;
    rdfs:label "Broker" .

ex:orderId a owl:DatatypeProperty , rdf:Property ;
    rdfs:label "Order ID" ;
    coa:isMapped "false" ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .

ex:hasLine a owl:ObjectProperty ;
    rdfs:label "has line" ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Order .

ex:legacyCode a rdf:Property ;
    rdfs:label "Legacy Code" ;
    rdfs:range xsd:string .

ex:relatedTo a rdf:Property ;
    rdfs:label "related to" ;
    rdfs:range ex:Order .

ex:matchConfidence a owl:AnnotationProperty ;
    rdfs:label "match confidence" .
"""

# A taxonomy that exercises the Graph view's topology: a cycle, a class with two
# parents (one asserted twice), an isolated class, and a root that stays outside
# the sample seed while one of its children is inside it.
TOPOLOGY_TURTLE = f"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix coa: <{VOCAB_URI}> .
@prefix ex: <{EX}> .

ex:Alpha a owl:Class ;
    rdfs:label "Alpha" .

ex:A1 a owl:Class ; rdfs:label "A1" ; rdfs:subClassOf ex:Alpha .
ex:A2 a owl:Class ; rdfs:label "A2" ; rdfs:subClassOf ex:Alpha .
ex:A3 a owl:Class ; rdfs:label "A3" ; rdfs:subClassOf ex:Alpha .

ex:Bravo a owl:Class ; rdfs:label "Bravo" .
ex:B1 a owl:Class ; rdfs:label "B1" ; rdfs:subClassOf ex:Bravo .

ex:Charlie a owl:Class ; rdfs:label "Charlie" .
ex:C1 a owl:Class ; rdfs:label "C1" ; rdfs:subClassOf ex:Charlie .

ex:Delta a owl:Class ; rdfs:label "Delta" .
ex:Shared a owl:Class ;
    rdfs:label "Shared" ;
    rdfs:subClassOf ex:Alpha , ex:Delta , ex:Alpha .

ex:Echo a owl:Class ; rdfs:label "Echo" .

ex:CycleA a owl:Class ;
    rdfs:label "Cycle A" ;
    rdfs:subClassOf ex:Alpha , ex:CycleB .

ex:CycleB a owl:Class ;
    rdfs:label "Cycle B" ;
    rdfs:subClassOf ex:CycleA .

ex:joins a owl:ObjectProperty ;
    rdfs:label "joins" ;
    rdfs:domain ex:CycleA ;
    rdfs:range ex:CycleA .
"""

# The native order of every entity of the fixture: lowest lowercased label, then IRI.
ALL_IN_ORDER = [
    BROKER,
    f"{EX}Claim",
    f"{EX}Document",
    f"{EX}hasLine",
    f"{EX}Invoice",
    f"{EX}legacyCode",
    f"{EX}matchConfidence",
    f"{EX}Note",
    f"{EX}Order",
    f"{EX}orderId",
    EX,
    f"{EX}relatedTo",
]


@dataclass
class Release:
    """One seeded namespace: its release root, its table and the committed artifact."""

    root: Path
    table: Any
    artifact: Path


def _commit(
    root: Path, table: Any, *, deployment: str = DEPLOYMENT, version: int = VERSION, turtle: str = TURTLE
) -> Path:
    """Write one deployment whose two models share one TTL file, then point ACTIVE at it."""
    artifact = root / NS / deployment
    artifact.mkdir(parents=True, exist_ok=True)
    data = turtle.encode()
    (artifact / "ontology.ttl").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    doc = {
        "namespaceId": NS,
        "domainKey": NS,
        "formatVersion": 2,
        "release": f"v{version}",
        "models": [{"code": code} for code in MODELS],
        "graphs": [
            {"ontologyId": code, "file": "ontology.ttl", "graphIri": graph_iri_for(NS, code), "sha256": digest}
            for code in MODELS
        ],
    }
    manifest = json.dumps(doc).encode()
    (artifact / "release.json").write_bytes(manifest)
    table.put_item(
        Item={
            "PK": f"NAMESPACE#{NS}",
            "SK": "ACTIVE",
            "version": version,
            "deployment_id": deployment,
            "artifact_ref": f"{NS}/{deployment}/release.json",
            "digest": hashlib.sha256(manifest).hexdigest(),
        }
    )
    return artifact


def _seed_rows(
    table: Any,
    *,
    status: str = registry.PUBLISHED,
    ontology_id: str | None = SERVED,
    registry_row: bool = True,
) -> None:
    """Write the version row the reader attributes the release to, and its registry row."""
    row: dict[str, Any] = {
        "PK": f"NAMESPACE#{NS}",
        "SK": f"VERSION#{VERSION:06d}",
        "version": VERSION,
        "status": status,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if ontology_id is not None:
        row["ontology_id"] = ontology_id
    table.put_item(Item=row)
    if registry_row and ontology_id is not None:
        table.put_item(
            Item={
                "PK": f"NAMESPACE#{NS}",
                "SK": f"ONTOLOGY#{ontology_id}",
                "ontology_id": ontology_id,
                "uri": ontology_id,
            }
        )


def _native_graph_uri(ontology_id: str, namespace: str = NS) -> str:
    """The named-graph URI the native store would answer with for this ontology."""
    return f"https://ontology-workbench.local/{namespace}/{quote(ontology_id, safe='')}"


def _uris(hits: list[dict]) -> list[str]:
    return [hit["uri"] for hit in hits]


@pytest.fixture()
def release(tmp_path: Path, versions_aws: Any, monkeypatch: pytest.MonkeyPatch) -> Release:
    """A namespace serving one committed v10 release whose two models share one file."""
    root = tmp_path / "releases"
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(root))
    monkeypatch.delenv("NDB_GRAPH_URI_BASE", raising=False)
    monkeypatch.delenv("NDB_GRAPH_URI", raising=False)
    artifact = _commit(root, versions_aws.table)
    _seed_rows(versions_aws.table)
    return Release(root=root, table=versions_aws.table, artifact=artifact)


@pytest.fixture()
def reader(release: Release) -> ActiveTtlExplorerReader:
    return ActiveTtlExplorerReader(NS)


@pytest.fixture()
def topology_reader(tmp_path: Path, versions_aws: Any, monkeypatch: pytest.MonkeyPatch) -> ActiveTtlExplorerReader:
    """A reader over the cycle / multi-parent / isolated-class taxonomy."""
    root = tmp_path / "releases"
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(root))
    monkeypatch.delenv("NDB_GRAPH_URI_BASE", raising=False)
    monkeypatch.delenv("NDB_GRAPH_URI", raising=False)
    _commit(root, versions_aws.table, turtle=TOPOLOGY_TURTLE)
    _seed_rows(versions_aws.table)
    return ActiveTtlExplorerReader(NS)


def _edges(record: dict) -> list[tuple[str, str, str, str]]:
    """``(predicate, direction, neighbour IRI, neighbour kind)`` per edge, in answer order."""
    return [(e["predicate"], e["direction"], e["neighbor"]["uri"], e["neighbor"]["kind"]) for e in record["edges"]]


_SUBCLASS_OF = "http://www.w3.org/2000/01/rdf-schema#subClassOf"
_DOMAIN = "http://www.w3.org/2000/01/rdf-schema#domain"
_RANGE = "http://www.w3.org/2000/01/rdf-schema#range"
_OWL_CLASS = "http://www.w3.org/2002/07/owl#Class"
_OWL_OBJECT_PROPERTY = "http://www.w3.org/2002/07/owl#ObjectProperty"
_OWL_DATATYPE_PROPERTY = "http://www.w3.org/2002/07/owl#DatatypeProperty"
_RDF_PROPERTY = "http://www.w3.org/1999/02/22-rdf-syntax-ns#Property"
_XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"


# ── Search ──────────────────────────────────────────────────────────────


def test_an_empty_query_lists_every_entity_once_in_the_native_order(reader: ActiveTtlExplorerReader) -> None:
    hits = reader.search_entities("", namespace=NS, limit=500)

    assert _uris(hits) == ALL_IN_ORDER
    assert len(hits) == len(set(_uris(hits))) == 12
    assert reader.count_entities("", namespace=NS) == 12


def test_a_substring_matches_the_local_name_or_any_label(reader: ActiveTtlExplorerReader) -> None:
    assert _uris(reader.search_entities("order", namespace=NS)) == [f"{EX}Order", f"{EX}orderId"]
    # The invoice's Japanese label matches even though no IRI segment does.
    assert _uris(reader.search_entities("請求書", namespace=NS)) == [f"{EX}Invoice"]
    assert reader.count_entities("order", namespace=NS) == 2


def test_a_look_alike_path_does_not_match_on_its_prefix(reader: ActiveTtlExplorerReader) -> None:
    """``.../ProductsAndServices/Broker`` is matched on its local name, as the native REPLACE leaves it."""
    assert _uris(reader.search_entities("products", namespace=NS)) == []
    assert BROKER not in _uris(reader.search_entities("product", namespace=NS))
    assert _uris(reader.search_entities("broker", namespace=NS)) == [BROKER]


def test_pages_are_stable_windows_of_one_match_set(reader: ActiveTtlExplorerReader) -> None:
    first = reader.search_entities("", namespace=NS, limit=5, offset=0)
    second = reader.search_entities("", namespace=NS, limit=5, offset=5)
    last = reader.search_entities("", namespace=NS, limit=5, offset=10)

    assert _uris(first) + _uris(second) + _uris(last) == ALL_IN_ORDER
    assert reader.count_entities("", namespace=NS) == 12
    assert reader.search_entities("", namespace=NS, limit=5, offset=12) == []


def test_the_page_and_the_total_come_from_one_snapshot(release: Release, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []
    real = explorer_module.read_explorer_snapshot

    def counting(namespace: str, *, release_root: Path):
        reads.append(namespace)
        return real(namespace, release_root=release_root)

    monkeypatch.setattr(explorer_module, "read_explorer_snapshot", counting)
    reader = ActiveTtlExplorerReader(NS)

    hits = reader.search_entities("order", namespace=NS)
    total = reader.count_entities("order", namespace=NS)

    assert reads == [NS]
    assert total == len(hits) == 2


def test_a_kind_filter_keeps_only_that_kind(reader: ActiveTtlExplorerReader) -> None:
    assert _uris(reader.search_entities("", namespace=NS, kind="class", limit=500)) == [
        BROKER,
        f"{EX}Claim",
        f"{EX}Document",
        f"{EX}Invoice",
        f"{EX}Note",
        f"{EX}Order",
    ]
    assert _uris(reader.search_entities("", namespace=NS, kind="object-property")) == [f"{EX}hasLine"]
    assert _uris(reader.search_entities("", namespace=NS, kind="datatype-property")) == [f"{EX}orderId"]
    assert reader.count_entities("", namespace=NS, kind="object-property") == 1


def test_the_registered_ontology_filters_and_its_exclusion_empties_the_release(
    reader: ActiveTtlExplorerReader,
) -> None:
    assert _uris(reader.search_entities("", namespace=NS, ontology_id=SERVED, limit=500)) == ALL_IN_ORDER
    assert _uris(reader.search_entities("", namespace=NS, exclude_ontology_id=SERVED)) == []
    assert reader.count_entities("", namespace=NS, exclude_ontology_id=SERVED) == 0
    # An id this namespace does not serve names a graph that holds nothing.
    assert _uris(reader.search_entities("", namespace=NS, ontology_id="http://coa.local/other#")) == []
    assert reader.count_entities("", namespace=NS, ontology_id="http://coa.local/other#") == 0


def test_a_hit_carries_the_native_shape_and_the_native_graph_uri(reader: ActiveTtlExplorerReader) -> None:
    hits = reader.search_entities("order", namespace=NS)

    assert hits[0] == {
        "uri": f"{EX}Order",
        "label": "Order",
        "kind": "class",
        "graph_uris": [_native_graph_uri(SERVED)],
    }
    # Two rdf:type values collapse to the most specific kind.
    assert hits[1]["kind"] == "datatype-property"
    assert set(hits[1]) == {"uri", "label", "kind", "graph_uris"}


def test_labels_follow_the_namespace_language(reader: ActiveTtlExplorerReader) -> None:
    untagged = reader.search_entities("invoice", namespace=NS, label_preference=LabelPreference.untagged_first())
    japanese = reader.search_entities("invoice", namespace=NS, label_preference=LabelPreference.for_namespace("ja"))

    assert untagged[0]["label"] == "Invoice"
    assert japanese[0]["label"] == "請求書"


def test_a_query_that_matches_nothing_is_a_successful_empty_page(reader: ActiveTtlExplorerReader) -> None:
    assert reader.search_entities("no-such-entity", namespace=NS) == []
    assert reader.count_entities("no-such-entity", namespace=NS) == 0


# ── Overview ────────────────────────────────────────────────────────────


def test_the_overview_lists_classes_and_properties_without_duplicates(reader: ActiveTtlExplorerReader) -> None:
    overview = reader.get_ontology_overview(SERVED, namespace=NS)

    assert overview is not None
    assert overview["ontology_id"] == SERVED
    assert overview["graph_uri"] == _native_graph_uri(SERVED)
    assert _uris(overview["classes"]) == [
        BROKER,
        f"{EX}Claim",
        f"{EX}Document",
        f"{EX}Invoice",
        f"{EX}Note",
        f"{EX}Order",
    ]
    assert _uris(overview["object_properties"]) == [f"{EX}hasLine", f"{EX}relatedTo"]
    assert _uris(overview["datatype_properties"]) == [f"{EX}legacyCode", f"{EX}orderId"]
    every = _uris(overview["classes"]) + _uris(overview["object_properties"]) + _uris(overview["datatype_properties"])
    assert len(every) == len(set(every))


def test_the_overview_buckets_properties_and_drops_annotation_metadata(reader: ActiveTtlExplorerReader) -> None:
    overview = reader.get_ontology_overview(SERVED, namespace=NS)
    assert overview is not None
    by_uri = {entry["uri"]: entry for entry in overview["object_properties"] + overview["datatype_properties"]}

    assert f"{EX}matchConfidence" not in by_uri
    assert by_uri[f"{EX}orderId"] == {
        "uri": f"{EX}orderId",
        "label": "Order ID",
        "domain": f"{EX}Order",
        "range": "http://www.w3.org/2001/XMLSchema#string",
    }
    # A generic rdf:Property is bucketed by its range.
    assert by_uri[f"{EX}legacyCode"]["domain"] is None
    assert by_uri[f"{EX}relatedTo"]["range"] == f"{EX}Order"


def test_grounding_and_parents_are_reported_as_the_native_reader_does(reader: ActiveTtlExplorerReader) -> None:
    overview = reader.get_ontology_overview(SERVED, namespace=NS)
    assert overview is not None
    classes = {entry["uri"]: entry for entry in overview["classes"]}

    assert set(classes[f"{EX}Order"]) == {"uri", "label", "comment", "grounded_to", "match_type", "sub_class_of"}
    assert classes[f"{EX}Order"]["comment"] == "An order."
    # The blank-node restriction is not a taxonomy edge.
    assert classes[f"{EX}Order"]["sub_class_of"] == [f"{EX}Document"]
    assert classes[f"{EX}Invoice"]["grounded_to"] == "https://schema.org/Invoice"
    assert classes[f"{EX}Invoice"]["match_type"] is None
    assert classes[f"{EX}Claim"]["grounded_to"] == "https://schema.org/Claim"
    assert classes[f"{EX}Claim"]["match_type"] == "exact"
    assert classes[f"{EX}Note"]["match_type"] == "close"
    assert classes[f"{EX}Document"]["grounded_to"] is None


def test_another_ontology_id_reads_as_an_empty_graph(reader: ActiveTtlExplorerReader) -> None:
    overview = reader.get_ontology_overview("http://coa.local/other#", namespace=NS)

    assert overview == {
        "ontology_id": "http://coa.local/other#",
        "graph_uri": _native_graph_uri("http://coa.local/other#"),
        "classes": [],
        "object_properties": [],
        "datatype_properties": [],
    }


def test_the_sample_seed_is_the_graph_view_s_bounded_taxonomy(reader: ActiveTtlExplorerReader) -> None:
    sample = reader.get_ontology_overview(SERVED, namespace=NS, sample=True)

    assert sample is not None
    assert sample["ontology_id"] == SERVED
    assert sample["graph_uri"] == _native_graph_uri(SERVED)
    # The three largest-subtree roots plus their descendants, not the whole ontology.
    assert _uris(sample["classes"]) == [BROKER, f"{EX}Claim", f"{EX}Document", f"{EX}Order"]
    assert sample["object_properties"] == [] and sample["datatype_properties"] == []
    by_uri = {entry["uri"]: entry for entry in sample["classes"]}
    assert by_uri[f"{EX}Order"]["sub_class_of"] == [f"{EX}Document"]


def test_the_sample_of_another_ontology_reads_as_an_empty_graph(reader: ActiveTtlExplorerReader) -> None:
    assert reader.get_ontology_overview("http://coa.local/other#", namespace=NS, sample=True) == {
        "ontology_id": "http://coa.local/other#",
        "graph_uri": _native_graph_uri("http://coa.local/other#"),
        "classes": [],
        "object_properties": [],
        "datatype_properties": [],
    }


# ── Vertex ──────────────────────────────────────────────────────────────


def test_a_class_vertex_carries_the_native_record(reader: ActiveTtlExplorerReader) -> None:
    record = reader.get_vertex(f"{EX}Order", namespace=NS)

    assert record is not None
    assert record["uri"] == f"{EX}Order"
    assert record["graph_uris"] == [_native_graph_uri(SERVED)]
    assert record["types"] == [_OWL_CLASS]
    assert record["labels"] == ["Order"]
    assert record["comments"] == ["An order."]
    assert record["alt_labels"] == ["Purchase Order"]
    assert record["superseded"] == {"comments": ["An old description."]}
    assert record["is_mapped"] is True
    # rdf:type, the annotations and the history predicate are fields, not edges.
    assert {edge for edge in _edges(record) if edge[0] != _SUBCLASS_OF} == {
        (_DOMAIN, "incoming", f"{EX}hasLine", "object-property"),
        (_RANGE, "incoming", f"{EX}hasLine", "object-property"),
        (_DOMAIN, "incoming", f"{EX}orderId", "datatype-property"),
        (_RANGE, "incoming", f"{EX}relatedTo", "property"),
    }
    parents = [e for e in record["edges"] if e["predicate"] == _SUBCLASS_OF and e["direction"] == "outgoing"]
    assert {e["neighbor"]["kind"] for e in parents} == {"class", "blank-node"}
    assert [e for e in parents if e["neighbor"]["kind"] == "class"][0]["neighbor"]["label"] == "Document"
    assert [e for e in parents if e["neighbor"]["kind"] == "blank-node"][0]["neighbor"]["label"] is None
    # A neighbour is named from what the release states about it.
    by_neighbor = {e["neighbor"]["uri"]: e["neighbor"] for e in record["edges"] if e["direction"] == "incoming"}
    assert by_neighbor[f"{EX}hasLine"] == {"uri": f"{EX}hasLine", "label": "has line", "kind": "object-property"}
    assert by_neighbor[f"{EX}orderId"] == {"uri": f"{EX}orderId", "label": "Order ID", "kind": "datatype-property"}
    assert by_neighbor[f"{EX}relatedTo"] == {"uri": f"{EX}relatedTo", "label": "related to", "kind": "property"}


def test_a_property_vertex_states_its_domain_and_range(reader: ActiveTtlExplorerReader) -> None:
    datatype = reader.get_vertex(f"{EX}orderId", namespace=NS)
    obj = reader.get_vertex(f"{EX}hasLine", namespace=NS)

    assert datatype is not None and obj is not None
    assert set(datatype["types"]) == {_OWL_DATATYPE_PROPERTY, _RDF_PROPERTY}
    assert datatype["labels"] == ["Order ID"]
    assert datatype["is_mapped"] is False
    assert set(_edges(datatype)) == {
        (_DOMAIN, "outgoing", f"{EX}Order", "class"),
        (_RANGE, "outgoing", _XSD_STRING, "unknown"),
    }
    assert set(_edges(obj)) == {
        (_DOMAIN, "outgoing", f"{EX}Order", "class"),
        (_RANGE, "outgoing", f"{EX}Order", "class"),
    }
    # The restriction that names this property has no IRI, so it is not an edge.
    assert all(e["predicate"] != "http://www.w3.org/2002/07/owl#onProperty" for e in obj["edges"])


def test_a_referenced_iri_is_named_only_by_what_the_release_states(reader: ActiveTtlExplorerReader) -> None:
    external = reader.get_vertex("https://schema.org/Invoice", namespace=NS)

    assert external is not None
    assert external["types"] == [] and external["labels"] == []
    assert set(_edges(external)) == {(f"{VOCAB_URI}groundedTo", "incoming", f"{EX}Invoice", "class")}
    invoice = reader.get_vertex(f"{EX}Invoice", namespace=NS)
    assert invoice is not None
    grounded = [e for e in invoice["edges"] if e["predicate"] == f"{VOCAB_URI}groundedTo"]
    assert grounded[0]["neighbor"] == {"uri": "https://schema.org/Invoice", "label": None, "kind": "unknown"}
    # Every label the vertex carries is kept, best first.
    assert invoice["labels"] == ["Invoice", "請求書"]


def test_a_uri_the_release_says_nothing_about_is_absent(reader: ActiveTtlExplorerReader) -> None:
    assert reader.get_vertex(f"{EX}Nothing", namespace=NS) is None


def test_a_malformed_iri_is_refused_before_the_release_is_read(
    release: Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    real = explorer_module.read_explorer_snapshot

    def counting(namespace: str, *, release_root: Path):
        reads.append(namespace)
        return real(namespace, release_root=release_root)

    monkeypatch.setattr(explorer_module, "read_explorer_snapshot", counting)

    with pytest.raises(ValueError):
        ActiveTtlExplorerReader(NS).get_vertex("not an iri", namespace=NS)
    assert reads == []


# ── Topology ────────────────────────────────────────────────────────────


def test_parent_and_child_edges_follow_the_direction_the_file_states(
    topology_reader: ActiveTtlExplorerReader,
) -> None:
    alpha = topology_reader.get_vertex(f"{EX}Alpha", namespace=NS)
    shared = topology_reader.get_vertex(f"{EX}Shared", namespace=NS)

    assert alpha is not None and shared is not None
    # Alpha is a root: every edge naming it comes from a subclass.
    assert set(_edges(alpha)) == {
        (_SUBCLASS_OF, "incoming", f"{EX}A1", "class"),
        (_SUBCLASS_OF, "incoming", f"{EX}A2", "class"),
        (_SUBCLASS_OF, "incoming", f"{EX}A3", "class"),
        (_SUBCLASS_OF, "incoming", f"{EX}Shared", "class"),
        (_SUBCLASS_OF, "incoming", f"{EX}CycleA", "class"),
    }
    # Shared states both parents outgoing; the repeated assertion is one edge.
    assert set(_edges(shared)) == {
        (_SUBCLASS_OF, "outgoing", f"{EX}Alpha", "class"),
        (_SUBCLASS_OF, "outgoing", f"{EX}Delta", "class"),
    }
    assert len(shared["edges"]) == 2


def test_an_isolated_class_is_still_a_vertex(topology_reader: ActiveTtlExplorerReader) -> None:
    echo = topology_reader.get_vertex(f"{EX}Echo", namespace=NS)

    assert echo is not None
    assert echo["types"] == [_OWL_CLASS]
    assert echo["labels"] == ["Echo"]
    assert echo["edges"] == []


def test_a_cycle_keeps_both_directions_and_no_duplicate_edge(
    topology_reader: ActiveTtlExplorerReader,
) -> None:
    cycle = topology_reader.get_vertex(f"{EX}CycleA", namespace=NS)

    assert cycle is not None
    edges = _edges(cycle)
    assert len(edges) == len(set(edges))
    assert (_SUBCLASS_OF, "outgoing", f"{EX}CycleB", "class") in edges
    assert (_SUBCLASS_OF, "incoming", f"{EX}CycleB", "class") in edges
    assert (_SUBCLASS_OF, "outgoing", f"{EX}Alpha", "class") in edges
    # One property whose domain and range are the same class is two edges.
    assert (_DOMAIN, "incoming", f"{EX}joins", "object-property") in edges
    assert (_RANGE, "incoming", f"{EX}joins", "object-property") in edges


def test_the_sample_walks_a_cycle_once_and_drops_an_edge_that_leaves_the_seed(
    topology_reader: ActiveTtlExplorerReader,
) -> None:
    sample = topology_reader.get_ontology_overview(SERVED, namespace=NS, sample=True)

    assert sample is not None
    sampled = {entry["uri"]: entry for entry in sample["classes"]}
    assert len(sampled) == len(sample["classes"]) == 11
    # Delta and Echo are roots outside the seed; Shared is inside it through Alpha.
    assert f"{EX}Delta" not in sampled and f"{EX}Echo" not in sampled
    assert sampled[f"{EX}Shared"]["sub_class_of"] == [f"{EX}Alpha"]
    assert set(sampled[f"{EX}CycleA"]["sub_class_of"]) == {f"{EX}Alpha", f"{EX}CycleB"}
    assert sampled[f"{EX}CycleB"]["sub_class_of"] == [f"{EX}CycleA"]


# ── Refusals ────────────────────────────────────────────────────────────


def test_a_deployment_that_switches_during_the_request_refuses(
    release: Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = explorer_module.read_explorer_snapshot

    def switching(namespace: str, *, release_root: Path):
        snapshot = real(namespace, release_root=release_root)
        release.table.update_item(
            Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"},
            UpdateExpression="SET deployment_id = :d",
            ExpressionAttributeValues={":d": "20261231T050000Z-cafebabe"},
        )
        return snapshot

    monkeypatch.setattr(explorer_module, "read_explorer_snapshot", switching)
    reader = ActiveTtlExplorerReader(NS)

    with pytest.raises(ExplorerUnavailable) as search_refusal:
        reader.search_entities("", namespace=NS)
    with pytest.raises(ExplorerUnavailable):
        reader.get_ontology_overview(SERVED, namespace=NS)
    with pytest.raises(ExplorerUnavailable):
        reader.get_vertex(f"{EX}Order", namespace=NS)

    # The refusal carries no artifact path, deployment id, digest or namespace.
    assert DEPLOYMENT not in str(search_refusal.value)
    assert NS not in str(search_refusal.value)


def test_a_missing_active_pointer_refuses(release: Release) -> None:
    release.table.delete_item(Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"})

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=NS)


def test_an_unpublished_version_refuses(release: Release) -> None:
    _seed_rows(release.table, status=registry.PUBLISH_FAILED)

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=NS)


def test_a_version_without_an_ontology_refuses(release: Release) -> None:
    _seed_rows(release.table, ontology_id=None, registry_row=False)

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).get_ontology_overview(SERVED, namespace=NS)


def test_an_unregistered_ontology_refuses(release: Release) -> None:
    release.table.delete_item(Key={"PK": f"NAMESPACE#{NS}", "SK": f"ONTOLOGY#{SERVED}"})

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=NS)


def test_a_reserved_served_ontology_refuses(release: Release) -> None:
    _seed_rows(release.table, ontology_id=GOVERNED_METRICS_ONTOLOGY_ID)

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=NS)


def test_a_tampered_release_file_refuses(release: Release) -> None:
    (release.artifact / "ontology.ttl").write_bytes(TURTLE.encode() + b"# tampered\n")

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=NS)


def test_a_foreign_namespace_refuses_before_any_file_is_read(release: Release, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []
    real = explorer_module.read_explorer_snapshot

    def counting(namespace: str, *, release_root: Path):
        reads.append(namespace)
        return real(namespace, release_root=release_root)

    monkeypatch.setattr(explorer_module, "read_explorer_snapshot", counting)

    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).search_entities("", namespace=OTHER_NS)
    with pytest.raises(ExplorerUnavailable):
        ActiveTtlExplorerReader(NS).get_vertex(f"{EX}Order", namespace=OTHER_NS)
    assert reads == []


def test_writes_and_the_graph_capability_stay_off(
    reader: ActiveTtlExplorerReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKBENCH_BACKEND", "ttl_only")

    with pytest.raises(GraphStoreUnavailable) as refusal:
        reader.store_class(SERVED, f"{EX}Order")
    assert not isinstance(refusal.value, ExplorerUnavailable)
    with pytest.raises(GraphStoreUnavailable):
        reader.get_namespace_schema(NS)
    assert factory.graph_store_enabled() is False
    # The reads the extension does serve still work on that backend.
    assert _uris(reader.search_entities("order", namespace=NS)) == [f"{EX}Order", f"{EX}orderId"]
    assert reader.get_vertex(f"{EX}Order", namespace=NS) is not None


# ── Configuration ───────────────────────────────────────────────────────


def test_build_reader_refuses_an_unknown_backend_or_a_missing_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(factory.EXPLORER_BACKEND_ENV, raising=False)
    with pytest.raises(ExplorerBackendConfigError):
        build_reader(NS)

    monkeypatch.setenv(factory.EXPLORER_BACKEND_ENV, "graph")
    with pytest.raises(ExplorerBackendConfigError):
        build_reader(NS)

    monkeypatch.setenv(factory.EXPLORER_BACKEND_ENV, ACTIVE_TTL_EXPLORER)
    with pytest.raises(ExplorerBackendConfigError):
        build_reader(None)
    assert isinstance(build_reader(NS), ActiveTtlExplorerReader)


def test_validate_explorer_backend_refuses_a_combination_it_cannot_serve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(factory.EXPLORER_BACKEND_ENV, raising=False)
    validate_explorer_backend()

    monkeypatch.setenv(factory.EXPLORER_BACKEND_ENV, "graph")
    with pytest.raises(ExplorerBackendConfigError):
        validate_explorer_backend()

    monkeypatch.setenv(factory.EXPLORER_BACKEND_ENV, ACTIVE_TTL_EXPLORER)
    monkeypatch.setenv("WORKBENCH_BACKEND", "ttl_only")
    monkeypatch.delenv("ONTOLOGY_DEPLOY_BACKEND", raising=False)
    with pytest.raises(ExplorerBackendConfigError):
        validate_explorer_backend()

    monkeypatch.setenv("ONTOLOGY_DEPLOY_BACKEND", "ttl")
    monkeypatch.setenv("WORKBENCH_BACKEND", "opensearch_neptune")
    with pytest.raises(ExplorerBackendConfigError):
        validate_explorer_backend()

    for backend in ("ttl_only", "ttl_release_only"):
        monkeypatch.setenv("WORKBENCH_BACKEND", backend)
        validate_explorer_backend()
