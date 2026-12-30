# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Opt-in Mac comparison. Run this file explicitly with pytest -s from the repo root."""

import hashlib
import json
import runpy
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from coa_mcp import local_discovery
from coa_model_runtime.control import LocalControl, ReleaseGraphRecord
from coa_model_runtime.graphs import graph_iri_for
from coa_model_runtime.jena import HttpxTransport, JenaGraphAdapter, SlotEndpoint
from coa_serve.clients.base import VectorHit
from coa_serve.tier2.nl_to_sql.sql_generator import SQLGenerator
from coa_serve.tier2.nl_to_sql.strategy import NLtoSQLStrategy
from coa_serve.tier2.strategy import StrategyContext
from coa_serve.trace import TraceCollector
from rdflib import Dataset, URIRef

from . import test_local_http_endtoend as http

# Register the guarded HTTP fixture without collecting its original test classes.
jwks_mock = http.jwks_mock
running_server = http.running_server

ROOT = Path(__file__).resolve().parents[4]
IMAGE = "openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"
DOMAIN = "retail"
RELEASE = "r-2"
QUESTION = "List customer names and their order status."
FIXTURES = ROOT / "packages/context-manager/tests/unit"


@contextmanager
def temporary_fuseki():
    """Use a fresh TDB2 store and only stop the container created here."""
    config = ROOT / "deploy/macos/vs01/fuseki/coa-deploy.ttl"
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--pull=never",
            "-p",
            "127.0.0.1::3030",
            "-v",
            f"{config}:/tmp/coa.ttl:ro",
            "--entrypoint",
            "/jena-fuseki/fuseki-server",
            IMAGE,
            "--config=/tmp/coa.ttl",
        ],
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(["docker", "port", container, "3030/tcp"], text=True).strip()
        endpoint = SlotEndpoint(f"http://{address}")
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(60):
                try:
                    if client.get(endpoint.url("query"), params={"query": "ASK { ?s ?p ?o }"}).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("Isolated Fuseki did not become ready")
        yield endpoint
    finally:
        subprocess.run(["docker", "stop", container], check=True, capture_output=True)
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", int(address.split(":")[-1]))) != 0


class TtlReader:
    def __init__(self, paths):
        self.data = Dataset(default_union=False)
        for iri, path in paths.items():
            self.data.graph(URIRef(iri)).parse(data=path.read_bytes(), format="turtle", publicID=iri)

    def select(self, url, query):
        return [{key: str(value) for key, value in row.asdict().items()} for row in self.data.query(query)]

    def ask(self, url, query):
        return bool(self.data.query(query))


class GraphClient:
    def __init__(self, transport, endpoint):
        self.transport = transport
        self.endpoint = endpoint

    async def query(self, sparql):
        return self.transport.select(self.endpoint.url("query"), sparql)


async def sql_context(graph, seed):
    vector = AsyncMock()
    vector.search.return_value = [
        VectorHit(
            id="1",
            text="Table: customers | Columns: id (int), name (varchar)",
            score=0.99,
            metadata={"entity_type": "class", "data_source_id": "ds-1", "uri": seed},
        )
    ]
    generator = SQLGenerator(llm_client=None, vector_client=vector)

    # Capture the actual input boundary before any model or business request.
    class ContextCaptured(BaseException):
        """Stop at the SQL writer boundary without simulating an inference error."""

    writer = AsyncMock(side_effect=ContextCaptured)
    generator._generate_sql = writer
    strategy = NLtoSQLStrategy(sql_generator=generator, firewall=None, query_executor=None, graph_client=graph)
    context = StrategyContext(
        embedding=[0.1],
        profile={"userId": "alice"},
        options={"dataSourceId": "ds-1", "flatGraphExpand": True},
        trace=TraceCollector(),
    )
    with pytest.raises(ContextCaptured):
        await strategy.resolve(QUESTION, DOMAIN, context)
    writer.assert_awaited_once()
    return writer.await_args.args[1]


async def discovery(server, monkeypatch, transport):
    # Replace the HTTP fixture's canned schema with the repository's real resolver.
    def resolve(*args, **kwargs):
        def factory(slot, domain):
            return JenaGraphAdapter(slot, domain, transport=transport)

        return local_discovery.resolve_schema(*args, **kwargs, adapter_factory=factory)

    monkeypatch.setattr(http.server_module, "resolve_schema", resolve)
    server.service_factory_state["factory"] = lambda: http.StubService(
        {http.RETAIL: (True, "ALLOWED")}, server.service_calls
    )
    manager, session = await http.open_session(server, http.make_token())
    try:

        async def call(namespace, **options):
            result = await session.call_tool("describe_schema", {"namespaceId": namespace, **options})
            assert result.isError == (namespace == http.LOGISTICS)
            return result.structuredContent["result"]

        schema = await call(http.RETAIL)
        assert schema["state"] == "OK" and schema["ontologyVersion"] == RELEASE
        filtered = await call(http.RETAIL, classFilter=schema["classes"][0]["uri"], includeProperties=False)
        assert len(filtered["classes"]) == 1 and not filtered["classes"][0].get("properties")
        denied = await call(http.LOGISTICS)
        assert server.service_calls[-1] == ("alice", "viewOntology", http.LOGISTICS)
        assert denied["code"] == "NAMESPACE_UNAVAILABLE"
        return schema, filtered
    finally:
        await session.__aexit__(None, None, None)
        await manager.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_offline_ttl_parity(tmp_path, running_server, monkeypatch):
    monkeypatch.delenv("SCL_VS00_SCHEMA_FILE", raising=False)
    monkeypatch.setenv("GRAPH_URI_TEMPLATE", "https://coa.local/{namespace}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    fixture = runpy.run_path(str(FIXTURES / "deployed_graph.py"))
    sales = fixture["designer_v2_dataset"]().graph(URIRef(fixture["GRAPH"]))
    sales_file = tmp_path / "sales.ttl"
    sales.serialize(destination=sales_file, format="turtle")
    paths = {
        graph_iri_for(DOMAIN, "sales"): sales_file,
        graph_iri_for(DOMAIN, "companies"): FIXTURES / "fixtures/ontology_sample.ttl",
    }
    digests = {iri: hashlib.sha256(path.read_bytes()).hexdigest() for iri, path in paths.items()}
    print("TTL digests", digests)
    seed = fixture["CUSTOMERS"]
    without_graph = await sql_context(None, seed)
    with temporary_fuseki() as endpoint:
        transport = HttpxTransport(endpoint)
        graphs = []
        with LocalControl(tmp_path / "control.sqlite3", admin_operators=frozenset({"admin"})) as control:
            control.register_namespace(http.RETAIL, DOMAIN, operator="admin")
            for iri, path in paths.items():
                ontology = iri.split("/")[-1]
                transport.put_graph(endpoint.url("data"), iri, path.read_text())
                control.register_ontology(DOMAIN, ontology, iri, operator="admin")
                graphs.append(ReleaseGraphRecord(DOMAIN, RELEASE, ontology, iri, "v2"))
            digest = hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()
            control.register_release(DOMAIN, RELEASE, digest, operator="admin", graphs=graphs)
            control.set_active(
                DOMAIN, RELEASE, operator="admin", expected_seq=0, dataset="a", read_endpoint=endpoint.url("query")
            )
        baseline = JenaGraphAdapter(endpoint, DOMAIN, transport=transport)
        assert baseline.named_graphs() == sorted(paths) and baseline.default_graph_is_empty()
        expected = await discovery(running_server, monkeypatch, transport)
        expanded = await sql_context(GraphClient(transport, endpoint), seed)
        print("Default:", without_graph, "Fuseki expansion:", expanded)
    connect = socket.socket.connect
    blocked = []

    def guard(sock, address):
        if address != ("127.0.0.1", running_server.port):
            blocked.append(address)
            raise AssertionError("Only the probe MCP server may be contacted")
        return connect(sock, address)

    with monkeypatch.context() as isolated:
        isolated.setattr(socket.socket, "connect", guard)
        reader = TtlReader(paths)
        adapter = JenaGraphAdapter(endpoint, DOMAIN, transport=reader)
        assert adapter.named_graphs() == sorted(paths) and adapter.default_graph_is_empty()
        actual = await discovery(running_server, isolated, reader)
        offline = await sql_context(GraphClient(reader, endpoint), seed)
        # Keep the retrieval seed and question identical, but remove the mapped edge from a separate TTL.
        edge = URIRef(fixture["PREFIX"] + "orders_customerId")
        assert (edge, None, None) in sales
        sales.remove((edge, None, None))
        without_edge = tmp_path / "no-edge.ttl"
        sales.serialize(destination=without_edge, format="turtle")
        no_edge_reader = TtlReader({**paths, graph_iri_for(DOMAIN, "sales"): without_edge})
        reduced = await sql_context(GraphClient(no_edge_reader, endpoint), seed)
        assert reduced == without_graph
        assert not blocked
        print("No-edge context:", reduced)
    print("RDFLib:", offline, "classes:", len(actual[0]["classes"]))
    assert len(actual[0]["classes"]) == 8
    assert actual == expected
    assert offline == expanded
    assert "orders" not in without_graph and "customers" in without_graph
    assert "orders" in offline and "status" in offline and "customer_id" in offline
    assert "loyalty tier" not in offline and "Customer segment" not in offline
    print("Schema SHA256", hashlib.sha256(json.dumps(actual[0], sort_keys=True).encode()).hexdigest())
    print("Context SHA256", hashlib.sha256(offline.encode()).hexdigest())
