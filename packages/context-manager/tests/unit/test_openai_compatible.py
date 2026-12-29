# SPDX-License-Identifier: Apache-2.0
"""Chat Completions wire contract, with no network or model dependency."""

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from coa_serve.clients.openai_compatible import ModelFailure, create_client

pytestmark = pytest.mark.asyncio


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    key = tmp_path / "key"
    key.write_text("private-test-key\n")
    path = tmp_path / "model.toml"
    monkeypatch.setenv("COA_LLM_CONFIG_FILE", str(path))

    def load(**overrides):
        opts = dict(model="deepseek-sql", api_key_file=str(key), base_url="https://gateway.internal/a/v1")
        opts.update(overrides)
        path.write_text("[chat]\n" + "".join(f"{k}={json.dumps(v)}\n" for k, v in opts.items()))
        return create_client()

    return load


@pytest.mark.parametrize(
    ("model", "field", "temp"),
    [
        ("deepseek-sql", "max_tokens", True),
        ("glm-sql", "max_tokens", False),
        ("minimax-sql", "max_completion_tokens", False),
    ],
)
async def test_wire(config, model, field, temp, monkeypatch, caplog):
    client = config(model=model, token_field=field, send_temperature=temp, max_output_tokens=128)
    assert "private-test-key" not in repr(client)

    async def handle(self, request, **kwargs):
        assert str(request.url) == "https://gateway.internal/a/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer private-test-key"
        data = json.loads(request.content)
        assert data.pop("messages") == [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "schema-private"},
            {"role": "user", "content": "question"},
        ]
        assert data == {"model": model, field: 128, **({"temperature": 0} if temp else {})}
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "reasoning_content": "ignore", "content": "SELECT 1"},
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", handle)
    with caplog.at_level(logging.INFO):
        assert (
            await client.converse("schema-private", system="rules", guard_content="question", temperature=0)
        ).text == "SELECT 1"
    assert "private-test-key" not in caplog.text and "schema-private" not in caplog.text


@pytest.mark.parametrize(
    "override",
    [
        dict(base_url="http://outside"),
        dict(base_url="https://user@x"),
        dict(api_key_file="relative"),
        dict(model=""),
        dict(timeout_seconds=-1),
        dict(token_field="x"),
        dict(max_output_tokens=True),
        dict(ca_bundle_file="/missing"),
        dict(extra="x"),
        dict(send_temperature=1),
    ],
)
async def test_invalid(config, override):
    with pytest.raises(ValueError):
        config(**override)


@pytest.mark.parametrize(
    "status,reason,message",
    [
        (401, "stop", {}),
        (429, "stop", {}),
        (302, "stop", {}),
        (200, "length", {"content": "SELECT"}),
        (200, "stop", {"content": " "}),
        (200, "stop", {"reasoning_content": "x"}),
        (200, "stop", {"content": "<think>x</think>SELECT"}),
        (200, "stop", {"content": "SELECT", "tool_calls": [{}]}),
    ],
)
async def test_errors(config, monkeypatch, status, reason, message):
    response = httpx.Response(
        status, json={"choices": [{"finish_reason": reason, "message": {"role": "assistant", **message}}]}
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=response))
    with pytest.raises(ModelFailure):
        await config().converse("test")


async def test_cancel_timeout_and_guard(config, monkeypatch):
    post = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    client = config()
    with pytest.raises(ModelFailure):
        await client.converse("test", guardrail_id="required")
    post.assert_not_called()
    with pytest.raises(asyncio.CancelledError):
        await client.converse("test")
    post.side_effect = httpx.ReadTimeout("hidden")
    with pytest.raises(ModelFailure, match="^timeout$"):
        await client.converse("test")
