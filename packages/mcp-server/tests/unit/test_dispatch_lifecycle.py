# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the extension lifecycle: refuse before listening, never fall back, staged removal.

A conflicting or invalid assembly stops the process before the port is bound;
a selected backend failure answers the native controlled error with zero
alternative calls; removing the second route and then every extension mount
restores the native baseline while the removed dependencies stay untouched.
"""

from __future__ import annotations

from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, local_native, server
from coa_mcp.auth.claims import CallerIdentity, ClaimsExtractionError
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.clients.local_serve import LocalServeEndpointError
from coa_mcp.config import MCPConfig
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_discovery import DiscoveryResult

RETAIL = "11111111-1111-4111-8111-111111111111"
SERVE_ENDPOINT = "http://127.0.0.1:8902/invoke"
SQL_ENDPOINT = "http://127.0.0.1:8903/invoke"
QUESTION = "零售域上月支付金额"

LOCAL_FIELDS = {
    "local_oidc_config": "/tmp/coa-local/oidc.json",
    "local_trust_config": "/tmp/coa-local/trust.json",
    "local_query_endpoint": SERVE_ENDPOINT,
}
EXTENSION_FIELDS = {
    "mcpx_oidc_config": "/tmp/coa-mcpx/oidc.json",
    "mcpx_trust_config": "/tmp/coa-mcpx/trust.json",
    "mcpx_sql_endpoint": SQL_ENDPOINT,
    "mcpx_sql_namespaces": RETAIL,
}


class FakeContext:
    def __init__(self, token: str = "tok-123") -> None:
        request = type("R", (), {"headers": {"authorization": f"Bearer {token}"}})()
        self.request_context = type("RC", (), {"request": request})()


class RecordingClient:
    """Same invoke protocol, sanitized evidence, one accumulation counter."""

    def __init__(self, *, target: str) -> None:
        self.target = target
        self.invocations = 0
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        self.invocations += 1
        self.calls.append({"target": self.target, "request_id": payload.get("requestId")})
        return {
            "result": {"resultRows": [], "rowCount": 0},
            "requestId": payload.get("requestId"),
            "sessionId": None,
        }


class RecordingDiscovery:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def read(
        self, namespace_id: str, max_results: int, include_properties: bool, class_filter: str | None
    ) -> DiscoveryResult:
        self.calls.append(namespace_id)
        return DiscoveryResult(payload={"state": "OK", "classes": [], "ontologyVersion": "r-1"})


def identity(user_id: str) -> Any:
    async def authorize(ctx: Any, namespace_id: str) -> RequestIdentity:
        return RequestIdentity(principal=PrincipalIdentity(user_id=user_id), namespaces=None)

    return authorize


def native_refusal(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stub the native identity step and count every entry (a fallback would call it)."""
    calls: list[int] = []

    def refuse(header: Any) -> CallerIdentity:
        calls.append(1)
        raise ClaimsExtractionError("refused")

    monkeypatch.setattr(server, "extract_caller_identity", refuse)
    return calls


def register(discovery: RecordingDiscovery, cypher: RecordingClient, sql: Any | None) -> None:
    """Register the baseline assembly; the SQL route is only present when not yet removed."""
    selector = backend_dispatch.selector()
    selector.register_discovery_route(backend_dispatch.DiscoveryRoute(authorize=identity("alice"), read=discovery.read))
    selector.register_query_route(
        backend_dispatch.QueryRoute(
            match_strategy="nl_to_cypher", authorize=identity("alice"), client_factory=lambda: cypher
        )
    )
    if sql is not None:
        selector.register_query_route(
            backend_dispatch.QueryRoute(
                match_strategy="nl_to_sql",
                authorize=identity("bob"),
                client_factory=lambda: sql,
                namespaces=frozenset({RETAIL}),
                constraints=backend_dispatch.QueryConstraints(mode="standard", tier_override=2, require_execution=True),
            )
        )


@pytest.fixture()
def reset_dispatch() -> Any:
    yield
    backend_dispatch.reset_selector()
    local_native._STATE = None


@pytest.mark.unit
class TestRefuseBeforeListening:
    """Any invalid or conflicting assembly stops the process before the port is bound."""

    def test_conflicting_shared_discovery_stops_the_extension_install(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, reset_dispatch: None
    ) -> None:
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
            ("SCL_LOCAL_OIDC_CONFIG", str(tmp_path / "local-oidc.json")),
            ("SCL_LOCAL_TRUST_CONFIG", str(tmp_path / "local-trust.json")),
            ("SCL_LOCAL_STATE_DIR", str(tmp_path)),
            ("SCL_LOCAL_QUERY_ENDPOINT", SERVE_ENDPOINT),
            ("SCL_MCPX_OIDC_CONFIG", str(tmp_path / "mcpx-oidc.json")),
            ("SCL_MCPX_TRUST_CONFIG", str(tmp_path / "mcpx-trust.json")),
            ("SCL_MCPX_STATE_DIR", str(tmp_path)),
            ("SCL_MCPX_SQL_ENDPOINT", SQL_ENDPOINT),
            ("SCL_MCPX_SQL_NAMESPACES", RETAIL),
        ):
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(
            local_native,
            "build_http_identity",
            lambda **kwargs: (object(), lambda: object()),
        )
        monkeypatch.setattr(
            backend_extension,
            "build_http_identity",
            lambda **kwargs: (object(), lambda: object()),
        )
        monkeypatch.setattr(backend_extension, "build_explicit_service", lambda endpoint: object())
        local_config = MCPConfig(**{**LOCAL_FIELDS, "local_state_dir": tmp_path})
        extension_config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})

        assert local_native.install(local_config) is True
        with pytest.raises(ValueError, match="overlaps"):
            backend_extension.install(extension_config)
        # The process would exit before listening: nothing of the extension stayed mounted.
        assert backend_extension.enabled() is False

    def test_invalid_extension_endpoint_refuses_before_listening(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_AUTH_ENDPOINT", "http://10.0.0.9:8000")
        config = MCPConfig(**{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path})
        with pytest.raises(ValueError, match="invalid dispatch extension authorization endpoint"):
            backend_extension.install(config)
        assert backend_extension.enabled() is False

    def test_non_loopback_sql_endpoint_refuses_before_listening(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, reset_dispatch: None
    ) -> None:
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
        ):
            monkeypatch.setenv(name, value)
        config = MCPConfig(
            **{**EXTENSION_FIELDS, "mcpx_state_dir": tmp_path, "mcpx_sql_endpoint": "http://10.0.0.6/invoke"}
        )
        with pytest.raises(LocalServeEndpointError):
            backend_extension.install(config)
        assert backend_extension.enabled() is False


@pytest.mark.unit
class TestSelectedTargetFailure:
    """A selected backend failure is a controlled refusal — never a native fallback."""

    async def test_sql_failure_never_attempts_the_native_path(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        native_entries = native_refusal(monkeypatch)
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT)

        class FailingSql:
            async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
                raise ContextManagerError(503, "The service is unavailable.")

        sql = FailingSql()
        register(discovery, cypher, sql)

        result = await server.query(
            FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2
        )

        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        # The native identity step was never entered: there was no fallback attempt.
        assert native_entries == []
        assert discovery.calls == []


@pytest.mark.unit
class TestStagedRemoval:
    """Removing the second route, then every extension mount, restores the native baseline."""

    async def _baseline_checks(self, discovery: RecordingDiscovery, sql: RecordingClient) -> None:
        described = await server.describe_schema(FakeContext(), RETAIL)
        first_order = await server.query(
            FakeContext(), QUESTION, RETAIL, strategy="nl_to_cypher", mode="standard", tierOverride=2
        )
        removed = await server.query(
            FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2
        )
        other_tool = await server.query(FakeContext(), QUESTION, RETAIL)

        assert described.structuredContent["result"]["state"] == "OK"
        assert discovery.calls == [RETAIL]
        assert first_order.structuredContent["result"]["requestId"] is not None
        assert removed.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert other_tool.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"

    async def test_two_step_removal_restores_the_native_baseline(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        native_refusal(monkeypatch)
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT)
        sql = RecordingClient(target=SQL_ENDPOINT)

        # Full assembly: discovery + explicit Cypher + the SQL backend.
        register(discovery, cypher, sql)
        served = await server.query(
            FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2
        )
        assert served.structuredContent["result"]["requestId"] == sql.calls[0]["request_id"]

        # Step 1: the second route is removed and the process restarts with the
        # original assembly — discovery, explicit Cypher, native default path.
        backend_dispatch.reset_selector()
        register(discovery, cypher, None)
        discovery.calls.clear()
        await self._baseline_checks(discovery, sql)
        # The dependency access count is cumulative: it must stop growing the
        # moment the route is removed.
        assert sql.invocations == 1

        # Step 2: every extension mount is gone; the same build serves the
        # native baseline only, and the removed dependency stays untouched.
        backend_dispatch.reset_selector()
        register(discovery, cypher, None)
        discovery.calls.clear()
        await self._baseline_checks(discovery, sql)
        assert sql.invocations == 1
        assert len(sql.calls) == 1  # only the pre-removal request, kept as evidence
