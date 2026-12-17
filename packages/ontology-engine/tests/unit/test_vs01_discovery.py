# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS01 sample and discovery tests with real SQLite and SPARQL evaluation."""

import json
import sys
from pathlib import Path

import pytest
from coa_mcp import vs01_stdio
from coa_ontology.local.control import LocalControl
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.jena import JenaGraphAdapter, JenaTransportError, SlotEndpoint
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from rdflib import Dataset, URIRef

from .test_local_deploy import (
    DOMAIN,
    FIXTURE_NAMESPACE_UUID,
    OPERATOR,
    seed_release_a,
    seed_release_b,
)
from .test_local_deploy import (
    state as state,
)
from .vs01_fixtures import EX, RELEASE_A_SOURCES, RELEASE_B_SOURCES


def test_s2_source_matches_independent_expected_keys_and_edges():
    data = json.loads(Path(__file__).with_name("vs01_s2_source.json").read_text())
    assert set(data["customers"]) == {"C001", "C002", "C003"}
    assert {tuple(row) for row in data["orders"]} == {
        ("O001", "C001", "2026-01-02", "PAID", 10000),
        ("O002", "C001", "2026-01-08", "PAID", 20000),
        ("O003", "C001", "2026-01-09", "CANCELLED", 30000),
        ("O004", "C002", "2026-01-15", "PAID", 50000),
        ("O005", "C002", "2026-01-20", "PENDING", 10000),
    }
    assert {tuple(row[:2]) for row in data["lines"]} == {
        ("O001", 1),
        ("O001", 2),
        ("O002", 1),
        ("O003", 1),
        ("O004", 1),
        ("O005", 1),
    }
    assert {row[0] for row in data["products"]} == {"A", "B", "C"}
    assert set(data["suppliers"]) == {"X", "Y"}
    assert [len(data[name]) for name in ("customers", "orders", "lines", "products", "suppliers")] == [3, 5, 6, 3, 2]
    assert {(row[1], row[0]) for row in data["orders"]} == {
        ("C001", "O001"),
        ("C001", "O002"),
        ("C001", "O003"),
        ("C002", "O004"),
        ("C002", "O005"),
    }
    assert {tuple(row) for row in data["lines"]} == {
        ("O001", 1, "A"),
        ("O001", 2, "C"),
        ("O002", 1, "B"),
        ("O003", 1, "A"),
        ("O004", 1, "A"),
        ("O005", 1, "B"),
    }
    assert {tuple(row) for row in data["products"]} == {("A", "X"), ("B", "Y"), ("C", "X")}
    edge_counts = [len(data[name]) for name in ("orders", "lines", "lines", "products")]
    assert edge_counts == [5, 6, 6, 3]
    assert sum(edge_counts) == 20


class DatasetTransport:
    def __init__(self, sources):
        self.dataset = Dataset()
        for name, turtle in sources.items():
            self.dataset.graph(URIRef(graph_iri_for(DOMAIN, name))).parse(data=turtle, format="turtle")
        self.calls = []
        self.before_select = None

    def select(self, url, query):
        self.calls.append(url)
        if self.before_select:
            self.before_select()
        return [{str(key): str(value) for key, value in row.asdict().items()} for row in self.dataset.query(query)]


@pytest.mark.asyncio
async def test_stdio_refuses_turtle_export(state):
    root, artifacts, control = state
    seed_release_a(artifacts, control)
    control.set_active(
        DOMAIN,
        "A",
        expected_seq=0,
        operator=OPERATOR,
        dataset="tdb-a",
        read_endpoint="http://127.0.0.1:1/coa/query",
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "coa_mcp.vs01_stdio", "--state", str(root), "--namespace-id", FIXTURE_NAMESPACE_UUID],
        env={"COA_VS01_READER_USER": "reader", "COA_VS01_READER_PASSWORD": "fixture"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        assert [tool.name for tool in (await client.list_tools()).tools] == ["describe_schema"]
        result = await client.call_tool(
            "export", {"namespaceId": FIXTURE_NAMESPACE_UUID, "release": "A", "ontology": "sales"}
        )
        assert result.isError
        assert result.structuredContent is None
        assert [item.text for item in result.content if item.type == "text"] == ["Unknown tool: export"]


def test_scoped_schema_and_missing_graph():
    slot = DatasetTransport(RELEASE_A_SOURCES)
    slot.dataset.graph(URIRef(graph_iri_for(DOMAIN, "customer"))).parse(
        data=f"<urn:also> a <http://www.w3.org/2002/07/owl#Class> ; "
        f'<http://www.w3.org/2000/01/rdf-schema#label> "SalesOrder" . '
        f"<urn:external-property> a <http://www.w3.org/2002/07/owl#DatatypeProperty> ; "
        f"<http://www.w3.org/2000/01/rdf-schema#domain> <{EX}Order> .",
        format="turtle",
    )
    slot.dataset.graph(URIRef("urn:outside")).parse(
        data="<urn:outside-class> a <http://www.w3.org/2002/07/owl#Class> .", format="turtle"
    )
    names = tuple(graph_iri_for(DOMAIN, name) for name in RELEASE_A_SOURCES)
    adapter = JenaGraphAdapter(SlotEndpoint("http://127.0.0.1:3031"), DOMAIN, transport=slot)
    schema = adapter.get_namespace_schema(names)
    assert len(schema) == 6
    assert schema["urn:also"]["label"] == schema[EX + "Order"]["label"]
    assert schema[EX + "Customer"]["properties"][1]["range"] == EX + "Order"
    assert "urn:external-property" in {item["uri"] for item in schema[EX + "Order"]["properties"]}
    assert adapter.get_namespace_schema((names[0],)).keys() == {EX + "Customer", "urn:also"}
    slot.dataset.remove_graph(URIRef(names[-1]))
    with pytest.raises(JenaTransportError, match="missing"):
        adapter.get_namespace_schema(names)


@pytest.mark.asyncio
async def test_discovery_pins_release_and_rejects_wrong_namespace(state, monkeypatch):
    root, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    unknown = "2bb5a65c-8931-436c-8860-fd73adc690ac"
    a = DatasetTransport(RELEASE_A_SOURCES)
    b = DatasetTransport(RELEASE_B_SOURCES)

    def adapter(endpoint, domain):
        transport = a if endpoint.base_url.endswith(":3031") else b
        return JenaGraphAdapter(endpoint, domain, transport=transport)

    def switch(release, port, seq):
        with LocalControl(root / "control.sqlite3", admin_operators=frozenset({OPERATOR})) as writer:
            writer.set_active(
                DOMAIN,
                release,
                expected_seq=seq,
                operator=OPERATOR,
                dataset=f"tdb-{release.lower()}",
                read_endpoint=f"http://127.0.0.1:{port}/coa/query",
            )

    monkeypatch.setattr(vs01_stdio, "build_jena_adapter", adapter)
    server = vs01_stdio.build_server(root, FIXTURE_NAMESPACE_UUID, "reader", "fixture")
    assert [tool.name for tool in await server.list_tools()] == ["describe_schema"]

    async def call(instance=server, namespace=FIXTURE_NAMESPACE_UUID, **params):
        result = await instance.call_tool("describe_schema", {"namespaceId": namespace, **params})
        return result.structuredContent["result"]

    assert (await call())["code"] == "NAMESPACE_UNAVAILABLE"
    assert (await call(namespace="retail"))["code"] == "INVALID_REQUEST"
    assert (await call(namespace=unknown))["code"] == "NAMESPACE_UNAVAILABLE"
    assert (await call(vs01_stdio.build_server(root, unknown, "reader", "fixture"), unknown))[
        "code"
    ] == "NAMESPACE_UNAVAILABLE"
    assert not a.calls and not b.calls
    switch("A", 3031, 0)
    assert (await call())["ontologyVersion"] == "A"
    a.before_select = lambda: switch("B", 3032, 1)
    result = await call(maxResults=1, classFilter=EX + "Order")
    assert result["ontologyVersion"] == "A"
    assert {p["uri"] for p in result["classes"][0]["properties"]} == {
        EX + term for term in ("amount", "orderDate", "orderId", "status", "hasLine")
    }
    result = await call(includeProperties=False)
    assert result["ontologyVersion"] == "B"
    assert any(item["uri"] == EX + "Return" for item in result["classes"])
    assert all("properties" not in item for item in result["classes"])
