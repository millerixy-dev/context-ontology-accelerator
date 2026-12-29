# SPDX-License-Identifier: Apache-2.0
"""Deployment-provided Chat Completions client. No vector or AWS dependency."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import ssl
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .base import ConverseResult

logger = logging.getLogger(__name__)


class ModelFailure(RuntimeError):
    """Only a bounded error category may cross the model boundary."""


def _path(value: Any, name: str) -> Path:
    if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_file():
        raise ValueError(name)
    return Path(value)


def _read(value: Any, name: str) -> str:
    try:
        return _path(value, name).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        raise ValueError(name) from None


def _content(data: Any) -> str:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ModelFailure("invalid_choices")
    choice = choices[0]
    message = choice.get("message")
    if choice.get("finish_reason") != "stop" or not isinstance(message, dict):
        raise ModelFailure("incomplete")
    if message.get("role") != "assistant" or any(message.get(k) for k in ("tool_calls", "function_call", "refusal")):
        raise ModelFailure("unsupported_message")
    content = message.get("content")
    if (
        not isinstance(content, str)
        or not content.strip()
        or re.search(r"</?(?:think|thinking|reasoning)\b", content, re.I)
    ):
        raise ModelFailure("invalid_content")
    return content.strip()


@dataclass(frozen=True)
class OpenAICompatibleClient:
    """Immutable configuration, with a transport scoped to the calling event loop."""

    url: str
    model: str
    key: str = field(repr=False)
    verify: ssl.SSLContext
    timeout: float
    limit: int
    token_field: str
    send_temperature: bool

    async def converse(
        self,
        prompt: str,
        *,
        system: str | None = None,
        guard_content: str | None = None,
        max_tokens: int = 4096,
        temperature: float | None = None,
        guardrail_id: str | None = None,
        model_id: str | None = None,
        effort: str | None = None,
        thinking: bool | None = None,
        cache_system: bool = False,
        cache_prompt: bool = False,
    ) -> ConverseResult:
        """Use the configured deployment only. Keep the question separate from schema text."""
        if guardrail_id or (model_id and model_id != self.model) or effort or thinking:
            raise ModelFailure("unsupported_option")
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        if guard_content:
            messages.append({"role": "user", "content": guard_content})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            self.token_field: min(max_tokens, self.limit),
        }
        if self.send_temperature and temperature is not None:
            payload["temperature"] = temperature
        started = time.monotonic()
        outcome = "cancelled"
        request_id = uuid.uuid4().hex
        try:
            async with (
                asyncio.timeout(self.timeout),
                httpx.AsyncClient(
                    verify=self.verify, trust_env=False, follow_redirects=False, timeout=self.timeout
                ) as client,
            ):
                response = await client.post(
                    self.url, json=payload, headers={"Authorization": f"Bearer {self.key}", "X-Request-ID": request_id}
                )
            if response.status_code != 200:
                raise ModelFailure(f"http_{response.status_code}")
            result = _content(response.json())
            outcome = "stop"
            return ConverseResult(text=result, stop_reason="end_turn")
        except ModelFailure as exc:
            outcome = str(exc)
            raise
        except (TimeoutError, httpx.TimeoutException):
            outcome = "timeout"
        except (httpx.HTTPError, ValueError, RecursionError):
            outcome = "transport_or_json"
        finally:
            logger.info(
                "chat request=%s model=%s outcome=%s ms=%d",
                request_id,
                self.model,
                outcome,
                (time.monotonic() - started) * 1000,
            )
        raise ModelFailure(outcome)


def create_client() -> OpenAICompatibleClient:
    """Load the deployment's TOML and secret once, before accepting traffic."""
    try:
        doc = tomllib.loads(_read(os.getenv("COA_LLM_CONFIG_FILE"), "COA_LLM_CONFIG_FILE"))
    except tomllib.TOMLDecodeError:
        raise ValueError("COA_LLM_CONFIG_FILE") from None
    c = doc.get("chat")
    if (
        set(doc) != {"chat"}
        or not isinstance(c, dict)
        or set(c)
        - {
            "base_url",
            "model",
            "api_key_file",
            "timeout_seconds",
            "max_output_tokens",
            "token_field",
            "send_temperature",
            "ca_bundle_file",
        }
    ):
        raise ValueError("chat")
    base = c.get("base_url")
    if not isinstance(base, str) or re.search(r"[\s?#\\]", base):
        raise ValueError("base_url")
    try:
        u = urlsplit(base)
        if (
            not u.hostname
            or u.username is not None
            or u.port == 0
            or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in {"127.0.0.1", "::1", "localhost"}))
        ):
            raise ValueError
    except ValueError:
        raise ValueError("base_url") from None
    model = c.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[\w./:-]{1,256}", model):
        raise ValueError("model")
    key = _read(c.get("api_key_file"), "api_key_file")
    if not re.fullmatch(r"[!-~]+", key):
        raise ValueError("api_key_file")
    timeout = c.get("timeout_seconds", 30)
    if type(timeout) not in (float, int) or not 0 < timeout <= 86400 or not math.isfinite(timeout):
        raise ValueError("timeout_seconds")
    limit = c.get("max_output_tokens", 2048)
    if type(limit) is not int or limit <= 0:
        raise ValueError("max_output_tokens")
    token_field = c.get("token_field", "max_tokens")
    if token_field not in ("max_tokens", "max_completion_tokens"):
        raise ValueError("token_field")
    temp = c.get("send_temperature", True)
    if type(temp) is not bool:
        raise ValueError("send_temperature")
    try:
        ca = _path(c["ca_bundle_file"], "ca_bundle_file") if "ca_bundle_file" in c else None
        verify = ssl.create_default_context(cafile=str(ca) if ca else None)
    except (ValueError, OSError):
        raise ValueError("ca_bundle_file") from None
    url = base.rstrip("/").removesuffix("/chat/completions") + "/chat/completions"
    return OpenAICompatibleClient(url, model, key, verify, timeout, limit, token_field, temp)
