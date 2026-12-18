# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The MCP edge of the explicit Cypher gate.

Two things must hold before a pinned ``nl_to_cypher`` request leaves the MCP
server: the deployment has enabled the strategy against a confirmed target
version, and the caller's own keys pass the parameter matrix. Both are checked
before identity resolution, session handling or any Context Manager call, and an
undeclared key is refused rather than dropped by FastMCP's argument model.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from coa_mcp import cypher_gate, server
from coa_serve.tier2.cypher import capability

pytestmark = pytest.mark.unit


@pytest.fixture
def _local_dev(monkeypatch):
    """Local-dev mode with a CM client that fails loudly if it is ever used."""
    monkeypatch.setattr(server.config, "auth_enabled", False)

    def _never_called():  # pragma: no cover - a call here is a test failure
        raise AssertionError("the Context Manager client was created on a refused request")

    monkeypatch.setattr(server, "_get_cm_client", _never_called)
    monkeypatch.setattr(server, "log_tool_invocation", lambda *args, **kwargs: None)


@pytest.fixture
def _local_dev_forwarding(monkeypatch):
    """Local-dev mode for a request that is expected to reach the Context Manager."""
    monkeypatch.setattr(server.config, "auth_enabled", False)
    monkeypatch.setattr(server, "_get_cm_client", lambda: object())
    monkeypatch.setattr(server, "log_tool_invocation", lambda *args, **kwargs: None)


@pytest.fixture
def _enabled(monkeypatch):
    """A deployment that turned the strategy on against the supported target version."""
    monkeypatch.setenv(capability.ENABLED_ENV, "true")
    monkeypatch.setenv(capability.TARGET_VERSION_ENV, capability.SUPPORTED_TARGET_VERSION)


def _code(result: Any) -> str:
    """The semantic error code of a tool result."""
    return json.loads(result.content[0].text)["code"]


class TestCapabilityGateOnTheTool:
    @pytest.mark.asyncio
    async def test_an_unenabled_deployment_answers_strategy_unavailable(self, monkeypatch, _local_dev):
        monkeypatch.delenv(capability.ENABLED_ENV, raising=False)
        monkeypatch.delenv(capability.TARGET_VERSION_ENV, raising=False)

        result = await server.query(None, "q", "ns", strategy="nl_to_cypher", tierOverride=2)

        assert result.isError
        assert _code(result) == "STRATEGY_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_an_unregistered_target_version_answers_strategy_unavailable(self, monkeypatch, _local_dev):
        monkeypatch.setenv(capability.ENABLED_ENV, "true")
        monkeypatch.delenv(capability.TARGET_VERSION_ENV, raising=False)

        result = await server.query(None, "q", "ns", strategy="nl_to_cypher", tierOverride=2)

        assert _code(result) == "STRATEGY_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_a_native_strategy_is_not_gated(self, monkeypatch, _local_dev_forwarding):
        """The gate belongs to the explicit Cypher strategy alone."""
        monkeypatch.delenv(capability.ENABLED_ENV, raising=False)
        forwarded: dict[str, Any] = {}

        async def delegate(*args, **kwargs):
            forwarded.update(kwargs)
            return {"result": {"resultRows": []}, "requestId": "r", "sessionId": None}

        monkeypatch.setattr(server.execution, "execute_query", delegate)

        result = await server.query(None, "q", "ns", strategy="nl_to_sql", tierOverride=2)

        assert not result.isError
        assert forwarded["strategy"] == "nl_to_sql"


class TestRawArgumentGate:
    def test_a_pinned_request_with_an_undeclared_key_is_recorded_not_dropped(self):
        cypher_gate.recorded_refusal()  # clear any earlier state

        cypher_gate.check_raw_arguments(
            {
                "query": "q",
                "namespaceId": "ns",
                "strategy": "nl_to_cypher",
                "tierOverride": 2,
                "cypher": "MATCH (n) RETURN n",
            }
        )

        refusal = cypher_gate.recorded_refusal()
        assert refusal is not None
        assert refusal.field == "cypher"

    def test_a_native_request_passes_through_untouched(self):
        cypher_gate.recorded_refusal()

        arguments = {"query": "q", "namespaceId": "ns", "strategy": "nl_to_sql", "anything": 1}
        assert cypher_gate.check_raw_arguments(arguments) is arguments
        assert cypher_gate.recorded_refusal() is None

    def test_a_recorded_refusal_is_cleared_once_read(self):
        cypher_gate.check_raw_arguments({"strategy": "nl_to_cypher", "tierOverride": 2, "cypher": "x"})
        assert cypher_gate.recorded_refusal() is not None
        assert cypher_gate.recorded_refusal() is None

    @pytest.mark.asyncio
    async def test_the_tool_reports_a_recorded_refusal_as_invalid_request(self, monkeypatch, _local_dev, _enabled):
        async def delegate(*args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("a refused request was forwarded")

        monkeypatch.setattr(server.execution, "execute_query", delegate)
        # What FastMCP's argument model would hand the tool after the gate ran.
        cypher_gate.check_raw_arguments(
            {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher", "tierOverride": 2, "cypher": "MATCH (n)"}
        )

        result = await server.query(None, "q", "ns", strategy="nl_to_cypher", tierOverride=2)

        assert result.isError
        assert _code(result) == "INVALID_REQUEST"


class TestToolSchemaStillAdvertisesTheValue:
    @pytest.mark.asyncio
    async def test_the_published_schema_names_the_strategy(self):
        tools = await server.mcp.list_tools()
        schema = next(t for t in tools if t.name == "query").inputSchema
        prop = schema["properties"]["strategy"]
        enum_values = next(branch["enum"] for branch in prop["anyOf"] if "enum" in branch)
        assert capability.STRATEGY in enum_values
