# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the Jena adapter and its independent factory.

Covers task 2.4 of openspec/changes/vs01-neo4j-model-discovery: a candidate
graph is replaced with PUT (never appended), read back with GET, and exported by
a local command, all through one graph-name resolution rule. A caller may not
override the graph name or reach another domain's graph, and the native store
factory is left untouched.

The tests run against an in-memory fake slot, so no container, network or
credential is involved.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local.graphs import parse_single_graph
from coa_ontology.local.jena import (
    CrossDomainGraphError,
    GraphNameMismatchError,
    JenaGraphAdapter,
    JenaTransportError,
    SlotEndpoint,
    build_jena_adapter,
)
from rdflib.compare import isomorphic

from .vs01_fixtures import CUSTOMER_V1, SALES_V1, SALES_V2

DOMAIN = "retail"
OTHER_DOMAIN = "logistics"


class FakeSlot:
    """An in-memory Graph Store Protocol slot: named graphs plus an empty default."""

    def __init__(self, *, fail_status: int | None = None) -> None:
        self.graphs: dict[str, str] = {}
        self.put_calls: list[tuple[str, str]] = []
        self.get_calls: list[str] = []
        self.fail_status = fail_status

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        if self.fail_status is not None:
            raise JenaTransportError(f"PUT {graph_iri} failed with status {self.fail_status}")
        # PUT replaces the whole graph; it never appends.
        self.graphs[graph_iri] = turtle
        self.put_calls.append((graph_iri, url))

    def get_graph(self, url: str, graph_iri: str) -> str | None:
        self.get_calls.append(graph_iri)
        if self.fail_status is not None:
            raise JenaTransportError(f"GET {graph_iri} failed with status {self.fail_status}")
        return self.graphs.get(graph_iri)

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        return [{"g": iri} for iri in sorted(self.graphs)]

    def ask(self, url: str, query: str) -> bool:
        # The fake slot keeps its default graph empty, like a real VS01 slot.
        return False


@pytest.fixture
def slot():
    return FakeSlot()


@pytest.fixture
def adapter(slot):
    return build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=slot)


def read_back(adapter: JenaGraphAdapter, ontology_id: str):
    turtle = adapter.get_graph_turtle(ontology_id)
    assert turtle is not None
    return parse_single_graph(turtle)


# ── graph name resolution ────────────────────────────────────────────────────


def test_graph_name_is_derived_from_domain_and_ontology(adapter):
    assert adapter.graph_iri("sales") == "https://coa.local/retail/sales"
    assert adapter.graph_iri("customer") == "https://coa.local/retail/customer"


def test_load_and_get_resolve_the_same_name(adapter, slot):
    adapter.load_turtle("sales", SALES_V1)
    adapter.get_graph_turtle("sales")

    assert slot.put_calls[0][0] == "https://coa.local/retail/sales"
    assert slot.get_calls == ["https://coa.local/retail/sales"]


def test_the_write_surface_is_the_data_endpoint(adapter, slot):
    adapter.load_turtle("sales", SALES_V1)

    assert slot.put_calls[0][1] == "http://127.0.0.1:3032/coa/data"


def test_the_read_surface_is_the_get_endpoint(adapter, slot):
    adapter.load_turtle("sales", SALES_V1)
    adapter.get_graph_turtle("sales")

    # The GET went through the read surface, not the write one.
    assert slot.get_calls == ["https://coa.local/retail/sales"]


# ── single-graph round trip ──────────────────────────────────────────────────


def test_single_graph_round_trip_is_isomorphic(adapter):
    adapter.load_turtle("sales", SALES_V1)

    assert isomorphic(read_back(adapter, "sales"), parse_single_graph(SALES_V1))


def test_round_trip_keeps_the_graph_isolated(adapter, slot):
    adapter.load_turtle("sales", SALES_V1)
    adapter.load_turtle("customer", CUSTOMER_V1)

    assert sorted(slot.graphs) == [
        "https://coa.local/retail/customer",
        "https://coa.local/retail/sales",
    ]
    assert isomorphic(read_back(adapter, "sales"), parse_single_graph(SALES_V1))
    assert isomorphic(read_back(adapter, "customer"), parse_single_graph(CUSTOMER_V1))


def test_absent_graph_reads_as_none(adapter):
    assert adapter.get_graph_turtle("sales") is None


# ── PUT replaces, it never appends ───────────────────────────────────────────


def test_replacing_a_revision_drops_the_removed_annotation(adapter):
    """Spec: 重复替换不残留旧注解."""
    adapter.load_turtle("sales", SALES_V1)
    assert "VS01 fixture annotation" in adapter.get_graph_turtle("sales")

    adapter.load_turtle("sales", SALES_V2)
    read = adapter.get_graph_turtle("sales")

    assert "VS01 fixture annotation" not in read
    assert isomorphic(parse_single_graph(read), parse_single_graph(SALES_V2))


def test_replacing_a_revision_does_not_accumulate_triples(adapter):
    adapter.load_turtle("sales", SALES_V1)
    first = len(read_back(adapter, "sales"))

    adapter.load_turtle("sales", SALES_V2)
    adapter.load_turtle("sales", SALES_V1)
    after = len(read_back(adapter, "sales"))

    assert after == first


def test_repeated_load_of_the_same_revision_is_stable(adapter):
    adapter.load_turtle("sales", SALES_V1)
    adapter.load_turtle("sales", SALES_V1)
    adapter.load_turtle("sales", SALES_V1)

    assert isomorphic(read_back(adapter, "sales"), parse_single_graph(SALES_V1))


def test_going_back_to_an_older_revision_removes_the_newer_class(adapter):
    adapter.load_turtle("sales", SALES_V2)
    assert isomorphic(read_back(adapter, "sales"), parse_single_graph(SALES_V2))

    adapter.load_turtle("sales", SALES_V1)
    read = read_back(adapter, "sales")

    assert isomorphic(read, parse_single_graph(SALES_V1))
    assert not isomorphic(read, parse_single_graph(SALES_V2))


def test_load_reports_the_resolved_name_and_byte_count(adapter):
    result = adapter.load_turtle("sales", SALES_V1)

    assert result["graph_uri"] == "https://coa.local/retail/sales"
    assert result["bytes_loaded"] == len(SALES_V1.encode("utf-8"))
    assert result["status"] == "ok"


# ── the caller may not choose the graph name ─────────────────────────────────


def test_a_matching_graph_uri_is_accepted(adapter):
    """The native signature stays compatible when the caller passes the resolved name."""
    result = adapter.load_turtle("sales", SALES_V1, graph_uri="https://coa.local/retail/sales")

    assert result["graph_uri"] == "https://coa.local/retail/sales"


def test_overriding_the_graph_name_is_refused(adapter, slot):
    with pytest.raises(GraphNameMismatchError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="https://coa.local/retail/other")

    assert slot.put_calls == []


def test_overriding_with_the_default_graph_is_refused(adapter, slot):
    """Writing the default graph is refused outright: it must stay empty."""
    with pytest.raises(CrossDomainGraphError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="default")

    assert slot.put_calls == []


def test_an_override_cannot_smuggle_a_version_into_the_name(adapter):
    with pytest.raises(GraphNameMismatchError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="https://coa.local/retail/sales/v2")


def test_a_refused_override_writes_nothing(adapter, slot):
    adapter.load_turtle("customer", CUSTOMER_V1)

    with pytest.raises(GraphNameMismatchError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="https://coa.local/retail/other")

    assert sorted(slot.graphs) == ["https://coa.local/retail/customer"]


# ── cross-domain imports are refused ─────────────────────────────────────────


def test_another_domains_graph_is_refused(adapter, slot):
    with pytest.raises(CrossDomainGraphError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="https://coa.local/logistics/sales")

    assert slot.put_calls == []


def test_a_graph_outside_the_controlled_base_is_refused(adapter):
    with pytest.raises(CrossDomainGraphError):
        adapter.load_turtle("sales", SALES_V1, graph_uri="https://elsewhere.example.org/retail/sales")


def test_two_domains_resolve_the_same_ontology_to_different_graphs(slot):
    retail = build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3031"), DOMAIN, transport=slot)
    logistics = build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), OTHER_DOMAIN, transport=slot)

    retail.load_turtle("sales", SALES_V1)
    logistics.load_turtle("sales", SALES_V1)

    assert sorted(slot.graphs) == [
        "https://coa.local/logistics/sales",
        "https://coa.local/retail/sales",
    ]


def test_a_domain_cannot_read_another_domains_graph_by_name(slot):
    retail = build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3031"), DOMAIN, transport=slot)
    logistics = build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), OTHER_DOMAIN, transport=slot)
    logistics.load_turtle("sales", SALES_V1)

    # retail resolves its own name, so it sees nothing of the logistics graph.
    assert retail.get_graph_turtle("sales") is None


# ── export ───────────────────────────────────────────────────────────────────


def test_export_returns_the_graph_name_and_turtle(adapter):
    adapter.load_turtle("sales", SALES_V1)

    exported = adapter.export_turtle("sales")

    assert exported is not None
    graph_iri, turtle = exported
    assert graph_iri == "https://coa.local/retail/sales"
    assert isomorphic(parse_single_graph(turtle), parse_single_graph(SALES_V1))


def test_export_of_an_absent_graph_is_none(adapter):
    assert adapter.export_turtle("sales") is None


def test_export_contains_only_that_graphs_triples(adapter):
    """Spec: Turtle 仅含销售图的三元组."""
    adapter.load_turtle("sales", SALES_V1)
    adapter.load_turtle("customer", CUSTOMER_V1)

    _, turtle = adapter.export_turtle("sales")
    exported = parse_single_graph(turtle)

    assert isomorphic(exported, parse_single_graph(SALES_V1))
    assert "https://example.org/sales#Customer" not in {str(s) for s in exported.subjects()}


# ── inspection ───────────────────────────────────────────────────────────────


def test_named_graphs_lists_what_was_loaded(adapter):
    adapter.load_turtle("sales", SALES_V1)
    adapter.load_turtle("customer", CUSTOMER_V1)

    assert adapter.named_graphs() == [
        "https://coa.local/retail/customer",
        "https://coa.local/retail/sales",
    ]


def test_default_graph_is_empty(adapter):
    adapter.load_turtle("sales", SALES_V1)

    assert adapter.default_graph_is_empty() is True


# ── transport failures ───────────────────────────────────────────────────────


def test_a_write_failure_surfaces_as_a_transport_error():
    adapter = build_jena_adapter(
        SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=FakeSlot(fail_status=403)
    )

    with pytest.raises(JenaTransportError):
        adapter.load_turtle("sales", SALES_V1)


def test_a_read_failure_surfaces_as_a_transport_error():
    adapter = build_jena_adapter(
        SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=FakeSlot(fail_status=500)
    )

    with pytest.raises(JenaTransportError):
        adapter.get_graph_turtle("sales")


# ── the native factory is untouched ──────────────────────────────────────────


def test_the_native_factory_is_not_modified():
    """VS01 injects its own factory; native backend selection must not change."""
    import inspect

    from coa_ontology.stores import factory

    source = inspect.getsource(factory)
    assert "jena" not in source.lower()
    assert "JenaGraphAdapter" not in source
    assert "build_jena_adapter" not in source


def test_the_adapter_keeps_the_native_load_turtle_signature(adapter):
    """An existing GraphStore caller keeps working: (ontology_uri, turtle, graph_uri)."""
    import inspect

    signature = inspect.signature(JenaGraphAdapter.load_turtle)
    assert list(signature.parameters) == ["self", "ontology_uri", "turtle", "graph_uri"]
    assert signature.parameters["graph_uri"].default is None


def test_the_adapter_keeps_the_native_get_graph_turtle_signature():
    import inspect

    signature = inspect.signature(JenaGraphAdapter.get_graph_turtle)
    assert list(signature.parameters) == ["self", "ontology_id"]


def test_slot_endpoint_builds_the_service_urls():
    endpoint = SlotEndpoint(base_url="http://127.0.0.1:3031/", service="coa")

    assert endpoint.url("data") == "http://127.0.0.1:3031/coa/data"
    assert endpoint.url("get") == "http://127.0.0.1:3031/coa/get"
    assert endpoint.url("query") == "http://127.0.0.1:3031/coa/query"
