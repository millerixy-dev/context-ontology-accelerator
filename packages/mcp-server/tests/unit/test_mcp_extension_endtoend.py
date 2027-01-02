# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""End-to-end tests: the native ``/mcp`` surface started with the extension assembly.

Real FastMCP server over streamable HTTP, real RS256 token validation against a
mocked loopback JWKS, real route selection and constraint checking, and the
extension started exactly as ``python -m coa_mcp`` does — with discovery and the
recording SQL client only and no Cypher endpoint configured. Only the binding
store, the Cedar service, the ontology read and the native default-path identity
are stubs, so each test asserts which route served a request through the wire.

The FastMCP singleton caches its session manager, so the server is started once
per module; each test starts from cleared evidence.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
import uvicorn
from coa_mcp import backend_dispatch, backend_extension, local_native, server
from coa_mcp.auth.claims import ClaimsExtractionError
from coa_mcp.local_auth.oidc_binding import BindingUnavailableError
from coa_mcp.local_auth.service import Decision
from coa_mcp.local_discovery import DiscoveryResult
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from pytest import MonkeyPatch

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
ISSUER = "http://127.0.0.1:9/realms/coa-local-test"  # never contacted; JWKS is mocked
AUDIENCE = "coa-local-api"
KID = "kid-mcpx-e2e"
SQL_ENDPOINT = "http://127.0.0.1:8903/invoke"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk() -> dict[str, Any]:
    numbers = _PRIVATE_KEY.public_key().public_numbers()

    def b64(value: int, length: int) -> str:
        return jwt.utils.base64url_encode(value.to_bytes(length, byteorder="big")).decode()

    return {"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256", "n": b64(numbers.n, 256), "e": b64(numbers.e, 3)}


_FORGED_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(sub: str = "subject-a") -> str:
    """Sign an RS256 access token carrying the claims the validator checks."""
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": sub,
        "aud": AUDIENCE,
        "azp": "coa-local-mcp",
        "exp": int(time.time()) + 3600,
        "coa_token_use": "access",
    }
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})


def make_forged_token() -> str:
    """A well-formed token signed by a key the trusted JWKS never published."""
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": "subject-a",
        "aud": AUDIENCE,
        "azp": "coa-local-mcp",
        "exp": int(time.time()) + 3600,
        "coa_token_use": "access",
    }
    return jwt.encode(claims, _FORGED_KEY, algorithm="RS256", headers={"kid": KID})


class StubBindingStore:
    """Issuer+subject to principal mapping with per-request read evidence."""

    def __init__(self) -> None:
        self.bindings = {"subject-a": "alice", "subject-b": "bob"}
        self.calls: list[tuple[str, str]] = []

    def resolve(self, *, issuer: str, subject: str) -> str | None:
        self.calls.append((issuer, subject))
        return self.bindings.get(subject)


class StubService:
    """Cedar service stand-in: allow every action unless the test pins decisions."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.decisions: dict[str, tuple[bool, str]] | None = None

    def require(self, identity: Any, action: str, domain: str, **kwargs: Any) -> Decision:
        self.calls.append((action, domain))
        if self.decisions is not None:
            allowed, code = self.decisions.get(action, (True, "ALLOWED"))
        else:
            allowed, code = True, "ALLOWED"
        return Decision(code=code, allowed=allowed, global_roles=[], resource_roles=[])


class RecordingSqlClient:
    """Same invoke protocol as the loopback SQL entry, sanitized evidence."""

    def __init__(self) -> None:
        self.invocations = 0
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        self.invocations += 1
        self.calls.append(
            {
                "target": SQL_ENDPOINT,
                "payload_keys": sorted(payload.keys()),
                "options": {
                    key: value
                    for key, value in payload.get("options", {}).items()
                    if key in {"mode", "tierOverride", "strategy", "execute", "maxResults", "timeoutMs"}
                },
                "profile": payload.get("profile"),
                "request_id": payload.get("requestId"),
                "token_length": len(bearer_token),
            }
        )
        return {
            "result": {"resultRows": [], "rowCount": 0},
            "requestId": payload.get("requestId"),
            "sessionId": None,
        }


def write_oidc_config(path: Path) -> None:
    """Persist the trusted issuer configuration the validator reads."""
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "issuers": [
                    {
                        "issuer": ISSUER,
                        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                        "clients": ["coa-local-mcp", "coa-local-api"],
                        "audience": AUDIENCE,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def write_trust_config(path: Path) -> None:
    """Persist the trusted principal configuration the identity provider reads.

    ``bob`` is registered but disabled: resolving it must deny the request.
    """
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "principals": {
                    "alice": {
                        "user_id": "alice",
                        "email": "alice@example.com",
                        "email_verified": True,
                        "enabled": True,
                    },
                    "bob": {"user_id": "bob", "enabled": False},
                },
                "groups": {},
            }
        ),
        encoding="utf-8",
    )


def reserve_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RunningServer:
    """The started native server plus every observable the tests assert on."""

    def __init__(self, port: int, store: StubBindingStore, service: StubService) -> None:
        self.port = port
        self.store = store
        self.service = service
        self.discovery_calls: list[dict[str, Any]] = []
        self.audit_calls: list[tuple[Any, str, str | None, dict[str, Any]]] = []
        self.client: RecordingSqlClient | None = None

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def reset_evidence(self) -> None:
        """Clear every recorded observable so each test starts from zero."""
        self.discovery_calls.clear()
        self.audit_calls.clear()
        self.store.calls.clear()
        self.service.calls.clear()
        assert self.client is not None
        self.client.calls.clear()
        self.client.invocations = 0


@pytest.fixture(scope="module")
def native_server(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """Start the native FastMCP server once with the extension installed."""
    from coa_mcp.config import MCPConfig
    from coa_mcp.local_auth import http_identity

    tmp_path = tmp_path_factory.mktemp("mcpx-e2e")
    env_names = [
        "COA_AUTH_ENDPOINT",
        "COA_AUTH_ENDPOINT_PORT",
        "COA_AUTH_REGION",
        "COA_AUTH_ROLES_TABLE",
        "COA_AUTH_RRM_TABLE",
        "COA_AUTH_ACCESS_KEY_ID",
        "COA_AUTH_SECRET_ACCESS_KEY",
        "COA_VS01_READER_USER",
        "COA_VS01_READER_PASSWORD",
        "COA_LPG_CYPHER_ENABLED",
        "COA_LPG_CYPHER_TARGET_VERSION",
        "SCL_MCPX_OIDC_CONFIG",
        "SCL_MCPX_TRUST_CONFIG",
        "SCL_MCPX_STATE_DIR",
        "SCL_MCPX_SQL_ENDPOINT",
        "SCL_MCPX_SQL_NAMESPACES",
    ]
    saved = {name: os.environ.get(name) for name in env_names}
    for name, value in (
        ("COA_AUTH_ENDPOINT", "http://127.0.0.1:8123"),
        ("COA_AUTH_ENDPOINT_PORT", "8123"),
        ("COA_AUTH_REGION", "us-east-1"),
        ("COA_AUTH_ROLES_TABLE", "Roles"),
        ("COA_AUTH_RRM_TABLE", "RRM"),
        ("COA_AUTH_ACCESS_KEY_ID", "test"),
        ("COA_AUTH_SECRET_ACCESS_KEY", "test"),
        ("COA_VS01_READER_USER", "reader"),
        ("COA_VS01_READER_PASSWORD", "pw"),
        ("COA_LPG_CYPHER_ENABLED", "1"),
        ("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0"),
        ("SCL_MCPX_OIDC_CONFIG", str(tmp_path / "oidc.json")),
        ("SCL_MCPX_TRUST_CONFIG", str(tmp_path / "trust.json")),
        ("SCL_MCPX_STATE_DIR", str(tmp_path)),
        ("SCL_MCPX_SQL_ENDPOINT", SQL_ENDPOINT),
        ("SCL_MCPX_SQL_NAMESPACES", RETAIL),
    ):
        os.environ[name] = value
    write_oidc_config(tmp_path / "oidc.json")
    write_trust_config(tmp_path / "trust.json")

    mp = MonkeyPatch()
    store = StubBindingStore()
    service = StubService()
    running = RunningServer(reserve_port(), store, service)

    try:
        mp.setattr(http_identity, "BindingStore", lambda dao: store)
        mp.setattr(backend_extension, "build_explicit_service", lambda endpoint: service)

        def stub_resolve_schema(
            state_dir: Path,
            namespace_id: str,
            *,
            limit: int,
            include_properties: bool,
            class_filter: str | None,
            username: str,
            password: str,
            **kwargs: Any,
        ) -> DiscoveryResult:
            running.discovery_calls.append({"namespace_id": namespace_id, "limit": limit, "username": username})
            return DiscoveryResult(
                payload={
                    "state": "OK",
                    "classes": [{"iri": "http://example.com/retail#Order", "properties": ["orderId", "amount"]}],
                    "ontologyVersion": "r-1",
                }
            )

        mp.setattr(backend_dispatch, "resolve_schema", stub_resolve_schema)
        # The native default path's identity layer is not this harness's surface; the
        # route scoping tests only need it to refuse without any backend forward.
        mp.setattr(
            server, "extract_caller_identity", lambda header: (_ for _ in ()).throw(ClaimsExtractionError("refused"))
        )
        mp.setattr(
            server,
            "log_tool_invocation",
            lambda caller, tool_name, namespace_id, **kwargs: running.audit_calls.append(
                (caller, tool_name, namespace_id, kwargs)
            ),
        )

        recording_client = RecordingSqlClient()
        running.client = recording_client
        config = MCPConfig()
        # Started exactly as the entrypoint does: no SCL_LOCAL_* is set, so no
        # Cypher endpoint exists — discovery and the recording SQL client only.
        assert local_native.install(config) is False
        assert backend_extension.install(config, query_client_factory=lambda: recording_client) is True

        app = server.mcp.streamable_http_app()
        uvi = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=running.port, log_level="critical", lifespan="on")
        )
        thread = threading.Thread(target=uvi.run, daemon=True)
        thread.start()
        deadline = time.time() + 10
        while not uvi.started and time.time() < deadline:
            time.sleep(0.05)
        assert uvi.started, "uvicorn did not start in time"

        yield running
    finally:
        uvi.should_exit = True
        thread.join(timeout=5)
        backend_dispatch.reset_selector()
        assert backend_extension._STATE is not None
        backend_extension._STATE.shutdown(wait=False)
        backend_extension._STATE = None
        mp.undo()
        for env_name, previous in saved.items():
            if previous is None:
                os.environ.pop(env_name, None)
            else:
                os.environ[env_name] = previous


@pytest.fixture()
def jwks_mock() -> Any:
    """Serve the test JWKS without any network access for the token validator."""

    class FakeResponse:
        is_redirect = False
        is_permanent_redirect = False

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"keys": [_jwk()]}

    with MonkeyPatch.context() as mp:
        mp.setattr("coa_mcp.local_auth.oidc_token.requests.get", lambda *a, **k: FakeResponse())
        yield


@pytest.fixture(autouse=True)
def fresh_evidence(native_server: RunningServer, jwks_mock: None) -> Any:
    running = native_server
    running.reset_evidence()
    yield
    running.reset_evidence()


async def open_session(native_server: RunningServer, token: str) -> Any:
    """Open an initialized MCP client session with one fixed Bearer token."""
    context = streamablehttp_client(native_server.mcp_url, headers={"Authorization": f"Bearer {token}"})
    read, write, _ = await context.__aenter__()
    session = ClientSession(read, write)
    await session.__aenter__()
    await session.initialize()
    return context, session


@pytest.mark.unit
class TestExtensionSurface:
    """The native /mcp surface serves the default tool set plus extension routes."""

    async def test_tools_list_serves_the_default_15_tools(self, native_server: Any) -> None:
        running = native_server
        context, session = await open_session(running, make_token())
        try:
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            assert len(names) == 15
            assert {
                "describe_schema",
                "query",
                "list_metrics",
                "translate_sparql",
                "rag_retrieval",
                "graph_traversal",
            } <= set(names)
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

    async def test_domain_a_query_reaches_the_recording_sql_client(self, native_server: Any) -> None:
        running = native_server
        client = running.client
        token = make_token()
        context, session = await open_session(running, token)
        try:
            result = await session.call_tool(
                "query",
                {
                    "query": "零售域上月支付金额",
                    "namespaceId": RETAIL,
                    "strategy": "nl_to_sql",
                    "mode": "standard",
                    "tierOverride": 2,
                },
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.isError is False
        assert client.invocations == 1
        call = client.calls[0]
        envelope = result.structuredContent["result"]
        assert envelope["requestId"] == call["request_id"]
        assert call["options"] == {"mode": "standard", "tierOverride": 2, "strategy": "nl_to_sql", "maxResults": 1000}
        assert call["profile"]["userId"] == "alice"
        assert call["profile"]["namespace"] == RETAIL
        assert call["token_length"] == len(token)
        assert "零售域上月支付金额" not in repr(client.calls)
        assert running.service.calls == [("query", RETAIL)]
        assert running.store.calls == [(ISSUER, "subject-a")]
        audit = [entry for entry in running.audit_calls if entry[1] == "query"]
        assert audit and audit[0][0].user_id == "alice" and audit[0][2] == RETAIL
        assert audit[0][3]["correlation_id"] == call["request_id"]

    async def test_domain_b_query_stays_native(self, native_server: Any) -> None:
        running = native_server
        client = running.client
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool("query", {"query": "q", "namespaceId": LOGISTICS, "strategy": "nl_to_sql"})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        envelope = result.structuredContent["result"]
        assert envelope["code"] == "AUTHENTICATION_REQUIRED"
        assert envelope["correlationId"]
        assert client.invocations == 0
        assert running.store.calls == []

    async def test_execute_false_is_refused_before_identity(self, native_server: Any) -> None:
        running = native_server
        client = running.client
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool(
                "query",
                {
                    "query": "q",
                    "namespaceId": RETAIL,
                    "strategy": "nl_to_sql",
                    "mode": "standard",
                    "tierOverride": 2,
                    "execute": False,
                },
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        envelope = result.structuredContent["result"]
        assert envelope["code"] == "INVALID_REQUEST"
        assert client.invocations == 0
        assert running.store.calls == []

    async def test_mode_conflict_is_refused(self, native_server: Any) -> None:
        running = native_server
        client = running.client
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool(
                "query", {"query": "q", "namespaceId": RETAIL, "strategy": "nl_to_sql", "mode": "deep-reasoning"}
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert client.invocations == 0

    async def test_tier_conflict_is_refused(self, native_server: Any) -> None:
        running = native_server
        client = running.client
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool(
                "query", {"query": "q", "namespaceId": RETAIL, "strategy": "nl_to_sql", "tierOverride": 3}
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert client.invocations == 0

    async def test_describe_schema_serves_the_shared_discovery_route(self, native_server: Any) -> None:
        running = native_server
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        payload = result.structuredContent["result"]
        assert payload["state"] == "OK"
        assert payload["classes"][0]["iri"] == "http://example.com/retail#Order"
        assert running.discovery_calls[0]["namespace_id"] == RETAIL
        assert running.discovery_calls[0]["limit"] == 100
        assert running.discovery_calls[0]["username"] == "reader"
        audit = [entry for entry in running.audit_calls if entry[1] == "describe_schema"]
        assert audit and audit[0][0].user_id == "alice"

    async def test_describe_schema_serves_any_namespace_through_the_shared_route(self, native_server: Any) -> None:
        running = native_server
        context, session = await open_session(running, make_token())
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": LOGISTICS})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        # The discovery route is shared across namespaces by design — every
        # namespace is still authorized per request (Cedar stub allows).
        assert result.structuredContent["result"]["state"] == "OK"
        assert running.discovery_calls[0]["namespace_id"] == LOGISTICS


@pytest.mark.unit
class TestExtensionIdentityIsolation:
    """Every request is admitted by the extension assembly's own verify-bind-restrict-Cedar stack."""

    def _open(self, running: Any, token: str) -> Any:
        return open_session(running, token)

    async def test_view_only_principal_cannot_query(self, native_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        running = native_server
        running.service.decisions = {"query": (False, "ACCESS_DENIED")}
        context, session = await self._open(running, make_token())
        try:
            described = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
            result = await session.call_tool(
                "query",
                {"query": "q", "namespaceId": RETAIL, "strategy": "nl_to_sql", "mode": "standard", "tierOverride": 2},
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)
            running.service.decisions = None

        assert described.structuredContent["result"]["state"] == "OK"
        # A 403-grade authorization refusal keeps the query tool's own envelope.
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.client is not None and running.client.invocations == 0

    async def test_query_only_principal_cannot_discover(
        self, native_server: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        running = native_server
        running.service.decisions = {"viewOntology": (False, "ACCESS_DENIED")}
        context, session = await self._open(running, make_token())
        try:
            described = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
            result = await session.call_tool(
                "query",
                {"query": "q", "namespaceId": RETAIL, "strategy": "nl_to_sql", "mode": "standard", "tierOverride": 2},
            )
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)
            running.service.decisions = None

        assert described.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.discovery_calls == []
        assert result.structuredContent["result"]["requestId"] is not None
        assert running.client is not None and running.client.invocations == 1

    async def test_unbound_subject_is_refused_before_any_read(self, native_server: Any) -> None:
        running = native_server
        context, session = await self._open(running, make_token(sub="nobody"))
        try:
            described = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
            result = await session.call_tool("query", {"query": "q", "namespaceId": RETAIL, "strategy": "nl_to_sql"})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert described.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.store.calls == [(ISSUER, "nobody"), (ISSUER, "nobody")]
        assert running.discovery_calls == []
        assert running.client is not None and running.client.invocations == 0

    async def test_forged_token_is_refused_before_binding(self, native_server: Any) -> None:
        running = native_server
        context, session = await self._open(running, make_forged_token())
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        # The validator rejects the signature, so the binding store is never read.
        assert running.store.calls == []
        assert running.discovery_calls == []

    async def test_disabled_principal_is_refused(self, native_server: Any) -> None:
        running = native_server
        context, session = await self._open(running, make_token(sub="subject-b"))
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.discovery_calls == []
        assert running.client is not None and running.client.invocations == 0

    async def test_binding_failure_is_a_controlled_503(
        self, native_server: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        running = native_server

        def broken_resolve(*, issuer: str, subject: str) -> str | None:
            raise BindingUnavailableError("binding table unreachable")

        monkeypatch.setattr(running.store, "resolve", broken_resolve)
        context, session = await self._open(running, make_token())
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        assert running.discovery_calls == []
        assert running.client is not None and running.client.invocations == 0

    async def test_native_tool_never_uses_the_extension_identity(self, native_server: Any) -> None:
        running = native_server
        context, session = await self._open(running, make_token())
        try:
            result = await session.call_tool("list_metrics", {"namespaceId": RETAIL})
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        # The native path's identity layer is out of scope for this harness; the
        # point is that no extension dependency is consulted for a native tool.
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert running.store.calls == []
        assert running.service.calls == []
        assert running.client is not None and running.client.invocations == 0
