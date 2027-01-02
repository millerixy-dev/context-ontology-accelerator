# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""End-to-end tests: real Uvicorn + MCP client against the guarded local server.

The stack is real — the SDK transport, the ASGI guard, the raw-argument
adapter, the token validator (RS256 against a mocked loopback JWKS), the
``OidcIdentityProvider`` with a real trusted-config file and a stub binding
store, and the FastMCP tool wiring. Only the Cedar service and the Fuseki
discovery are recording stubs, so each test can assert exactly which layers
a request reached.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import coa_mcp.local_http.server as server_module
import httpx
import jwt
import pytest
import uvicorn
from coa_mcp.local_auth.oidc_config import IssuerConfig, TrustedOidcConfig
from coa_mcp.local_auth.oidc_identity import OidcIdentityProvider
from coa_mcp.local_auth.oidc_token import LocalAccessTokenValidator
from coa_mcp.local_auth.service import Decision
from coa_mcp.local_discovery import DiscoveryResult
from coa_mcp.local_http.audit import FileAuditSink
from coa_mcp.local_http.server import ServerDeps, build_server
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
ISSUER = "http://127.0.0.1:9/realms/coa-local-test"  # never contacted; JWKS is mocked
AUDIENCE = "coa-local-api"
KID = "kid-local-e2e"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk() -> dict[str, Any]:
    numbers = _PRIVATE_KEY.public_key().public_numbers()

    def b64(value: int, length: int) -> str:
        return jwt.utils.base64url_encode(value.to_bytes(length, byteorder="big")).decode()

    return {"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256", "n": b64(numbers.n, 256), "e": b64(numbers.e, 3)}


def make_token(
    sub: str = "subject-a",
    azp: str = "coa-local-mcp",
    namespaces: list[str] | None = None,
    *,
    audience: str = AUDIENCE,
    issuer: str = ISSUER,
    expire_offset: int = 3600,
) -> str:
    """Sign an RS256 access token carrying the claims the validator checks."""
    claims: dict[str, Any] = {
        "iss": issuer,
        "sub": sub,
        "aud": audience,
        "azp": azp,
        "exp": int(time.time()) + expire_offset,
        "coa_token_use": "access",
    }
    if namespaces is not None:
        claims["namespaces"] = namespaces
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})


class StubBindingStore:
    """Issuer+subject to principal mapping with per-request read evidence."""

    def __init__(self) -> None:
        self.bindings = {"subject-a": "alice", "subject-b": "bob"}
        self.calls: list[tuple[str, str]] = []

    def resolve(self, *, issuer: str, subject: str) -> str | None:
        self.calls.append((issuer, subject))
        return self.bindings.get(subject)


class StubService:
    """Cedar service stand-in: allow every domain unless told otherwise."""

    def __init__(self, decisions: dict[str, tuple[bool, str]] | None = None, recorder: list | None = None) -> None:
        self._decisions = decisions
        self._recorder = recorder if recorder is not None else []

    def require(
        self, identity: Any, action: str, domain: str, *, probe: Any | None = None, context: Any = None
    ) -> Decision:
        self._recorder.append((identity.user_id, action, domain))
        if self._decisions is None:
            allowed, code = True, "ALLOWED"
        else:
            allowed, code = self._decisions.get(domain, (False, "NAMESPACE_UNAVAILABLE"))
        if allowed and probe is not None:
            probe(domain)
        return Decision(code=code, allowed=allowed, global_roles=[], resource_roles=[], candidate_count=1, base_reads=1)

    @property
    def calls(self) -> list:
        return self._recorder


def discovery_payload(namespace_id: str) -> dict[str, Any]:
    if namespace_id == RETAIL:
        return {
            "state": "OK",
            "classes": [{"iri": "http://example.com/retail#Order", "properties": ["orderId", "amount"]}],
            "ontologyVersion": "r-1",
        }
    return {
        "state": "OK",
        "classes": [{"iri": "http://example.com/logistics#Order", "properties": ["shipmentId", "route"]}],
        "ontologyVersion": "r-2",
    }


def write_trust_config(path: Path) -> None:
    """Persist the trusted principal configuration the identity provider reads."""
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
                    "bob": {"user_id": "bob", "enabled": True},
                },
                "groups": {},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture()
def jwks_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the test JWKS without any network access."""

    class FakeResponse:
        is_redirect = False
        is_permanent_redirect = False

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"keys": [_jwk()]}

    monkeypatch.setattr("coa_mcp.local_auth.oidc_token.requests.get", lambda *a, **k: FakeResponse())


def reserve_port() -> int:
    """Bind and release a free loopback port for the server under test."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RunningServer:
    """The started Uvicorn server plus every observable the tests assert on."""

    def __init__(
        self,
        port: int,
        store: StubBindingStore,
        service_calls: list,
        discovery_calls: list,
        audit_path: Path,
        trust_config: Path,
    ) -> None:
        self.port = port
        self.store = store
        self.service_calls = service_calls
        self.discovery_calls = discovery_calls
        self.audit_path = audit_path
        self.trust_config = trust_config
        self.service_factory_state: dict[str, Any] = {}

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    def audit_records(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.audit_path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture()
async def running_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, jwks_mock: None) -> Any:
    """Start the guarded server once per test with fresh stubs and evidence."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    port = reserve_port()
    trust_config = tmp_path / "trust-config.json"
    write_trust_config(trust_config)
    audit_path = tmp_path / "audit.jsonl"

    trusted = TrustedOidcConfig(
        issuers=(
            IssuerConfig(
                issuer=ISSUER,
                jwks_uri=f"{ISSUER}/protocol/openid-connect/certs",
                clients=("coa-local-mcp", "coa-local-api"),
                audience=AUDIENCE,
            ),
        )
    )
    store = StubBindingStore()
    service_calls: list = []
    discovery_calls: list = []
    executor = ThreadPoolExecutor(max_workers=4)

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
        discovery_calls.append(
            {
                "namespace_id": namespace_id,
                "limit": limit,
                "include_properties": include_properties,
                "class_filter": class_filter,
            }
        )
        return DiscoveryResult(payload=discovery_payload(namespace_id))

    monkeypatch.setattr(server_module, "resolve_schema", stub_resolve_schema)

    def service_factory() -> StubService:
        factory = running_service_state.get("factory")
        if factory is not None:
            return factory()
        return StubService(recorder=service_calls)

    running_service_state: dict[str, Any] = {}

    deps = ServerDeps(
        validator=LocalAccessTokenValidator(trusted),
        identity_provider_factory=lambda: OidcIdentityProvider(
            binding_store_factory=lambda: store, identity_config_path=trust_config
        ),
        service_factory=service_factory,
        state_dir=tmp_path,
        username="reader",
        password="reader-pass",
        audit_sink=FileAuditSink(audit_path),
        executor=executor,
        request_timeout_s=5.0,
        mcp_allowed_clients=frozenset({"coa-local-mcp"}),
    )
    _mcp, guard = build_server(deps, host="127.0.0.1", port=port)

    server = uvicorn.Server(uvicorn.Config(guard, host="127.0.0.1", port=port, log_level="critical", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        await asyncio.sleep(0.05)
    assert server.started, "uvicorn did not start in time"

    running = RunningServer(port, store, service_calls, discovery_calls, audit_path, trust_config)
    running.service_factory_state = running_service_state
    running.service_factory_state["default"] = service_factory
    try:
        yield running
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        executor.shutdown(wait=False)


def raw_mcp_headers(token: str | None = None) -> dict[str, str]:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def rpc(method: str, params: dict[str, Any] | None, request_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


@pytest.fixture()
def raw_client(running_server: RunningServer) -> Any:
    return httpx.Client(base_url=running_server.base_url, timeout=5.0)


async def open_session(running_server: RunningServer, token: str) -> Any:
    """Open an initialized MCP client session with one fixed Bearer token."""
    context = streamablehttp_client(running_server.mcp_url, headers={"Authorization": f"Bearer {token}"})
    read, write, _ = await context.__aenter__()
    session = ClientSession(read, write)
    await session.__aenter__()
    await session.initialize()
    return context, session


@pytest.mark.unit
class TestProtocolSurface:
    async def test_tools_list_contains_only_describe_schema(self, running_server: RunningServer) -> None:
        context, session = await open_session(running_server, make_token())
        try:
            tools = await session.list_tools()
            assert [tool.name for tool in tools.tools] == ["describe_schema"]
            schema = tools.tools[0].inputSchema
            assert set(schema.get("properties", {})) == {
                "namespaceId",
                "maxResults",
                "includeProperties",
                "classFilter",
            }
            assert schema.get("required") == ["namespaceId"]
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

    async def test_successful_discovery_returns_domain_payload(self, running_server: RunningServer) -> None:
        context, session = await open_session(running_server, make_token())
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": RETAIL})
            assert result.isError is False
            payload = result.structuredContent["result"]
            assert payload["state"] == "OK"
            assert payload["classes"][0]["iri"] == "http://example.com/retail#Order"
            assert payload["ontologyVersion"] == "r-1"
            assert running_server.service_calls == [("alice", "viewOntology", RETAIL)]
            assert running_server.discovery_calls[0]["namespace_id"] == RETAIL
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)


@pytest.mark.unit
class TestTransportRejections:
    def test_unauthenticated_request_is_401_with_challenge(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        response = raw_client.post(
            "/mcp",
            json=rpc(
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "raw", "version": "0"}},
            ),
        )
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        body = response.json()
        assert body["code"] == "AUTHENTICATION_REQUIRED"
        assert body["correlationId"]
        assert response.headers["x-coa-correlation-id"] == body["correlationId"]
        assert running_server.store.calls == []

    def test_host_mismatch_is_421_even_with_valid_token(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp", json=rpc("tools/list", None), headers={**raw_mcp_headers(token), "Host": "evil.example"}
        )
        assert response.status_code == 421
        assert response.json()["code"] == "HOST_FORBIDDEN"
        assert running_server.store.calls == []

    def test_disallowed_origin_is_403_before_credentials(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/list", None),
            headers={**raw_mcp_headers(token), "Origin": "http://evil.example"},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "ORIGIN_FORBIDDEN"
        assert running_server.store.calls == []

    def test_approved_origin_passes_and_reaches_the_tool(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}, 7),
            headers={**raw_mcp_headers(token), "Origin": f"http://127.0.0.1:{running_server.port}"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["id"] == 7
        assert body["result"]["structuredContent"]["result"]["state"] == "OK"

    def test_missing_correlation_header_never_appears_on_guard_rejections(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        first = raw_client.post("/mcp", json=rpc("tools/list", None))
        second = raw_client.post("/mcp", json=rpc("tools/list", None))
        assert first.headers["x-coa-correlation-id"] != second.headers["x-coa-correlation-id"]


@pytest.mark.unit
class TestErrorChannels:
    def test_missing_params_name_is_jsonrpc_protocol_error(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post("/mcp", json=rpc("tools/call", {}), headers=raw_mcp_headers(token))
        assert response.status_code == 200
        body = response.json()
        assert body["error"]["code"] == -32602
        assert "result" not in body
        assert running_server.service_calls == []
        assert running_server.discovery_calls == []

    def test_unknown_tool_is_protocol_level_tool_error(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "query", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(token),
        )
        body = response.json()
        assert body["result"]["isError"] is True
        assert "structuredContent" not in body["result"]
        assert running_server.service_calls == []
        assert running_server.discovery_calls == []

    def test_boolean_max_results_uses_semantic_error_channel(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc(
                "tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL, "maxResults": True}}
            ),
            headers=raw_mcp_headers(token),
        )
        body = response.json()
        assert "error" not in body
        assert body["result"]["isError"] is True
        payload = body["result"]["structuredContent"]["result"]
        assert payload["code"] == "INVALID_REQUEST"
        assert payload["correlationId"] == response.headers["x-coa-correlation-id"]
        assert running_server.service_calls == []
        assert running_server.discovery_calls == []

    def test_unexpected_arguments_rejected_without_echo(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc(
                "tools/call",
                {"name": "describe_schema", "arguments": {"namespaceId": RETAIL, "graphName": "http://x"}},
            ),
            headers=raw_mcp_headers(token),
        )
        payload = response.json()["result"]["structuredContent"]["result"]
        assert payload["code"] == "INVALID_REQUEST"
        assert "http://x" not in json.dumps(response.json())
        assert running_server.service_calls == []


@pytest.mark.unit
class TestPerRequestIdentity:
    async def test_same_client_serves_two_identities_on_one_connection(self, running_server: RunningServer) -> None:
        alice = make_token(sub="subject-a")
        running_server.store.bindings["subject-d"] = "alice"  # another external subject bound to alice
        david_token = make_token(sub="subject-d")
        client = httpx.Client(base_url=running_server.base_url, timeout=5.0, headers=raw_mcp_headers())
        call = rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}, 1)
        first = client.post("/mcp", json=call, headers=raw_mcp_headers(alice))
        second = client.post("/mcp", json=call, headers=raw_mcp_headers(david_token))
        assert first.json()["result"]["structuredContent"]["result"]["state"] == "OK"
        assert second.json()["result"]["structuredContent"]["result"]["state"] == "OK"
        subjects = [subject for _, subject in running_server.store.calls]
        assert "subject-a" in subjects and "subject-d" in subjects

    async def test_concurrent_sessions_isolate_domains(self, running_server: RunningServer) -> None:
        import anyio

        results: dict[str, Any] = {}

        async def call_as(token: str, namespace: str, key: str) -> None:
            context, session = await open_session(running_server, token)
            try:
                result = await session.call_tool("describe_schema", {"namespaceId": namespace})
                results[key] = result.structuredContent["result"]
            finally:
                await session.__aexit__(None, None, None)
                await context.__aexit__(None, None, None)

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(call_as, make_token(sub="subject-a"), RETAIL, "retail")
            tasks.start_soon(call_as, make_token(sub="subject-b"), LOGISTICS, "logistics")

        assert results["retail"]["classes"][0]["iri"] == "http://example.com/retail#Order"
        assert results["logistics"]["classes"][0]["iri"] == "http://example.com/logistics#Order"
        assert {(user, domain) for user, _, domain in running_server.service_calls} == {
            ("alice", RETAIL),
            ("bob", LOGISTICS),
        }

    async def test_revocation_takes_effect_on_next_request(self, running_server: RunningServer) -> None:
        bob_token = make_token(sub="subject-b")
        client = httpx.Client(base_url=running_server.base_url, timeout=5.0)
        allowed = client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(bob_token),
        )
        assert allowed.json()["result"]["isError"] is False
        reads_before = len(running_server.store.calls)
        del running_server.store.bindings["subject-b"]  # operator revokes the binding
        denied = client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(bob_token),
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "NAMESPACE_UNAVAILABLE"
        assert len(running_server.store.calls) == reads_before + 1  # exactly one fresh binding read

    async def test_disabled_principal_is_403_on_next_request(self, running_server: RunningServer) -> None:
        """The trusted config is re-read per request, so a disablement bites immediately."""
        bob_token = make_token(sub="subject-b")
        client = httpx.Client(base_url=running_server.base_url, timeout=5.0)
        allowed = client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(bob_token),
        )
        assert allowed.json()["result"]["isError"] is False
        # Operator disables bob in the trusted configuration file.
        running_server.trust_config.write_text(
            json.dumps({"version": 1, "principals": {"bob": {"user_id": "bob", "enabled": False}}, "groups": {}}),
            encoding="utf-8",
        )
        denied = client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(bob_token),
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "NAMESPACE_UNAVAILABLE"


@pytest.mark.unit
class TestAuthorizationLayers:
    async def test_namespace_restriction_stops_before_roles(self, running_server: RunningServer) -> None:
        token = make_token(namespaces=[RETAIL])
        context, session = await open_session(running_server, token)
        try:
            result = await session.call_tool("describe_schema", {"namespaceId": LOGISTICS})
            payload = result.structuredContent["result"]
            assert result.isError is True
            assert payload["code"] == "NAMESPACE_UNAVAILABLE"
            assert running_server.service_calls == []  # role query never happened
            assert running_server.discovery_calls == []
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

    def test_cedar_denial_maps_to_namespace_unavailable(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        running_server.service_factory_state["factory"] = lambda: StubService(
            decisions={LOGISTICS: (False, "NAMESPACE_UNAVAILABLE")}, recorder=running_server.service_calls
        )
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": LOGISTICS}}),
            headers=raw_mcp_headers(token),
        )
        payload = response.json()["result"]["structuredContent"]["result"]
        assert payload["code"] == "NAMESPACE_UNAVAILABLE"
        assert running_server.discovery_calls == []
        assert running_server.service_calls == [("alice", "viewOntology", LOGISTICS)]

    def test_authorization_dependency_failure_maps_to_service_unavailable(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        """A per-call service construction failure stays a caller-safe 503."""

        class ExplodingService:
            def require(self, *args: Any, **kwargs: Any) -> Decision:
                raise RuntimeError("policy store unavailable")

        def broken_factory() -> ExplodingService:
            raise RuntimeError("dynamodb down")

        running_server.service_factory_state["factory"] = broken_factory
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(token),
        )
        body = response.json()
        assert body["result"]["isError"] is True
        assert body["result"]["structuredContent"]["result"]["code"] == "SERVICE_UNAVAILABLE"
        assert running_server.discovery_calls == []
        # Restore the default factory for later tests in the same class.
        running_server.service_factory_state["factory"] = None

    def test_allowed_but_unregistered_namespace_maps_to_discovery_error(
        self, running_server: RunningServer, raw_client: httpx.Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def error_resolve_schema(*args: Any, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(error="NAMESPACE_UNAVAILABLE")

        monkeypatch.setattr(server_module, "resolve_schema", error_resolve_schema)
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(token),
        )
        payload = response.json()["result"]["structuredContent"]["result"]
        assert payload["code"] == "NAMESPACE_UNAVAILABLE"
        records = running_server.audit_records()
        final = [record for record in records if record["reject_layer"] == "discovery-failed"]
        assert final and final[-1]["decision_code"] == "ALLOWED"
        assert final[-1]["code"] == "NAMESPACE_UNAVAILABLE"

    def test_max_results_500_cap_and_discovery_arguments(
        self, running_server: RunningServer, raw_client: httpx.Client
    ) -> None:
        token = make_token()
        response = raw_client.post(
            "/mcp",
            json=rpc(
                "tools/call",
                {
                    "name": "describe_schema",
                    "arguments": {"namespaceId": RETAIL, "maxResults": 5000, "includeProperties": False},
                },
            ),
            headers=raw_mcp_headers(token),
        )
        assert response.json()["result"]["isError"] is False
        assert running_server.discovery_calls[0]["limit"] == 500
        assert running_server.discovery_calls[0]["include_properties"] is False


@pytest.mark.unit
class TestAudit:
    def test_audit_is_correlated_and_sanitized(self, running_server: RunningServer, raw_client: httpx.Client) -> None:
        token = make_token()
        raw_client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}}),
            headers=raw_mcp_headers(token),
        )
        raw_client.post("/mcp", json=rpc("tools/list", None))  # unauthenticated rejection
        records = running_server.audit_records()
        assert records, "audit file must contain records"
        token_in_audit = "eyJ" in json.dumps(records) or "Bearer" in json.dumps(records)
        assert not token_in_audit
        tool_records = [record for record in records if record["action"] == "viewOntology"]
        assert tool_records and tool_records[0]["decision_code"] == "ALLOWED"
        assert tool_records[0]["principal_alias"] == "alice"
        assert tool_records[0]["correlation_id"]
        rejected = [record for record in records if record["reject_layer"] == "authentication-failed"]
        assert rejected
