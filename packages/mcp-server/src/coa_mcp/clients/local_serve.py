# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local Serve client: one invoke call to the trusted loopback Serve entry.

The local HTTP MCP forwards an explicitly pinned query to the independently
started Serve process through this client. It satisfies the same ``invoke``
shape the native AgentCore client exposes, so ``execute_query`` treats both
surfaces identically — payload keys, the ``{result, requestId, sessionId}``
envelope and the error mapping are unchanged.

Trust boundaries:

* the endpoint is a loopback URL validated at construction; forwarding never
  follows a redirect, so a moved target cannot capture the credential;
* the bearer token travels only on this one request, only in the
  ``Authorization`` header, and is never logged, cached or echoed;
* Serve errors arrive as the controlled body Serve produces (``statusCode``
  plus caller-safe fields); transport failures map onto a caller-safe 503.
"""

from __future__ import annotations

from urllib.parse import urlparse

import httpx
import structlog

from .context_manager import ContextManagerError

logger = structlog.get_logger(__name__)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class LocalServeEndpointError(ValueError):
    """The configured Serve endpoint is not a loopback HTTP URL."""


def validate_loopback_endpoint(endpoint: str) -> str:
    """Return *endpoint* only when it addresses loopback over plain http.

    The local Serve entry runs on this host; a non-loopback or non-http URL is
    a configuration error that must fail before any token exists to forward.
    """
    parsed = urlparse(endpoint.strip())
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise LocalServeEndpointError(f"query endpoint must be an http URL on a loopback host, got {endpoint!r}")
    if parsed.query or parsed.fragment or parsed.username or parsed.password or parsed.params:
        raise LocalServeEndpointError(f"query endpoint must be a plain URL, got {endpoint!r}")
    return endpoint.rstrip("/")


class LocalServeClient:
    """Calls the local Serve entry with the caller's own bearer token."""

    def __init__(
        self,
        *,
        endpoint: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        """Fix the endpoint, the per-call timeout and an optional test transport.

        Args:
            endpoint: The loopback ``/invoke`` URL of the local Serve entry.
            timeout_s: Hard wall-clock bound for one forward; the caller's
                ``timeoutMs`` (if any) stays the narrower budget inside the
                payload, this bounds only the transport.
            transport: Injectable async transport for tests; production leaves
                it unset so httpx opens a real loopback connection.
        """
        self._endpoint = validate_loopback_endpoint(endpoint)
        self._timeout_s = timeout_s
        self._transport = transport

    @property
    def endpoint(self) -> str:
        """The validated loopback endpoint this client forwards to."""
        return self._endpoint

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        """POST one query payload to the Serve entry with the request's token.

        ``runtime_session_id`` is accepted for shape compatibility with the
        native client and deliberately unused: an explicit local query is
        stateless, and no runtime session exists to route to.

        Raises:
            ContextManagerError: Serve answered a controlled error body, or the
                transport failed before an answer existed.
        """
        headers = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else {}
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self._timeout_s,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = await client.post(self._endpoint, json=payload, headers=headers)
        except httpx.HTTPError as error:
            logger.info("local_serve_transport_failed", error_type=type(error).__name__)
            raise ContextManagerError(503, "The service is unavailable.") from None
        if response.status_code != 200:
            # The Serve entry answers controlled errors with HTTP 200 bodies;
            # any other status means the entry is gone, misrouted or moved —
            # a redirect is never followed and its body is never echoed.
            logger.info("local_serve_http_error", status=response.status_code)
            raise ContextManagerError(503, "The service is unavailable.")
        try:
            body = response.json()
        except ValueError:
            raise ContextManagerError(502, "The service is unavailable.") from None
        if not isinstance(body, dict):
            raise ContextManagerError(502, "The service is unavailable.")
        return body
