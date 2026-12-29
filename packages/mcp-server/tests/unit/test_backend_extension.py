# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the explicit backend extension assembly (``SCL_MCPX_*``).

The extension is started with shared discovery and a recording SQL client
implementing the same invoke protocol, so every test can pin which route
served a request, which constraints refused it before identity ran, and that
the evidence the recording client keeps is sanitized by construction.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.clients.local_serve import LocalServeEndpointError
from coa_mcp.config import MCPConfig
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_auth.service import Decision
from mcp.server.fastmcp import FastMCP

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
SQL_ENDPOINT = "http://127.0.0.1:8903/invoke"


def valid_endpoint_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loopback COA_AUTH_* endpoint configuration that passes endpoint validation."""
    monkeypatch.setenv("COA_AUTH_ENDPOINT", "http://127.0.0.1:8123")
    monkeypatch.setenv("COA_AUTH_ENDPOINT_PORT", "8123")
    monkeypatch.setenv("COA_AUTH_REGION", "us-east-1")
    monkeypatch.setenv("COA_AUTH_ROLES_TABLE", "Roles")
    monkeypatch.setenv("COA_AUTH_RRM_TABLE", "RRM")
    monkeypatch.setenv("COA_AUTH_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("COA_AUTH_SECRET_ACCESS_KEY", "test")


EXTENSION_FIELDS = {
    "mcpx_oidc_config": Path("/tmp/coa-mcpx/oidc.json"),
    "mcpx_trust_config": Path("/tmp/coa-mcpx/trust.json"),
    "mcpx_state_dir": Path("/tmp/coa-mcpx/state"),
    "mcpx_sql_endpoint": SQL_ENDPOINT,
    "mcpx_sql_namespaces": RETAIL,
}


class FakeContext:
    """A request context whose headers carry one bearer token."""

    def __init__(self, token: str = "tok-123") -> None:
        request = type("R", (), {"headers": {"authorization": f"Bearer {token}"}})()
        self.request_context = type("RC", (), {"request": request})()


class RecordingSqlClient:
    """The recording client the change design requires: same protocol, sanitized evidence.

    Evidence keeps the call target, the request envelope shape and one count —
    never the bearer token, credentials or business rows.
    """

    def __init__(self, *, target: str = SQL_ENDPOINT, error: ContextManagerError | None = None) -> None:
        self.target = target
        self.error = error
        self.invocations = 0
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        self.invocations += 1
        # Only the parameter-relevant options and correlation are recorded; the
        # query text (business content) and the token are never retained.
        self.calls.append(
            {
                "target": self.target,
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
        if self.error is not None:
            raise self.error
        return {
            "result": {"resultRows": [], "rowCount": 0},
            "requestId": payload.get("requestId"),
            "sessionId": None,
        }


@pytest.fixture()
def reset_dispatch() -> Any:
    yield
    backend_dispatch.reset_selector()
    backend_extension._STATE = None
    backend_extension._TTL_ROOT = None


class StubValidator:
    """Accepts any bearer; the token contract itself is covered by the OIDC tests."""

    def validate(self, header: str | None, *, allowed_clients: frozenset[str] | None = None) -> object:
        return object()


class StubProvider:
    """Resolves every token to the same bound principal."""

    def resolve(self, token: object) -> RequestIdentity:
        return RequestIdentity(principal=PrincipalIdentity(user_id="alice"), namespaces=None)


class StubService:
    """Cedar allow for every action; the per-action discipline is covered by its own tests."""

    def require(self, identity: object, action: str, domain: str, **kwargs: object) -> Decision:
        return Decision(code="ALLOWED", allowed=True, global_roles=[], resource_roles=[])


def stub_identity_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reader credentials plus a stubbed identity stack; the discipline is covered by its own tests."""
    monkeypatch.setenv("COA_VS01_READER_USER", "reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
    monkeypatch.setattr(
        backend_extension,
        "build_http_identity",
        lambda **kwargs: (StubValidator(), lambda: StubProvider()),
    )
    monkeypatch.setattr(backend_extension, "build_explicit_service", lambda endpoint: StubService())


@pytest.mark.unit
class TestConfigExtension:
    """SCL_MCPX_* is all-or-nothing, never unauthenticated, never a Cypher address reuse."""

    def _clear(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (
            "SCL_MCPX_OIDC_CONFIG",
            "SCL_MCPX_TRUST_CONFIG",
            "SCL_MCPX_STATE_DIR",
            "SCL_MCPX_SQL_ENDPOINT",
            "SCL_MCPX_SQL_NAMESPACES",
            "COA_TTL_RELEASE_ROOT",
        ):
            monkeypatch.delenv(name, raising=False)

    def test_default_config_enables_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        config = MCPConfig()
        assert config.mcpx_oidc_config is None
        assert backend_extension.enabled() is False

    def test_partial_extension_config_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        monkeypatch.setenv("SCL_MCPX_OIDC_CONFIG", "/tmp/coa-mcpx/oidc.json")
        with pytest.raises(ValueError, match="all-or-nothing"):
            MCPConfig()

    def test_sql_pair_without_identity_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        monkeypatch.setenv("SCL_MCPX_SQL_ENDPOINT", SQL_ENDPOINT)
        monkeypatch.setenv("SCL_MCPX_SQL_NAMESPACES", RETAIL)
        with pytest.raises(ValueError, match="all-or-nothing"):
            MCPConfig()

    def test_extension_refuses_auth_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        for name, value in (
            ("SCL_MCPX_OIDC_CONFIG", "/tmp/oidc.json"),
            ("SCL_MCPX_TRUST_CONFIG", "/tmp/trust.json"),
            ("SCL_MCPX_STATE_DIR", "/tmp/state"),
            ("SCL_MCPX_SQL_ENDPOINT", SQL_ENDPOINT),
            ("SCL_MCPX_SQL_NAMESPACES", RETAIL),
            ("SCL_AUTH_ENABLED", "false"),
        ):
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match="SCL_AUTH_ENABLED"):
            MCPConfig()

    def test_extension_refuses_the_local_cypher_address_as_sql_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        for name, value in (
            ("SCL_LOCAL_OIDC_CONFIG", "/tmp/oidc.json"),
            ("SCL_LOCAL_TRUST_CONFIG", "/tmp/trust.json"),
            ("SCL_LOCAL_STATE_DIR", "/tmp/state"),
            ("SCL_LOCAL_QUERY_ENDPOINT", "http://127.0.0.1:8902/invoke"),
            ("SCL_MCPX_OIDC_CONFIG", "/tmp/oidc2.json"),
            ("SCL_MCPX_TRUST_CONFIG", "/tmp/trust2.json"),
            ("SCL_MCPX_STATE_DIR", "/tmp/state2"),
            ("SCL_MCPX_SQL_ENDPOINT", "http://127.0.0.1:8902/invoke"),
            ("SCL_MCPX_SQL_NAMESPACES", RETAIL),
        ):
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match="SCL_LOCAL_QUERY_ENDPOINT"):
            MCPConfig()

    def test_extension_requires_loopback_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._clear(monkeypatch)
        for name, value in (
            ("SCL_MCPX_OIDC_CONFIG", "/tmp/oidc.json"),
            ("SCL_MCPX_TRUST_CONFIG", "/tmp/trust.json"),
            ("SCL_MCPX_STATE_DIR", "/tmp/state"),
            ("SCL_MCPX_SQL_ENDPOINT", SQL_ENDPOINT),
            ("SCL_MCPX_SQL_NAMESPACES", RETAIL),
            ("SCL_MCP_HOST", "0.0.0.0"),
        ):
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match="loopback"):
            MCPConfig()


@pytest.mark.unit
class TestInstallExtension:
    """Startup registers the extension routes only from a fully valid configuration."""

    def test_default_config_installs_nothing(self, reset_dispatch: None) -> None:
        assert backend_extension.install(MCPConfig()) is False
        assert backend_dispatch.selector().query_routes() == ()

    def test_invalid_authorization_endpoint_refuses_before_listening(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        # A non-loopback COA_AUTH_ENDPOINT fails endpoint validation: nothing listens.
        monkeypatch.setenv("COA_AUTH_ENDPOINT", "http://10.0.0.9:8000")
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})
        with pytest.raises(ValueError, match="invalid dispatch extension authorization endpoint"):
            backend_extension.install(config)

    def test_reader_credentials_are_required(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._valid_endpoint_env(monkeypatch)
        monkeypatch.delenv("COA_VS01_READER_USER", raising=False)
        monkeypatch.delenv("COA_VS01_READER_PASSWORD", raising=False)
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})
        with pytest.raises(ValueError, match="COA_VS01_READER_USER"):
            backend_extension.install(config)

    def test_invalid_sql_namespace_uuid_refuses(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._valid_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path, "mcpx_sql_namespaces": "not-a-uuid"})
        with pytest.raises(ValueError, match="invalid namespace UUID"):
            backend_extension.install(config)

    def test_non_loopback_sql_endpoint_refuses(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._valid_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(
            **{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path, "mcpx_sql_endpoint": "http://10.0.0.6/invoke"}
        )
        with pytest.raises(LocalServeEndpointError):
            backend_extension.install(config)

    def test_missing_state_dir_refuses(self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None) -> None:
        self._valid_endpoint_env(monkeypatch)
        monkeypatch.setenv("COA_VS01_READER_USER", "reader")
        monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": Path("/nonexistent-coa-mcpx")})
        with pytest.raises(ValueError, match="state directory"):
            backend_extension.install(config)

    def test_install_registers_the_routes(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._valid_endpoint_env(monkeypatch)
        stub_identity_env(monkeypatch)
        client = RecordingSqlClient()
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})

        assert backend_extension.install(config, query_client_factory=lambda: client) is True
        assert backend_extension.enabled() is True
        discovery_routes = backend_dispatch.selector().discovery_routes()
        query_routes = backend_dispatch.selector().query_routes()
        assert len(discovery_routes) == 1
        assert len(query_routes) == 1
        route = query_routes[0]
        assert route.match_strategy == "nl_to_sql"
        assert route.namespaces == frozenset({RETAIL})
        assert route.constraints == backend_dispatch.QueryConstraints(
            mode="standard", tier_override=2, require_execution=True
        )
        assert route.client_factory() is client

        with pytest.raises(RuntimeError, match="already installed"):
            backend_extension.install(config)

    @staticmethod
    def _valid_endpoint_env(monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_AUTH_ENDPOINT", "http://127.0.0.1:8123")
        monkeypatch.setenv("COA_AUTH_ENDPOINT_PORT", "8123")
        monkeypatch.setenv("COA_AUTH_REGION", "us-east-1")
        monkeypatch.setenv("COA_AUTH_ROLES_TABLE", "Roles")
        monkeypatch.setenv("COA_AUTH_RRM_TABLE", "RRM")
        monkeypatch.setenv("COA_AUTH_ACCESS_KEY_ID", "test")
        monkeypatch.setenv("COA_AUTH_SECRET_ACCESS_KEY", "test")


@pytest.mark.unit
class TestExtensionQuerySelection:
    """The SQL route serves its scope and constraints; everything else stays native."""

    def _enable_capability(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")

    def _installed(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, client: RecordingSqlClient) -> None:
        valid_endpoint_env(monkeypatch)
        stub_identity_env(monkeypatch)
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})
        assert backend_extension.install(config, query_client_factory=lambda: client) is True

    async def test_in_scope_query_forwards_to_the_recording_client(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient()
        self._installed(monkeypatch, tmp_path, client)
        result = await server.query(
            FakeContext(), "零售域上月支付金额", RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2
        )

        assert client.invocations == 1
        call = client.calls[0]
        assert call["target"] == SQL_ENDPOINT
        assert call["options"] == {"mode": "standard", "tierOverride": 2, "strategy": "nl_to_sql", "maxResults": 1000}
        assert call["profile"]["userId"] == "alice"
        assert call["profile"]["namespace"] == RETAIL
        assert call["token_length"] == len("tok-123")
        # The evidence is sanitized by construction: the question text (business
        # content), the raw token and the backend's rows never appear in it.
        assert "零售域上月支付金额" not in repr(client.calls)
        assert result.structuredContent["result"]["requestId"] == call["request_id"]

    async def test_execute_false_is_refused_before_identity(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient()
        self._installed(monkeypatch, tmp_path, client)
        result = await server.query(
            FakeContext(), "q", RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2, execute=False
        )
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert client.invocations == 0

    async def test_mode_conflict_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient()
        self._installed(monkeypatch, tmp_path, client)
        result = await server.query(FakeContext(), "q", RETAIL, strategy="nl_to_sql", mode="deep-reasoning")
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert client.invocations == 0

    async def test_tier_conflict_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient()
        self._installed(monkeypatch, tmp_path, client)
        result = await server.query(FakeContext(), "q", RETAIL, strategy="nl_to_sql", tierOverride=3)
        assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
        assert client.invocations == 0

    async def test_out_of_scope_namespace_takes_the_native_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient()
        self._installed(monkeypatch, tmp_path, client)
        # No route owns LOGISTICS: the default native dispatch runs (its real
        # identity resolution fails on the test bearer) — no SQL forward.
        result = await server.query(FakeContext(), "q", LOGISTICS, strategy="nl_to_sql")
        assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert client.invocations == 0

    async def test_sql_backend_failure_is_a_controlled_refusal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        self._enable_capability(monkeypatch)
        client = RecordingSqlClient(error=ContextManagerError(503, "The service is unavailable."))
        self._installed(monkeypatch, tmp_path, client)
        result = await server.query(FakeContext(), "q", RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2)
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        assert client.invocations == 1


@pytest.mark.unit
class TestTtlReleaseRoot:
    """Route B: the engine's ACTIVE row is the discovery source and the readers confirm candidates."""

    def _config(self, tmp_path: Path) -> MCPConfig:
        # The field is alias-validated (COA_TTL_RELEASE_ROOT), so kwargs use the alias.
        return MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": None, "COA_TTL_RELEASE_ROOT": tmp_path})

    def test_manifest_and_release_root_are_mutually_exclusive(self) -> None:
        with pytest.raises(ValueError, match="set one TTL discovery source"):
            MCPConfig(
                **{
                    **EXTENSION_FIELDS,
                    "mcpx_state_dir": None,
                    "mcpx_ttl_manifest": Path("/tmp/coa-mcpx/release.json"),
                    "COA_TTL_RELEASE_ROOT": Path("/tmp/coa-mcpx/releases"),
                }
            )

    def test_release_root_requires_absolute_path_and_excludes_state_dir(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="COA_TTL_RELEASE_ROOT"):
            MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": None, "COA_TTL_RELEASE_ROOT": Path("releases")})
        with pytest.raises(ValueError, match="COA_TTL_RELEASE_ROOT"):
            MCPConfig(**{**EXTENSION_FIELDS, "COA_TTL_RELEASE_ROOT": tmp_path})

    def test_release_root_installs_discovery_without_reader_credentials(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        valid_endpoint_env(monkeypatch)
        monkeypatch.delenv("COA_VS01_READER_USER", raising=False)
        monkeypatch.delenv("COA_VS01_READER_PASSWORD", raising=False)
        monkeypatch.setattr(
            backend_extension,
            "build_http_identity",
            lambda **kwargs: (StubValidator(), lambda: StubProvider()),
        )
        monkeypatch.setattr(backend_extension, "build_explicit_service", lambda endpoint: StubService())

        assert backend_extension.install(self._config(tmp_path)) is True
        discovery_routes = backend_dispatch.selector().discovery_routes()
        assert len(discovery_routes) == 1
        assert len(backend_dispatch.selector().query_routes()) == 1

    def test_register_deploy_verify_requires_the_root_assembly(self, reset_dispatch: None) -> None:
        assert backend_extension.register_deploy_verify(FastMCP("test")) is False

    def test_register_deploy_verify_answers_the_candidate_digest(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reset_dispatch: None
    ) -> None:
        valid_endpoint_env(monkeypatch)
        stub_identity_env(monkeypatch)
        assert backend_extension.install(self._config(tmp_path)) is True

        mcp = FastMCP("test")
        assert backend_extension.register_deploy_verify(mcp) is True
        routes = mcp._custom_starlette_routes
        assert [route.path for route in routes] == [backend_extension.OPS_VERIFY_PATH]
        handler = routes[0].endpoint

        deployment = "20261229T101112Z-deadbeef"
        artifact = tmp_path / RETAIL / deployment
        artifact.mkdir(parents=True)
        (artifact / "release.json").write_bytes(b"release-bytes")
        digest = hashlib.sha256(b"release-bytes").hexdigest()

        async def _body(payload: dict[str, Any]) -> Any:
            async def _json() -> Any:
                return payload

            return await handler(SimpleNamespace(json=_json))

        response = asyncio.run(_body({"namespaceId": RETAIL, "deploymentId": deployment}))
        assert response.status_code == 200
        assert json.loads(response.body) == {"ok": True, "digest": digest}

        missing = asyncio.run(_body({"namespaceId": RETAIL, "deploymentId": "20261229T101112Z-absent00"}))
        assert missing.status_code == 200
        assert json.loads(missing.body)["ok"] is False

        bad_request = asyncio.run(_body({"namespaceId": RETAIL}))
        assert bad_request.status_code == 400
        assert json.loads(bad_request.body)["ok"] is False
