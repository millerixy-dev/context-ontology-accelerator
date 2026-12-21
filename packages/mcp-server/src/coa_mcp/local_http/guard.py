# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pure ASGI guard: transport source checks, per-request authentication, identity.

The guard runs before the MCP SDK on every request that reaches the wrapped
ASGI app — initialization, notifications, tool listing, calls and transport
helper requests alike. Order is fixed and audit-visible:

1. allocate a server-side correlation id and echo it on every response;
2. Host header must match the actual loopback bind address and port (421);
3. a present Origin header must match the approved origins exactly (403),
   even when no credential is supplied;
4. exactly one Bearer credential is required (401); format and claim checks
   stay in the shared validator;
5. the verified ``azp`` must belong to the MCP route client set and the
   trusted local principal is re-resolved for this request only (403 / 503).

Non-HTTP scopes (``lifespan``) pass through untouched. Blocking token and
binding work runs on a bounded worker pool under a hard timeout; no identity
or decision is ever cached across requests.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from coa_mcp.local_auth.identity import IdentityUnavailableError
from coa_mcp.local_auth.oidc_identity import (
    IdentityDeniedError,
    OidcIdentityUnavailableError,
)
from coa_mcp.local_auth.oidc_token import (
    LocalOidcDependencyError,
    LocalOidcError,
)

from .audit import (
    LAYER_AUTH_FAILED,
    LAYER_HOST_FORBIDDEN,
    LAYER_IDENTITY_DENIED,
    LAYER_ORIGIN_FORBIDDEN,
    LAYER_SERVICE_UNAVAILABLE,
    AuditSink,
    LocalHttpAudit,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
CALL_CONTEXT_KEY = "coa_local_http_call"
AUTH_TIMEOUT_DETAIL = "authentication_timeout"
CORRELATION_HEADER = "x-coa-correlation-id"

# Fixed, caller-safe messages: one per transport-safe code, never derived
# from exception text or request material.
_SAFE_MESSAGES = {
    "HOST_FORBIDDEN": "The request host is not allowed.",
    "ORIGIN_FORBIDDEN": "The request origin is not allowed.",
    "AUTHENTICATION_REQUIRED": "Authentication is required.",
    "NAMESPACE_UNAVAILABLE": "The namespace is unavailable.",
    "SERVICE_UNAVAILABLE": "The service is unavailable.",
}


def is_loopback_host(host: str) -> bool:
    """True when *host* is one of the accepted loopback bind addresses."""
    return host in LOOPBACK_HOSTS


def _host_aliases(host: str) -> tuple[str, ...]:
    """Header spellings that address the same loopback listener."""
    if host == "::1":
        return ("[::1]", "localhost")
    if host == "localhost":
        return ("localhost", "127.0.0.1", "[::1]")
    return (host, "localhost")


def allowed_host_values(host: str, port: int) -> frozenset[str]:
    """Exact Host header values accepted for a loopback listener.

    The comparison includes the port and, for port 80, the port-less form.
    IPv6 loopback uses the bracketed spelling; ``localhost`` is accepted as
    an alias of the same loopback listener.
    """
    values: set[str] = set()
    for alias in _host_aliases(host):
        values.add(f"{alias}:{port}".lower())
        if port == 80:
            values.add(alias.lower())
    return frozenset(values)


def allowed_origin_values(host: str, port: int) -> frozenset[str]:
    """Loopback origin URLs derived from the actual listener address."""
    return frozenset(f"http://{alias}:{port}" for alias in _host_aliases(host))


@dataclass(frozen=True)
class LocalHttpCallContext:
    """The immutable per-request identity and correlation id for tools."""

    identity: Any
    correlation_id: str


def call_context(ctx: Any) -> LocalHttpCallContext | None:
    """Read the guarded per-request context from a FastMCP ``Context``.

    Shared by every registered local tool: the identity and correlation id
    were admitted by the guard for this request only, so a tool must re-read
    them on every dispatch rather than hold them across calls.
    """
    try:
        request = ctx.request_context.request
    except (AttributeError, ValueError):
        return None
    if request is None or not hasattr(request, "state"):
        return None
    return getattr(request.state, CALL_CONTEXT_KEY, None)


def _header_values(scope: dict, name: str) -> list[str]:
    """Collect every raw header value for a lower-case header name."""
    return [
        value.decode("latin-1")
        for header, value in scope.get("headers") or []
        if header.decode("latin-1").lower() == name
    ]


class GuardMiddleware:
    """ASGI middleware enforcing source, credential and identity checks."""

    def __init__(
        self,
        app: Any,
        *,
        validator: Any,
        identity_provider_factory: Callable[[], Any],
        allowed_hosts: frozenset[str],
        allowed_origins: frozenset[str],
        mcp_allowed_clients: frozenset[str],
        executor: ThreadPoolExecutor,
        request_timeout_s: float,
        audit_sink: AuditSink,
        correlation_factory: Callable[[], str] | None = None,
    ) -> None:
        """Wire the guard; every dependency is injected and immutable."""
        self._app = app
        self._validator = validator
        self._identity_provider_factory = identity_provider_factory
        self._allowed_hosts = {value.lower() for value in allowed_hosts}
        self._allowed_origins = set(allowed_origins)
        self._mcp_allowed_clients = frozenset(mcp_allowed_clients)
        self._executor = executor
        self._request_timeout_s = request_timeout_s
        self._audit_sink = audit_sink
        self._correlation_factory = correlation_factory or (lambda: uuid.uuid4().hex)

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        """Guard HTTP scopes; other scopes pass through unchanged."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        correlation_id = self._correlation_factory()
        rejection, identity = await self._admit(scope)
        if rejection is not None:
            layer, status, code, detail = rejection
            self._audit(correlation_id, status, layer, detail=detail)
            await _respond(send, status, code, correlation_id)
            return
        # Only the immutable identity and the correlation id enter the
        # request scope; nothing about decisions or grants is stored.
        scope.setdefault("state", {})[CALL_CONTEXT_KEY] = LocalHttpCallContext(
            identity=identity, correlation_id=correlation_id
        )
        await self._app(scope, receive, _inject_correlation(send, correlation_id))

    # -- admission pipeline ----------------------------------------------------

    async def _admit(self, scope: dict) -> tuple[tuple[str, int, str, str] | None, Any]:
        """Run source then credential checks; return (rejection, identity)."""
        source = self._source_rejection(scope)
        if source is not None:
            return source, None
        return await self._authenticate(scope)

    def _source_rejection(self, scope: dict) -> tuple[str, int, str, str] | None:
        """Host and Origin checks; both run before any credential processing."""
        hosts = _header_values(scope, "host")
        if len(hosts) != 1 or hosts[0].strip().lower() not in self._allowed_hosts:
            return (LAYER_HOST_FORBIDDEN, 421, "HOST_FORBIDDEN", "host_mismatch")
        origins = _header_values(scope, "origin")
        if origins:
            if len(origins) != 1:
                return (LAYER_ORIGIN_FORBIDDEN, 403, "ORIGIN_FORBIDDEN", "origin_duplicate")
            if origins[0].strip() not in self._allowed_origins:
                return (LAYER_ORIGIN_FORBIDDEN, 403, "ORIGIN_FORBIDDEN", "origin_not_allowed")
        return None

    async def _authenticate(self, scope: dict) -> tuple[tuple[str, int, str, str] | None, Any]:
        """Bearer validation and per-request principal resolution."""
        auth_headers = _header_values(scope, "authorization")
        if not auth_headers:
            return (LAYER_AUTH_FAILED, 401, "AUTHENTICATION_REQUIRED", "missing_bearer"), None
        if len(auth_headers) > 1:
            return (LAYER_AUTH_FAILED, 401, "AUTHENTICATION_REQUIRED", "duplicate_credentials"), None
        loop = asyncio.get_running_loop()
        try:
            token = await asyncio.wait_for(
                loop.run_in_executor(
                    self._executor,
                    lambda: self._validator.validate(auth_headers[0]),
                ),
                self._request_timeout_s,
            )
            if token.client_id not in self._mcp_allowed_clients:
                raise LocalOidcError("client_not_permitted_for_mcp")
            provider = self._identity_provider_factory()
            identity = await asyncio.wait_for(
                loop.run_in_executor(self._executor, lambda: provider.resolve(token)),
                self._request_timeout_s,
            )
        except LocalOidcError as exc:
            return (LAYER_AUTH_FAILED, 401, "AUTHENTICATION_REQUIRED", str(exc)), None
        except LocalOidcDependencyError as exc:
            return (LAYER_SERVICE_UNAVAILABLE, 503, "SERVICE_UNAVAILABLE", str(exc)), None
        except IdentityDeniedError as exc:
            return (LAYER_IDENTITY_DENIED, 403, "NAMESPACE_UNAVAILABLE", str(exc)), None
        except (OidcIdentityUnavailableError, IdentityUnavailableError) as exc:
            return (LAYER_SERVICE_UNAVAILABLE, 503, "SERVICE_UNAVAILABLE", str(exc)), None
        except TimeoutError:
            return (LAYER_SERVICE_UNAVAILABLE, 503, "SERVICE_UNAVAILABLE", AUTH_TIMEOUT_DETAIL), None
        except Exception as exc:  # unexpected dependency failure stays caller-safe
            detail = f"identity_unexpected:{type(exc).__name__}"
            return (LAYER_SERVICE_UNAVAILABLE, 503, "SERVICE_UNAVAILABLE", detail), None
        return None, identity

    # -- audit -----------------------------------------------------------------

    def _audit(self, correlation_id: str, status: int, layer: str, *, detail: str) -> None:
        """Persist one sanitized guard rejection record; failures never raise."""
        record = LocalHttpAudit(correlation_id=correlation_id, status=status, reject_layer=layer, detail=detail)
        with contextlib.suppress(Exception):
            self._audit_sink.write(record.as_dict())


def _inject_correlation(send: Callable, correlation_id: str) -> Callable:
    """Wrap ``send`` so every response carries the correlation header."""

    async def wrapper(message: dict) -> None:
        if message["type"] == "http.response.start":
            headers = list(message.get("headers") or [])
            headers.append((CORRELATION_HEADER.encode("latin-1"), correlation_id.encode("latin-1")))
            message = {**message, "headers": headers}
        await send(message)

    return wrapper


async def _respond(send: Callable, status: int, code: str, correlation_id: str) -> None:
    """Write a fixed safe-code JSON rejection with the correlation header."""
    payload = json.dumps({"code": code, "message": _SAFE_MESSAGES[code], "correlationId": correlation_id}).encode(
        "utf-8"
    )
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(payload)).encode("latin-1")),
        (CORRELATION_HEADER.encode("latin-1"), correlation_id.encode("latin-1")),
    ]
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})
