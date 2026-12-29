# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the server-side release and the actual Tier 2 writer boundary."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from coa_mcp.config import MCPConfig
from coa_mcp.local_discovery import resolve_schema
from coa_model_runtime.graphs import graph_iri_for
from coa_model_runtime.ttl import read_release
from coa_serve.clients.base import ConverseResult
from vs_sdm_04_harness import NS, SRC

# The SDM harness installs the deployment module on sys.path.
from sdm_connector.ttl_context import TtlWriter  # isort: skip

pytestmark = pytest.mark.unit

TTL = b"""
@prefix ex: <urn:test:> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:C a owl:Class ; rdfs:label "Items" .
ex:p a owl:DatatypeProperty ; rdfs:domain ex:C ; rdfs:label "Item number" .
ex:q a owl:DatatypeProperty ; rdfs:domain ex:C ; rdfs:label "RESTRICTED" .
"""


@pytest.fixture()
def release(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """One approved mapping with a narrower per-request read grant."""
    path = tmp_path / "release.json"
    (tmp_path / "model.ttl").write_bytes(TTL)
    graph = dict(
        ontologyId="items",
        graphIri=graph_iri_for("sales", "items"),
        file="model.ttl",
        sha256=hashlib.sha256(TTL).hexdigest(),
    )
    model = dict(
        code="items",
        sourceId=SRC,
        modelVersion="v1",
        discoveryDigest="d",
        classIri="urn:test:C",
        columns={"id": "urn:test:p", "secret": "urn:test:q"},
    )
    path.write_text(json.dumps(dict(namespaceId=NS, domainKey="sales", graphs=[graph], release="r1", model=model)))
    fp = dict(
        release="r1",
        database="db",
        modelVersion="v1",
        discoveryDigest="d",
        approvedColumns=["id", "secret"],
        columns=[["id", "int", 1], ["secret", "string", 2]],
    )
    return path, dict(namespaceId=NS, sourceId=SRC, code="items", fingerprint=fp)


def test_ttl_discovery_without_graph_slot(release: tuple[Path, dict[str, Any]]) -> None:
    path, _ = release
    config = MCPConfig(
        mcpx_ttl_manifest=path,
        mcpx_oidc_config=path,
        mcpx_trust_config=path,
        mcpx_sql_endpoint="http://127.0.0.1:8891/invoke",
        mcpx_sql_namespaces=NS,
        mcp_host="127.0.0.1",
    )
    assert config.mcpx_state_dir is None
    result = resolve_schema(
        path, NS, ttl=True, limit=1, include_properties=False, class_filter="urn:test:C", username="", password=""
    )
    assert result.payload and result.payload["ontologyVersion"] == "r1"
    assert result.payload["classes"] == [{"uri": "urn:test:C", "label": "Items"}]
    with pytest.raises(ValueError):
        read_release(path, SRC)


@pytest.mark.parametrize("defect", ["hash", "domain", "missing", "duplicate", "escape", "malformed"])
def test_invalid_release(release: tuple[Path, dict[str, Any]], defect: str) -> None:
    path, _ = release
    doc = json.loads(path.read_text())
    entry = doc["graphs"][0]
    if defect == "hash":
        entry["sha256"] = "bad"
    elif defect == "domain":
        doc["domainKey"] = "other"
    elif defect == "missing":
        entry["file"] = "missing.ttl"
    elif defect == "duplicate":
        doc["graphs"].append(entry)
    elif defect == "escape":
        entry["file"] = str(path.parent / "model.ttl")
    else:
        (path.parent / "model.ttl").write_bytes(b"broken")
        entry["sha256"] = hashlib.sha256(b"broken").hexdigest()
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="TTL release unavailable"):
        read_release(path, NS)


async def test_writer_scope_and_withdrawal(release: tuple[Path, dict[str, Any]]) -> None:
    path, record = release
    llm = AsyncMock()
    llm.converse.return_value = ConverseResult(text="SELECT id FROM db.items")
    writer = TtlWriter(path, llm)
    generator, probe = writer.bind(NS, SRC, record, frozenset(["id"]))
    result = await generator.generate(question="ids", namespace=NS)
    assert result.sql
    assert result.trace_steps[0]["detail"] == "direct_source"
    await generator.correct("ids", result.ddl_context, result.sql, "invalid column")
    assert llm.converse.await_count == 2
    llm.embed.assert_not_called()
    fallback = AsyncMock()
    refused = await generator.generate(question="ids", namespace="other", uploaded_ontologies=fallback)
    assert refused.error == "no_tables_retrieved"
    fallback.assert_not_called()
    assert llm.converse.await_count == 2
    prompt = llm.converse.await_args.args[0]
    assert "db.items" in prompt and "Item number" in prompt
    assert "RESTRICTED" not in prompt and "secret" not in prompt
    probe()
    record["fingerprint"]["release"] = "r2"
    with pytest.raises(ValueError):
        writer.bind(NS, SRC, record, frozenset(["id"]))
    path.write_text(path.read_text().replace("r1", "r2"))
    with pytest.raises(ValueError):
        probe()


async def test_only_admitted_roles_reach_firewall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The supplied administrator grant must disappear before Tier 2."""
    from types import SimpleNamespace

    from vs_sdm_05_harness import ServeStack, TrustState, activated, fixture_server, post_invoke, sql_payload

    server = fixture_server()
    try:
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        role = {"resourceUID": NS, "role": "data-analyst"}
        decision = SimpleNamespace(allowed=True, global_roles=[], resource_roles=[role])
        monkeypatch.setattr(stack.cedar, "require", lambda *a, **kw: decision)
        orch = stack.app._deps.orchestrator
        resolve = AsyncMock(wraps=orch.resolve)
        monkeypatch.setattr(orch, "resolve", resolve)
        await post_invoke(stack, sql_payload(profile={"globalRoles": ["admin"], "resourceRoles": []}))
        assert resolve.await_args is not None
        profile = resolve.await_args.args[0].profile
        assert profile["globalRoles"] == []
        assert profile["resourceRoles"] == [role]
    finally:
        server.close()


def test_split_live_contract_rejects_mixed_versions() -> None:
    from unittest.mock import Mock

    from sdm_connector.api_client import SdmContractError
    from sdm_connector.metadata_connector import live_query_protocol

    client = Mock()
    doc = dict(viewId="G", code="items", publishedVersion="v4")
    client.api_protocol.side_effect = lambda _: dict(doc, apiProtocol={})
    client.detail.return_value = dict(doc, logicalTable="items", checksum="live")
    client.inputs.return_value = dict(doc, builtins={"sort": {"enabled": True}})
    assembled = live_query_protocol(client, "G")
    assert assembled["checksum"] == "live" and assembled["apiProtocol"]["sortRequired"]
    client.inputs.return_value["publishedVersion"] = "v3"
    with pytest.raises(SdmContractError):
        live_query_protocol(client, "G")
    client.detail.return_value["publishedVersion"] = "v2"
    with pytest.raises(SdmContractError):
        live_query_protocol(client, "G")
