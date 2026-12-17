# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local metric tools refuse before contacting a backend when no identity can establish a grant."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from coa_mcp import server

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize(
    "tool",
    [
        "list_metrics",
        "describe_schema",
        "get_metric",
        "create_metric",
        "update_metric",
        "validate_metric",
        "compile_metrics",
    ],
)
async def test_local_metric_tools_fail_closed_before_backend(tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.config, "auth_enabled", False)
    backend = Mock(side_effect=RuntimeError("backend must not be contacted"))
    monkeypatch.setattr(server, "_get_lambda_client", backend)
    if tool in {"list_metrics", "describe_schema"}:
        result = await getattr(server, tool)(None, "NS")
        assert result.isError is True
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
    else:
        with pytest.raises(ValueError, match="403: Access denied"):
            await server._metric_tool(None, tool, "NS", Mock())
    backend.assert_not_called()


# VS00-AUTH-01: remove these fixture tests together with the temporary local adapter.
_NS = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"


@pytest.fixture
def local_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "schema.json"
    path.write_text(
        json.dumps(
            {
                "namespaceId": _NS,
                "ontologyVersion": "v1",
                "classes": [
                    {"uri": "urn:Customer", "label": "Customer"},
                    {
                        "uri": "https://example.org/sales#Order",
                        "label": "Order",
                        "properties": [{"uri": "urn:amount", "label": "Amount"}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SCL_VS00_SCHEMA_FILE", str(path))
    monkeypatch.setenv("SCL_AUTH_ENABLED", "false")
    monkeypatch.setenv("SCL_MCP_HOST", "127.0.0.1")
    monkeypatch.delenv("SCL_MCP_MODE", raising=False)
    monkeypatch.setattr(server, "config", server.MCPConfig())
    return path


async def test_local_schema_without_identity(local_schema: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backend = Mock(side_effect=AssertionError("local schema must not contact Lambda"))
    monkeypatch.setattr(server, "_get_lambda_client", backend)
    result = await server.describe_schema(None, _NS, maxResults=1, classFilter="https://example.org/sales#")
    assert result.isError is False
    data = result.structuredContent["result"]
    assert data["state"] == "OK"
    assert data["ontologyVersion"] == "v1"
    assert data["classes"][0]["properties"] == [{"uri": "urn:amount", "label": "Amount"}]
    result = await server.describe_schema(None, _NS, includeProperties=False, maxResults=1)
    assert result.structuredContent["result"]["classes"] == [{"uri": "urn:Customer", "label": "Customer"}]
    result = await server.describe_schema(None, _NS, classFilter="urn:Missing")
    assert result.structuredContent["result"]["state"] == "EMPTY"
    assert (await server.list_metrics(None, _NS)).isError
    backend.assert_not_called()


async def test_local_schema_never_falls_back(local_schema: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backend = Mock(side_effect=AssertionError("no cloud fallback"))
    monkeypatch.setattr(server, "_get_lambda_client", backend)
    other = await server.describe_schema(None, "2bb5a65c-8931-436c-8860-fd73adc690ac")
    assert other.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
    monkeypatch.setattr(server.config, "auth_enabled", True)
    assert (await server.describe_schema(None, _NS)).isError
    monkeypatch.setattr(server.config, "auth_enabled", False)
    local_schema.write_text("{", encoding="utf-8")
    broken = await server.describe_schema(None, _NS)
    assert broken.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
    assert str(local_schema) not in broken.content[0].text
    local_schema.unlink()
    assert (await server.describe_schema(None, _NS)).isError
    backend.assert_not_called()
