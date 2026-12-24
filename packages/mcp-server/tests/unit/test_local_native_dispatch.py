# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the native MCP server's optional local tool dispatch.

The validator, identity provider, Cedar service and forward target are
recording stubs, so each test asserts which layers a dispatched request
reached and that a refused call never produced a discovery read, a forward or
a credential hand-off. The native handlers are called directly to pin the
error mapping: the dispatch raises the handler's own exception types and the
handler keeps answering the caller-safe codes with its correlation id.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest
from coa_mcp import local_native, server
from coa_mcp.auth.claims import CallerIdentity, ClaimsExtractionError
from coa_mcp.auth.grant_resolver import GrantResolutionError
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.clients.local_serve import LocalServeEndpointError
from coa_mcp.config import MCPConfig
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_binding import BindingUnavailableError
from coa_mcp.local_auth.oidc_identity import IdentityDeniedError, RequestIdentity
from coa_mcp.local_auth.oidc_token import JwksUnavailableError, LocalOidcError, VerifiedAccessToken
from coa_mcp.local_auth.service import SERVICE_UNAVAILABLE, Decision
from coa_mcp.local_discovery import DiscoveryResult
from coa_mcp.tools.execution import RequestValidationError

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
def reset_state() -> Any:
    yield
    local_native._STATE = None


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> RecordingAudit:
    recording = RecordingAudit()

    def record(caller: Any, tool: str, namespace: str | None, **kwargs: Any) -> None:
        recording.calls.append({"tool": tool, "namespace": namespace, "user_id": caller.user_id, **kwargs})

    monkeypatch.setattr(local_native, "log_tool_invocation", record)
    return recording


def make_dispatch(
    pool: Any,
    *,
    validator: StubValidator | None = None,
    provider: StubProvider | None = None,
    service: StubService | None = None,
    client: StubServeClient | None = None,
    tmp_path: Any = None,
) -> local_native.LocalNativeDispatch:
    return local_native.LocalNativeDispatch(
        validator=validator or StubValidator(token=make_token()),
        identity_provider_factory=lambda: provider or StubProvider(identity=make_identity()),
        service_factory=lambda: service or StubService(),
        state_dir=tmp_path or Path("."),
        username="reader",
        password="reader-pass",
        query_client=cast(Any, client or StubServeClient()),
        executor=pool,
        request_timeout_s=5.0,
        allowed_clients=frozenset({"coa-local-mcp"}),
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
        assert local_native.instance() is None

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
    """Startup assembles the dispatch only from a complete local configuration."""

    def _patch_endpoint_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(local_native, "install_endpoint", lambda config: None)
        monkeypatch.setattr(local_native, "from_process_env", lambda: None)

    def test_default_config_installs_nothing(self) -> None:
        assert local_native.install(MCPConfig()) is False
        assert local_native.instance() is None

    def test_reader_credentials_are_required(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_state: None
    ) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.delenv("COA_VS01_READER_USER", raising=False)
        monkeypatch.delenv("COA_VS01_READER_PASSWORD", raising=False)
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": tmp_path})
        with pytest.raises(ValueError, match="COA_VS01_READER_USER"):
            local_native.install(config)

    def test_non_loopback_query_endpoint_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_state: None
    ) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**LOCAL_FIELDS, "local_query_endpoint": "http://10.0.0.5/invoke"})
        with pytest.raises(LocalServeEndpointError):
            local_native.install(config)

    def test_missing_state_dir_is_refused(self, monkeypatch: pytest.MonkeyPatch, reset_state: None) -> None:
        self._patch_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": Path("/nonexistent-coa-state")})
        with pytest.raises(ValueError, match="state directory"):
            local_native.install(config)

    def test_install_assembles_the_dispatch(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_state: None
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
        dispatch = local_native.instance()
        assert dispatch is not None
        assert dispatch._validator is validator
        assert dispatch._query_client.endpoint == SERVE_ENDPOINT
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

    async def _describe(self, dispatch: local_native.LocalNativeDispatch, namespace: str = RETAIL, **kwargs: Any):
        return await dispatch.describe_schema(
            FakeContext(), namespace, kwargs.pop("max_results", 100), True, kwargs.pop("class_filter", None)
        )

    async def test_invalid_namespace_is_answered_without_auth(self, pool: Any, audit: RecordingAudit) -> None:
        validator = StubValidator(token=make_token())
        dispatch = make_dispatch(pool, validator=validator)
        result = await self._describe(dispatch, "not-a-uuid")
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert validator.calls == []
        assert audit.calls == []

    async def test_authentication_failure_raises_native_type(self, pool: Any) -> None:
        validator = StubValidator(error=LocalOidcError("bad signature"))
        dispatch = make_dispatch(pool, validator=validator)
        with pytest.raises(ClaimsExtractionError):
            await self._describe(dispatch)

    async def test_auth_dependency_failure_answers_503(self, pool: Any) -> None:
        validator = StubValidator(error=JwksUnavailableError("jwks unreachable"))
        dispatch = make_dispatch(pool, validator=validator)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 503

    async def test_unbound_identity_answers_403(self, pool: Any) -> None:
        provider = StubProvider(error=IdentityDeniedError("identity_not_bound"))
        dispatch = make_dispatch(pool, provider=provider)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 403

    async def test_binding_fault_answers_503(self, pool: Any) -> None:
        provider = StubProvider(error=BindingUnavailableError("table missing"))
        dispatch = make_dispatch(pool, provider=provider)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 503

    async def test_namespace_restriction_stops_before_cedar(self, pool: Any) -> None:
        provider = StubProvider(identity=make_identity(namespaces=(LOGISTICS,)))
        service = StubService()
        dispatch = make_dispatch(pool, provider=provider, service=service)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 403
        assert service.calls == []

    async def test_cedar_denial_answers_403(self, pool: Any) -> None:
        service = StubService(allowed=False, code="NAMESPACE_UNAVAILABLE")
        dispatch = make_dispatch(pool, service=service)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 403
        assert service.calls == [("alice", "viewOntology", RETAIL)]

    async def test_cedar_failure_answers_503(self, pool: Any) -> None:
        service = StubService(allowed=False, code=SERVICE_UNAVAILABLE)
        dispatch = make_dispatch(pool, service=service)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 503

    async def test_discovery_failure_answers_503(self, monkeypatch: pytest.MonkeyPatch, pool: Any) -> None:
        def broken(state: Any, namespace: str, **kwargs: Any) -> DiscoveryResult:
            raise ValueError("jena unreachable")

        monkeypatch.setattr(local_native, "resolve_schema", broken)
        dispatch = make_dispatch(pool)
        with pytest.raises(GrantResolutionError) as error:
            await self._describe(dispatch)
        assert error.value.status_code == 503

    async def test_success_returns_payload_and_audits(
        self, monkeypatch: pytest.MonkeyPatch, pool: Any, tmp_path: Path, audit: RecordingAudit
    ) -> None:
        captured: dict[str, Any] = {}

        def fake_resolve(state: Any, namespace: str, **kwargs: Any) -> DiscoveryResult:
            captured.update({"state": state, "namespace": namespace, **kwargs})
            return DiscoveryResult(payload={"classes": [], "ontologyVersion": "s2-batch-001"})

        monkeypatch.setattr(local_native, "resolve_schema", fake_resolve)
        validator = StubValidator(token=make_token())
        dispatch = make_dispatch(pool, validator=validator, tmp_path=tmp_path)
        result = await dispatch.describe_schema(FakeContext(), RETAIL, 1000, False, "http://example.com/ont#")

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

    async def _query(self, dispatch: local_native.LocalNativeDispatch, namespace: str = RETAIL, **kwargs: Any):
        base: dict[str, Any] = {
            "execute": True,
            "tier_override": 2,
            "mode": "standard",
            "strategy": "nl_to_cypher",
            "include_debug_info": True,
            "max_results": 1000,
            "timeout_ms": None,
            "allow_clarification": None,
            "request_id": "corr-1",
        }
        base.update(kwargs)
        return await dispatch.query(FakeContext(), "订单 O001 的支付状态是什么？", namespace, **base)

    async def test_invalid_namespace_refuses_before_auth(self, pool: Any) -> None:
        validator = StubValidator(token=make_token())
        client = StubServeClient()
        dispatch = make_dispatch(pool, validator=validator, client=client)
        with pytest.raises(RequestValidationError):
            await self._query(dispatch, "not-a-uuid")
        assert validator.calls == []
        assert client.calls == []

    async def test_cedar_denial_never_forwards(self, pool: Any) -> None:
        service = StubService(allowed=False, code="NAMESPACE_UNAVAILABLE")
        client = StubServeClient()
        dispatch = make_dispatch(pool, service=service, client=client)
        with pytest.raises(GrantResolutionError) as error:
            await self._query(dispatch)
        assert error.value.status_code == 403
        assert client.calls == []

    async def test_namespace_restriction_never_forwards(self, pool: Any) -> None:
        provider = StubProvider(identity=make_identity(namespaces=(LOGISTICS,)))
        client = StubServeClient()
        dispatch = make_dispatch(pool, provider=provider, client=client)
        with pytest.raises(GrantResolutionError):
            await self._query(dispatch)
        assert client.calls == []

    async def test_success_forwards_profile_token_and_request_id(self, pool: Any, audit: RecordingAudit) -> None:
        client = StubServeClient()
        dispatch = make_dispatch(pool, client=client)
        result = await self._query(dispatch)

        assert len(client.calls) == 1
        forward = client.calls[0]
        assert forward["token"] == "tok-123"
        assert forward["runtime_session_id"] is None
        payload = forward["payload"]
        assert payload["requestId"] == "corr-1"
        assert payload["profile"] == {"userId": "alice", "groups": [], "namespace": RETAIL}
        options = payload["options"]
        assert options["strategy"] == "nl_to_cypher"
        assert options["tierOverride"] == 2
        assert options["mode"] == "standard"
        assert options["maxResults"] == 1000
        assert options["includeDebugInfo"] is True
        assert "execute" not in options  # execute=True is the contract default and never serialized

        parsed = result.structuredContent["result"]
        assert parsed["result"]["resultRows"] == [{"order_id": "O001", "order_status": "PAID"}]
        assert parsed["requestId"] == "corr-1"
        assert [call["tool"] for call in audit.calls] == ["query"]
        assert audit.calls[0]["correlation_id"] == "corr-1"
        assert audit.calls[0]["include_debug_info"] is True

    async def test_serve_denial_propagates_for_the_native_mapping(self, pool: Any) -> None:
        client = StubServeClient(error=ContextManagerError(403, "denied", error_type="QueryAccessDeniedError"))
        dispatch = make_dispatch(pool, client=client)
        with pytest.raises(ContextManagerError) as error:
            await self._query(dispatch)
        assert error.value.error_type == "QueryAccessDeniedError"

    async def test_service_failure_answers_503(self, pool: Any) -> None:
        service = StubService(explode=True)
        dispatch = make_dispatch(pool, service=service)
        with pytest.raises(GrantResolutionError) as error:
            await self._query(dispatch)
        assert error.value.status_code == 503


class FakeNativeDispatch:
    """A dispatch stand-in wired into the native handlers via ``instance``."""

    def __init__(
        self,
        *,
        describe_result: Any = None,
        describe_error: Exception | None = None,
        query_result: Any = None,
        query_error: Exception | None = None,
    ) -> None:
        self.describe_result = describe_result
        self.describe_error = describe_error
        self.query_result = query_result
        self.query_error = query_error
        self.query_kwargs: dict[str, Any] | None = None
        self.describe_args: tuple[Any, ...] | None = None

    async def describe_schema(self, ctx: Any, namespace_id: str, *args: Any) -> Any:
        self.describe_args = (namespace_id, *args)
        if self.describe_error is not None:
            raise self.describe_error
        return self.describe_result

    async def query(self, ctx: Any, query: str, namespace_id: str, **kwargs: Any) -> Any:
        self.query_kwargs = {"query": query, "namespace_id": namespace_id, **kwargs}
        if self.query_error is not None:
            raise self.query_error
        return self.query_result


@pytest.mark.unit
class TestNativeHandlerMapping:
    """The native handlers keep their own error envelopes for dispatch failures."""

    def _wire(self, monkeypatch: pytest.MonkeyPatch, dispatch: FakeNativeDispatch | None) -> None:
        monkeypatch.setattr(local_native, "instance", lambda: dispatch)

    async def test_describe_schema_dispatches_and_passes_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dispatch = FakeNativeDispatch(describe_result={"ok": True})
        self._wire(monkeypatch, dispatch)
        result = await server.describe_schema(None, RETAIL, 100, True, None)
        assert result == {"ok": True}
        assert dispatch.describe_args == (RETAIL, 100, True, None)

    async def test_describe_schema_auth_failure_is_authentication_required(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._wire(monkeypatch, FakeNativeDispatch(describe_error=ClaimsExtractionError("bad token")))
        result = await server.describe_schema(None, RETAIL, 100, True, None)
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"

    @pytest.mark.parametrize("status_code,expected", [(403, "NAMESPACE_UNAVAILABLE"), (503, "SERVICE_UNAVAILABLE")])
    async def test_describe_schema_grant_failure_maps_by_status(
        self, monkeypatch: pytest.MonkeyPatch, status_code: int, expected: str
    ) -> None:
        error = GrantResolutionError(f"{status_code}: denied", status_code=status_code)
        self._wire(monkeypatch, FakeNativeDispatch(describe_error=error))
        result = await server.describe_schema(None, RETAIL, 100, True, None)
        assert result.structuredContent["result"]["code"] == expected

    async def test_query_dispatches_with_correlation_id_and_passes_through(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dispatch = FakeNativeDispatch(query_result={"envelope": True})
        self._wire(monkeypatch, dispatch)
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        result = await server.query(
            None,
            "订单 O001 的支付状态是什么？",
            RETAIL,
            execute=True,
            tierOverride=2,
            mode="standard",
            strategy="nl_to_cypher",
        )
        assert result == {"envelope": True}
        assert dispatch.query_kwargs is not None
        assert dispatch.query_kwargs["namespace_id"] == RETAIL
        assert dispatch.query_kwargs["strategy"] == "nl_to_cypher"
        assert dispatch.query_kwargs["request_id"]
        # One correlation id per request: the handler's own id travels into the dispatch.
        assert dispatch.query_kwargs["include_debug_info"] is True
        assert dispatch.query_kwargs["max_results"] == 1000

    async def test_query_serve_denial_maps_to_query_access_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        error = ContextManagerError(403, "denied", error_type="QueryAccessDeniedError")
        dispatch = FakeNativeDispatch(query_error=error)
        self._wire(monkeypatch, dispatch)
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        result = await server.query(None, "q", RETAIL, strategy="nl_to_cypher", tierOverride=2)
        parsed = result.structuredContent["result"]
        assert parsed["code"] == "QUERY_ACCESS_DENIED"
        assert dispatch.query_kwargs is not None
        assert parsed["correlationId"] == dispatch.query_kwargs["request_id"]

    async def test_query_grant_failure_keeps_correlation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = FakeNativeDispatch(query_error=GrantResolutionError("403: access denied", status_code=403))
        self._wire(monkeypatch, fake)
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        result = await server.query(None, "q", RETAIL, strategy="nl_to_cypher", tierOverride=2)
        parsed = result.structuredContent["result"]
        assert parsed["code"] == "NAMESPACE_UNAVAILABLE"
        assert fake.query_kwargs is not None
        assert parsed["correlationId"] == fake.query_kwargs["request_id"]

    async def test_query_invalid_dispatch_arguments_map_to_invalid_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._wire(monkeypatch, FakeNativeDispatch(query_error=RequestValidationError("invalid_namespace_id")))
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        result = await server.query(None, "q", "not-a-uuid", strategy="nl_to_cypher", tierOverride=2)
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"

    async def test_capability_gate_stops_before_the_local_dispatch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dispatch = FakeNativeDispatch(query_result={"envelope": True})
        self._wire(monkeypatch, dispatch)
        monkeypatch.delenv("COA_LPG_CYPHER_ENABLED", raising=False)
        result = await server.query(None, "q", RETAIL, strategy="nl_to_cypher", tierOverride=2)
        assert result.structuredContent["result"]["code"] == "STRATEGY_UNAVAILABLE"
        assert dispatch.query_kwargs is None  # the closed gate answered; nothing was dispatched

    async def test_other_strategies_keep_the_native_dispatch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dispatch = FakeNativeDispatch(query_result={"envelope": True})
        self._wire(monkeypatch, dispatch)

        def refuse_native_identity(header: Any) -> CallerIdentity:
            raise ClaimsExtractionError("no usable claims")

        monkeypatch.setattr(server, "extract_caller_identity", refuse_native_identity)
        result = await server.query(None, "q", RETAIL, strategy="best")
        # No local dispatch for a non-pinned request: the native path runs its
        # own identity check, which answers the native envelope on failure.
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert dispatch.query_kwargs is None


@pytest.mark.unit
class TestSchemaParity:
    """Enabling the local assembly must not change the served tool list."""

    def test_tool_list_is_unchanged_when_installed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_state: None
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
