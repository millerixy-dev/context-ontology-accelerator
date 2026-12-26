# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the native MCP server's generic backend dispatch of the local assembly.

The validator, identity provider, Cedar service and forward target are
recording stubs, so each test asserts which layers a dispatched request
reached and that a refused call never produced a discovery read, a forward or
a credential hand-off. The native handlers are called directly so every test
pins the full contract at once: the selector routes the request, the route's
own admission discipline raises the handler's native exception types, and the
handler keeps answering the caller-safe codes with its correlation id.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import backend_dispatch, local_native, server
from coa_mcp.auth.claims import CallerIdentity, ClaimsExtractionError
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.clients.local_serve import LocalServeEndpointError
from coa_mcp.config import MCPConfig
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_binding import BindingUnavailableError
from coa_mcp.local_auth.oidc_identity import IdentityDeniedError, RequestIdentity
from coa_mcp.local_auth.oidc_token import JwksUnavailableError, LocalOidcError, VerifiedAccessToken
from coa_mcp.local_auth.service import SERVICE_UNAVAILABLE, VIEW_ONTOLOGY, Decision
from coa_mcp.local_discovery import DiscoveryResult
from coa_serve.tier2.cypher import capability as cypher_capability

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
SERVE_ENDPOINT = "http://127.0.0.1:8902/invoke"

LOCAL_FIELDS = {
    "local_oidc_config": Path("/tmp/coa-local/oidc.json"),
    "local_trust_config": Path("/tmp/coa-local/trust.json"),
    "local_state_dir": Path("/tmp/coa-local/state"),
    "local_query_endpoint": SERVE_ENDPOINT,
}


def make_token(subject: str = "kc-sub-1") -> VerifiedAccessToken:
    return VerifiedAccessToken(
        issuer="http://127.0.0.1:8081/realms/coa-local-test",
        subject=subject,
        client_id="coa-local-mcp",
        audience="coa-local-api",
        expires_at=2**31,
        namespaces=None,
    )


def make_identity(namespaces: tuple[str, ...] | None = None, user_id: str = "alice") -> RequestIdentity:
    return RequestIdentity(principal=PrincipalIdentity(user_id=user_id), namespaces=namespaces)


class StubValidator:
    def __init__(self, *, token: VerifiedAccessToken | None = None, error: Exception | None = None) -> None:
        self.token = token
        self.error = error
        self.calls: list[tuple[str | None, frozenset[str] | None]] = []

    def validate(self, header: str | None, *, allowed_clients: frozenset[str] | None = None) -> VerifiedAccessToken:
        self.calls.append((header, allowed_clients))
        if self.error is not None:
            raise self.error
        return self.token  # type: ignore[return-value]


class StubProvider:
    def __init__(self, *, identity: RequestIdentity | None = None, error: Exception | None = None) -> None:
        self.identity = identity
        self.error = error
        self.calls: list[VerifiedAccessToken] = []

    def resolve(self, token: VerifiedAccessToken) -> RequestIdentity:
        self.calls.append(token)
        if self.error is not None:
            raise self.error
        return self.identity  # type: ignore[return-value]


class StubService:
    """Cedar service stand-in: allow unless told otherwise."""

    def __init__(self, *, allowed: bool = True, code: str = "ALLOWED", explode: bool = False) -> None:
        self.allowed = allowed
        self.code = code
        self.explode = explode
        self.calls: list[tuple[str, str, str]] = []

    def require(self, identity: Any, action: str, domain: str, **kwargs: Any) -> Decision:
        self.calls.append((identity.user_id, action, domain))
        if self.explode:
            raise RuntimeError("policy store unavailable")
        return Decision(code=self.code, allowed=self.allowed, global_roles=[], resource_roles=[])


class StubServeClient:
    """Records one forward; answers the query envelope the native tool returns."""

    def __init__(self, *, error: ContextManagerError | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        self.calls.append({"payload": payload, "token": bearer_token, "runtime_session_id": runtime_session_id})
        if self.error is not None:
            raise self.error
        return {
            "result": {"resultRows": [{"order_id": "O001", "order_status": "PAID"}], "rowCount": 1},
            "requestId": payload.get("requestId"),
            "sessionId": None,
        }


class FakeContext:
    """A request context whose headers carry one bearer token."""

    def __init__(self, token: str = "tok-123") -> None:
        request = type("R", (), {"headers": {"authorization": f"Bearer {token}"}})()
        self.request_context = type("RC", (), {"request": request})()


class RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []


@pytest.fixture()
def pool() -> Any:
    executor = ThreadPoolExecutor(max_workers=2)
    yield executor
    executor.shutdown(wait=False)


@pytest.fixture()
def reset_dispatch() -> Any:
    yield
    backend_dispatch.reset_selector()
    local_native._STATE = None


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> RecordingAudit:
    recording = RecordingAudit()

    def record(caller: Any, tool: str, namespace: str | None, **kwargs: Any) -> None:
        recording.calls.append({"tool": tool, "namespace": namespace, "user_id": caller.user_id, **kwargs})

    monkeypatch.setattr(server, "log_tool_invocation", record)
    return recording


def register_stub_routes(
    pool: Any,
    *,
    validator: StubValidator | None = None,
    provider: StubProvider | None = None,
    service: StubService | None = None,
    client: StubServeClient | None = None,
    tmp_path: Any = None,
    query_strategy: str | None = None,
    namespaces: frozenset[str] | None = None,
) -> None:
    """Register the two local routes exactly as ``local_native.install`` does, with stubs."""
    run_blocking = backend_dispatch.pooled_runner(pool, 5.0)
    authorize_kwargs: dict[str, Any] = {
        "validator": validator or StubValidator(token=make_token()),
        "allowed_clients": frozenset({"coa-local-mcp"}),
        "identity_provider_factory": lambda: provider or StubProvider(identity=make_identity()),
        "service_factory": lambda: service or StubService(),
        "run_blocking": run_blocking,
    }
    selector = backend_dispatch.selector()
    selector.register_discovery_route(
        backend_dispatch.DiscoveryRoute(
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=VIEW_ONTOLOGY),
            read=backend_dispatch.ontology_reader(
                state_dir=tmp_path or Path("."),
                username="reader",
                password="reader-pass",
                run_blocking=run_blocking,
            ),
        )
    )
    selector.register_query_route(
        backend_dispatch.QueryRoute(
            match_strategy=query_strategy or cypher_capability.STRATEGY,
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=local_native.QUERY_ACTION),
            client_factory=lambda: client or StubServeClient(),
            namespaces=namespaces,
        )
    )


@pytest.mark.unit
class TestConfigLocalMode:
    """The SCL_LOCAL_* assembly is all-or-nothing and never unauthenticated."""

    def test_default_config_enables_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (
            "SCL_LOCAL_OIDC_CONFIG",
            "SCL_LOCAL_TRUST_CONFIG",
            "SCL_LOCAL_STATE_DIR",
            "SCL_LOCAL_QUERY_ENDPOINT",
        ):
            monkeypatch.delenv(name, raising=False)
        config = MCPConfig()
        assert config.local_oidc_config is None
        assert local_native.enabled() is False

    def test_partial_local_config_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCL_LOCAL_OIDC_CONFIG", "/tmp/coa-local/oidc.json")
        with pytest.raises(ValueError, match="missing"):
            MCPConfig()

    def test_local_config_refuses_auth_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCL_LOCAL_OIDC_CONFIG", "/tmp/oidc.json")
        monkeypatch.setenv("SCL_LOCAL_TRUST_CONFIG", "/tmp/trust.json")
        monkeypatch.setenv("SCL_LOCAL_STATE_DIR", "/tmp/state")
        monkeypatch.setenv("SCL_LOCAL_QUERY_ENDPOINT", SERVE_ENDPOINT)
        monkeypatch.setenv("SCL_AUTH_ENABLED", "false")
        with pytest.raises(ValueError, match="SCL_AUTH_ENABLED"):
            MCPConfig()

    def test_local_config_refuses_vs00_fixture(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name, value in (
            ("SCL_LOCAL_OIDC_CONFIG", "/tmp/oidc.json"),
            ("SCL_LOCAL_TRUST_CONFIG", "/tmp/trust.json"),
            ("SCL_LOCAL_STATE_DIR", "/tmp/state"),
            ("SCL_LOCAL_QUERY_ENDPOINT", SERVE_ENDPOINT),
            ("SCL_VS00_SCHEMA_FILE", "/tmp/schema.json"),
        ):
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match="SCL_VS00_SCHEMA_FILE"):
            MCPConfig()

    def test_local_config_requires_loopback_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name, value in (
            ("SCL_LOCAL_OIDC_CONFIG", "/tmp/oidc.json"),
            ("SCL_LOCAL_TRUST_CONFIG", "/tmp/trust.json"),
            ("SCL_LOCAL_STATE_DIR", "/tmp/state"),
            ("SCL_LOCAL_QUERY_ENDPOINT", SERVE_ENDPOINT),
            ("SCL_MCP_HOST", "0.0.0.0"),
        ):
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match="loopback"):
            MCPConfig()


@pytest.mark.unit
class TestInstall:
    """Startup registers the two routes only from a complete local configuration."""

    def _patch_endpoint_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(local_native, "install_endpoint", lambda config: None)
        monkeypatch.setattr(local_native, "from_process_env", lambda: None)

    def test_default_config_installs_nothing(self, reset_dispatch: None) -> None:
        assert local_native.install(MCPConfig()) is False
        assert backend_dispatch.selector().query_routes() == ()
        assert backend_dispatch.selector().discovery_routes() == ()

    def test_reader_credentials_are_required(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.delenv("COA_VS01_READER_USER", raising=False)
        monkeypatch.delenv("COA_VS01_READER_PASSWORD", raising=False)
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": tmp_path})
        with pytest.raises(ValueError, match="COA_VS01_READER_USER"):
            local_native.install(config)

    def test_non_loopback_query_endpoint_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**LOCAL_FIELDS, "local_query_endpoint": "http://10.0.0.5/invoke"})
        with pytest.raises(LocalServeEndpointError):
            local_native.install(config)

    def test_missing_state_dir_is_refused(self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": Path("/nonexistent-coa-state")})
        with pytest.raises(ValueError, match="state directory"):
            local_native.install(config)

    def test_install_registers_the_routes(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        validator = StubValidator(token=make_token())
        provider = StubProvider(identity=make_identity())
        captured: dict[str, Any] = {}

        def fake_build_http_identity(**kwargs: Any) -> tuple[Any, Any]:
            captured.update(kwargs)
            return validator, lambda: provider

        monkeypatch.setattr(local_native, "build_http_identity", fake_build_http_identity)
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": tmp_path})

        assert local_native.install(config) is True
        assert local_native.enabled() is True
        discovery_routes = backend_dispatch.selector().discovery_routes()
        query_routes = backend_dispatch.selector().query_routes()
        assert len(discovery_routes) == 1
        assert len(query_routes) == 1
        route = query_routes[0]
        assert route.match_strategy == cypher_capability.STRATEGY
        assert route.namespaces is None
        assert route.constraints == backend_dispatch.QueryConstraints()
        assert route.client_factory().endpoint == SERVE_ENDPOINT
        # The native local mode serves the same trusted assembly and client.
        assert captured["allowed_clients"] == frozenset({"coa-local-mcp"})
        assert captured["test_accounts"] is None
        assert captured["check_oidc_clients"] is True
        assert captured["oidc_config"] == LOCAL_FIELDS["local_oidc_config"]

        with pytest.raises(RuntimeError, match="already installed"):
            local_native.install(config)


@pytest.mark.unit
class TestDescribeSchemaDispatch:
    """Discovery runs authorize-then-read; refusals never reach Fuseki."""

    async def _describe(self, namespace: str = RETAIL, **kwargs: Any):
        return await server.describe_schema(
            FakeContext(),
            namespace,
            kwargs.pop("max_results", 100),
            kwargs.pop("include_properties", True),
            kwargs.pop("class_filter", None),
        )

    async def test_invalid_namespace_is_answered_without_auth(
        self, pool: Any, reset_dispatch: None, audit: RecordingAudit
    ) -> None:
        validator = StubValidator(token=make_token())
        register_stub_routes(pool, validator=validator)
        result = await self._describe("not-a-uuid")
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert validator.calls == []
        assert audit.calls == []

    async def test_authentication_failure_is_authentication_required(
        self, pool: Any, reset_dispatch: None, audit: RecordingAudit
    ) -> None:
        validator = StubValidator(error=LocalOidcError("bad signature"))
        register_stub_routes(pool, validator=validator)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert audit.calls == []

    async def test_auth_dependency_failure_answers_service_unavailable(self, pool: Any, reset_dispatch: None) -> None:
        validator = StubValidator(error=JwksUnavailableError("jwks unreachable"))
        register_stub_routes(pool, validator=validator)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"

    async def test_unbound_identity_answers_namespace_unavailable(self, pool: Any, reset_dispatch: None) -> None:
        provider = StubProvider(error=IdentityDeniedError("identity_not_bound"))
        register_stub_routes(pool, provider=provider)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"

    async def test_binding_fault_answers_service_unavailable(self, pool: Any, reset_dispatch: None) -> None:
        provider = StubProvider(error=BindingUnavailableError("table missing"))
        register_stub_routes(pool, provider=provider)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"

    async def test_namespace_restriction_stops_before_cedar(self, pool: Any, reset_dispatch: None) -> None:
        provider = StubProvider(identity=make_identity(namespaces=(LOGISTICS,)))
        service = StubService()
        register_stub_routes(pool, provider=provider, service=service)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert service.calls == []

    async def test_cedar_denial_answers_namespace_unavailable(
        self, pool: Any, reset_dispatch: None, audit: RecordingAudit
    ) -> None:
        service = StubService(allowed=False, code="NAMESPACE_UNAVAILABLE")
        register_stub_routes(pool, service=service)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert service.calls == [("alice", "viewOntology", RETAIL)]
        assert audit.calls == []

    async def test_cedar_failure_answers_service_unavailable(self, pool: Any, reset_dispatch: None) -> None:
        service = StubService(allowed=False, code=SERVICE_UNAVAILABLE)
        register_stub_routes(pool, service=service)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"

    async def test_discovery_failure_answers_service_unavailable(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        def broken(state: Any, namespace: str, **kwargs: Any) -> DiscoveryResult:
            raise ValueError("jena unreachable")

        monkeypatch.setattr(backend_dispatch, "resolve_schema", broken)
        register_stub_routes(pool)
        result = await self._describe()
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"

    async def test_success_returns_payload_and_audits(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, tmp_path: Path, reset_dispatch: None, audit: RecordingAudit
    ) -> None:
        captured: dict[str, Any] = {}

        def fake_resolve(state: Any, namespace: str, **kwargs: Any) -> DiscoveryResult:
            captured.update({"state": state, "namespace": namespace, **kwargs})
            return DiscoveryResult(payload={"classes": [], "ontologyVersion": "s2-batch-001"})

        monkeypatch.setattr(backend_dispatch, "resolve_schema", fake_resolve)
        validator = StubValidator(token=make_token())
        register_stub_routes(pool, validator=validator, tmp_path=tmp_path)
        result = await server.describe_schema(FakeContext(), RETAIL, 1000, False, "http://example.com/ont#")

        assert result.structuredContent["result"]["classes"] == []
        assert captured["state"] == tmp_path
        assert captured["namespace"] == RETAIL
        assert captured["limit"] == 500  # clamped to the documented page bound
        assert captured["include_properties"] is False
        assert captured["class_filter"] == "http://example.com/ont#"
        assert captured["username"] == "reader"
        assert validator.calls == [("Bearer tok-123", frozenset({"coa-local-mcp"}))]
        assert [call["tool"] for call in audit.calls] == ["describe_schema"]
        assert audit.calls[0]["user_id"] == "alice"


@pytest.mark.unit
class TestQueryDispatch:
    """An explicit Cypher query forwards only after an allowed decision."""

    def _enable_capability(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")

    async def _query(self, namespace: str = RETAIL, **kwargs: Any):
        base: dict[str, Any] = {
            "execute": True,
            "tierOverride": 2,
            "mode": "standard",
            "strategy": "nl_to_cypher",
            "includeDebugInfo": True,
            "maxResults": 1000,
            "timeoutMs": None,
            "allowClarification": None,
        }
        base.update(kwargs)
        return await server.query(FakeContext(), "订单 O001 的支付状态是什么？", namespace, **base)

    async def test_invalid_namespace_refuses_before_auth(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        validator = StubValidator(token=make_token())
        client = StubServeClient()
        register_stub_routes(pool, validator=validator, client=client)
        result = await self._query("not-a-uuid")
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert validator.calls == []
        assert client.calls == []

    async def test_cedar_denial_never_forwards(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        service = StubService(allowed=False, code="NAMESPACE_UNAVAILABLE")
        client = StubServeClient()
        register_stub_routes(pool, service=service, client=client)
        result = await self._query()
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert client.calls == []

    async def test_namespace_restriction_never_forwards(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        provider = StubProvider(identity=make_identity(namespaces=(LOGISTICS,)))
        client = StubServeClient()
        register_stub_routes(pool, provider=provider, client=client)
        result = await self._query()
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert client.calls == []

    async def test_success_forwards_profile_token_and_request_id(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None, audit: RecordingAudit
    ) -> None:
        self._enable_capability(monkeypatch)
        client = StubServeClient()
        register_stub_routes(pool, client=client)
        result = await self._query(timeoutMs=5000)

        assert len(client.calls) == 1
        forward = client.calls[0]
        assert forward["token"] == "tok-123"
        assert forward["runtime_session_id"] is None
        payload = forward["payload"]
        correlation_id = payload["requestId"]
        uuid.UUID(correlation_id)  # one correlation id per request, minted by the handler
        assert payload["profile"] == {"userId": "alice", "groups": [], "namespace": RETAIL}
        options = payload["options"]
        assert options["strategy"] == "nl_to_cypher"
        assert options["tierOverride"] == 2
        assert options["mode"] == "standard"
        assert options["maxResults"] == 1000
        assert options["includeDebugInfo"] is True
        assert options["timeoutMs"] == 5000
        assert "execute" not in options  # execute=True is the contract default and never serialized

        parsed = result.structuredContent["result"]
        assert parsed["result"]["resultRows"] == [{"order_id": "O001", "order_status": "PAID"}]
        assert parsed["requestId"] == correlation_id
        assert [call["tool"] for call in audit.calls] == ["query"]
        assert audit.calls[0]["correlation_id"] == correlation_id
        assert audit.calls[0]["include_debug_info"] is True

    async def test_serve_denial_maps_to_query_access_denied(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = StubServeClient(error=ContextManagerError(403, "denied", error_type="QueryAccessDeniedError"))
        register_stub_routes(pool, client=client)
        result = await self._query()
        parsed = result.structuredContent["result"]
        assert parsed["code"] == "QUERY_ACCESS_DENIED"
        assert parsed["correlationId"] == client.calls[0]["payload"]["requestId"]

    async def test_service_failure_answers_service_unavailable(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        service = StubService(explode=True)
        client = StubServeClient()
        register_stub_routes(pool, service=service, client=client)
        result = await self._query()
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        assert client.calls == []


@pytest.mark.unit
class TestNativeHandlerMapping:
    """The native handlers keep their own envelopes and gates around the selector."""

    def _enable_capability(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")

    async def test_capability_gate_stops_before_the_selector(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        validator = StubValidator(token=make_token())
        register_stub_routes(pool, validator=validator)
        monkeypatch.delenv("COA_LPG_CYPHER_ENABLED", raising=False)
        result = await server.query(None, "q", RETAIL, strategy="nl_to_cypher", tierOverride=2)
        assert result.structuredContent["result"]["code"] == "STRATEGY_UNAVAILABLE"
        assert validator.calls == []  # the closed gate answered; no route dependency ran

    async def test_other_strategies_keep_the_native_dispatch(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        validator = StubValidator(token=make_token())
        client = StubServeClient()
        register_stub_routes(pool, validator=validator, client=client)

        def refuse_native_identity(header: Any) -> CallerIdentity:
            raise ClaimsExtractionError("no usable claims")

        monkeypatch.setattr(server, "extract_caller_identity", refuse_native_identity)
        result = await server.query(FakeContext(), "q", RETAIL, strategy="best")
        # No route matches a non-pinned strategy: the native path runs its own
        # identity check and answers the native envelope on failure.
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert validator.calls == []
        assert client.calls == []

    async def test_default_strategy_keeps_the_native_dispatch(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        validator = StubValidator(token=make_token())
        client = StubServeClient()
        register_stub_routes(pool, validator=validator, client=client)

        def refuse_native_identity(header: Any) -> CallerIdentity:
            raise ClaimsExtractionError("no usable claims")

        monkeypatch.setattr(server, "extract_caller_identity", refuse_native_identity)
        result = await server.query(FakeContext(), "q", RETAIL)
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert validator.calls == []
        assert client.calls == []


@pytest.mark.unit
class TestSchemaParity:
    """Enabling an assembly must not change the served tool list."""

    def test_tool_list_is_unchanged_when_installed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        tools_before = server.registered_tools(server.mcp)

        monkeypatch.setattr(local_native, "install_endpoint", lambda config: None)
        monkeypatch.setattr(local_native, "from_process_env", lambda: None)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        monkeypatch.setattr(
            local_native,
            "build_http_identity",
            lambda **kwargs: (StubValidator(token=make_token()), lambda: StubProvider(identity=make_identity())),
        )
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": tmp_path})

        assert local_native.install(config) is True
        assert local_native.enabled() is True
        assert server.registered_tools(server.mcp) == tools_before
        assert len(tools_before) == 15
