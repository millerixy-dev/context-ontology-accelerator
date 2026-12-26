# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for per-request isolation between concurrently served assemblies.

Each route contributes its own identity stack, endpoint binding and client
factory: interleaved calls attribute every request to the route that served it,
a connection fault in one target never disturbs another, and assembling or
serving never rewrites the process environment or the default SDK session.
Evidence keeps sanitized shapes only — never tokens, credentials or rows.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from coa_mcp import backend_dispatch, backend_extension, server
from coa_mcp.auth.claims import ClaimsExtractionError
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.config import MCPConfig
from coa_mcp.local_auth.cli import _binding_dao
from coa_mcp.local_auth.endpoint import EndpointConfig
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_discovery import DiscoveryResult

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
SERVE_ENDPOINT = "http://127.0.0.1:8902/invoke"
SQL_ENDPOINT = "http://127.0.0.1:8903/invoke"
QUESTION = "零售域上月支付金额"

EXTENSION_FIELDS = {
    "mcpx_oidc_config": Path("/tmp/coa-mcpx/oidc.json"),
    "mcpx_trust_config": Path("/tmp/coa-mcpx/trust.json"),
    "mcpx_sql_endpoint": SQL_ENDPOINT,
    "mcpx_sql_namespaces": RETAIL,
}


class FakeContext:
    """A request context whose headers carry one bearer token."""

    def __init__(self, token: str = "tok-123") -> None:
        request = type("R", (), {"headers": {"authorization": f"Bearer {token}"}})()
        self.request_context = type("RC", (), {"request": request})()


class RecordingClient:
    """The loopback client stand-in shared by both targets: same protocol, sanitized evidence."""

    def __init__(self, *, target: str, error: ContextManagerError | None = None) -> None:
        self.target = target
        self.error = error
        self.invocations = 0
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, payload: dict, bearer_token: str, *, runtime_session_id: str | None = None) -> dict:
        self.invocations += 1
        self.calls.append(
            {
                "target": self.target,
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


class RecordingDiscovery:
    """The shared ontology read stand-in with per-call evidence."""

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


@pytest.fixture()
def reset_dispatch() -> Any:
    yield
    backend_dispatch.reset_selector()


def assemble(
    discovery: RecordingDiscovery,
    cypher: RecordingClient,
    sql: RecordingClient,
    *,
    sql_first: bool = False,
) -> None:
    """Register the shared discovery route and two query backends in the given order."""
    cypher_route = backend_dispatch.QueryRoute(
        match_strategy="nl_to_cypher",
        authorize=identity("alice"),
        client_factory=lambda: cypher,
    )
    sql_route = backend_dispatch.QueryRoute(
        match_strategy="nl_to_sql",
        authorize=identity("bob"),
        client_factory=lambda: sql,
        namespaces=frozenset({RETAIL}),
        constraints=backend_dispatch.QueryConstraints(mode="standard", tier_override=2, require_execution=True),
    )
    backend_dispatch.selector().register_discovery_route(
        backend_dispatch.DiscoveryRoute(authorize=identity("alice"), read=discovery.read)
    )
    if sql_first:
        backend_dispatch.selector().register_query_route(sql_route)
        backend_dispatch.selector().register_query_route(cypher_route)
    else:
        backend_dispatch.selector().register_query_route(cypher_route)
        backend_dispatch.selector().register_query_route(sql_route)


@pytest.mark.unit
class TestInterleavedAssemblies:
    """Interleaved calls attribute every request to the route that served it."""

    async def test_interleaved_calls_stay_attributed_to_their_routes(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        # The native default path (the out-of-scope SQL request) refuses without
        # touching any route dependency; identity is not this test's surface.
        monkeypatch.setattr(
            server, "extract_caller_identity", lambda header: (_ for _ in ()).throw(ClaimsExtractionError("refused"))
        )
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT)
        sql = RecordingClient(target=SQL_ENDPOINT)
        assemble(discovery, cypher, sql)
        env_before = dict(os.environ)

        describe, cypher_call, sql_call, native_call = await asyncio.gather(
            server.describe_schema(FakeContext(), RETAIL),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_cypher"),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2),
            server.query(FakeContext(), QUESTION, LOGISTICS, strategy="nl_to_sql"),
        )

        assert describe.structuredContent["result"]["state"] == "OK"
        assert discovery.calls == [RETAIL]
        assert cypher.invocations == 1 and sql.invocations == 1
        assert cypher.calls[0]["target"] == SERVE_ENDPOINT
        assert cypher.calls[0]["profile"]["userId"] == "alice"
        assert sql.calls[0]["target"] == SQL_ENDPOINT
        assert sql.calls[0]["profile"]["userId"] == "bob"
        assert sql_call.structuredContent["result"]["requestId"] == sql.calls[0]["request_id"]
        # The out-of-scope namespace ran the default path: no route dependency moved.
        assert native_call.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
        assert dict(os.environ) == env_before

    async def test_registration_order_does_not_change_the_outcome(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT)
        sql = RecordingClient(target=SQL_ENDPOINT)
        assemble(discovery, cypher, sql, sql_first=True)

        _describe, _cypher_call, sql_call, _native = await asyncio.gather(
            server.describe_schema(FakeContext(), RETAIL),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_cypher"),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2),
            server.query(FakeContext(), QUESTION, LOGISTICS, strategy="nl_to_sql"),
        )

        assert sql_call.structuredContent["result"]["requestId"] == sql.calls[0]["request_id"]
        assert sql.calls[0]["profile"]["userId"] == "bob"

    async def test_a_connection_fault_in_one_target_does_not_disturb_the_others(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT, error=ContextManagerError(503, "The service is unavailable."))
        sql = RecordingClient(target=SQL_ENDPOINT)
        assemble(discovery, cypher, sql)

        results = await asyncio.gather(
            server.describe_schema(FakeContext(), RETAIL),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_cypher"),
            server.query(FakeContext(), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2),
        )

        assert results[0].structuredContent["result"]["state"] == "OK"
        assert results[1].structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        assert results[2].structuredContent["result"]["requestId"] == sql.calls[0]["request_id"]
        assert cypher.invocations == 1 and sql.invocations == 1
        assert discovery.calls == [RETAIL]

    async def test_evidence_keeps_no_tokens_or_business_content(
        self, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None
    ) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        discovery = RecordingDiscovery()
        cypher = RecordingClient(target=SERVE_ENDPOINT)
        sql = RecordingClient(target=SQL_ENDPOINT)
        assemble(discovery, cypher, sql)

        await server.query(
            FakeContext(token="secret-token"), QUESTION, RETAIL, strategy="nl_to_sql", mode="standard", tierOverride=2
        )
        await server.query(FakeContext(token="secret-token"), QUESTION, RETAIL, strategy="nl_to_cypher")

        assert "secret-token" not in repr(sql.calls)
        assert QUESTION not in repr(sql.calls)
        assert "secret-token" not in repr(cypher.calls)


@pytest.mark.unit
class TestExplicitAssemblyRegression:
    """Explicit resource binding never rewrites the process environment or default session."""

    def test_binding_dao_binds_the_endpoint_resources_explicitly(self) -> None:
        config = EndpointConfig(
            url="http://127.0.0.1:8123",
            port=8123,
            region="us-east-1",
            roles_table="Roles",
            rrm_table="RRM",
            access_key_id="test",
            secret_access_key="test",
            binding_table="Bindings",
        )
        sentinel = object()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("coa_common.aws_config.sync_boto_config", lambda: sentinel)
            fake_boto3 = MagicMock()
            mp.setattr("coa_common.dao.dynamodb.boto3", fake_boto3)
            _binding_dao(config)

        assert fake_boto3.resource.call_args.args == ("dynamodb",)
        kwargs = fake_boto3.resource.call_args.kwargs
        assert kwargs["endpoint_url"] == "http://127.0.0.1:8123"
        assert kwargs["aws_access_key_id"] == "test"
        assert kwargs["aws_secret_access_key"] == "test"
        assert kwargs["region_name"] == "us-east-1"
        assert kwargs["config"] is sentinel

    def test_extension_install_never_touches_process_env_or_default_session(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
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
        monkeypatch.setattr(
            backend_extension,
            "build_http_identity",
            lambda **kwargs: (object(), lambda: object()),
        )
        monkeypatch.setattr(backend_extension, "build_explicit_service", lambda endpoint: object())

        def refuse_setup(**kwargs: Any) -> None:
            raise AssertionError("setup_default_session was called")

        monkeypatch.setattr(boto3, "setup_default_session", refuse_setup)
        env_before = dict(os.environ)
        config = MCPConfig(**EXTENSION_FIELDS, mcpx_state_dir=tmp_path)

        assert backend_extension.install(config) is True
        assert dict(os.environ) == env_before

        backend_dispatch.reset_selector()
        backend_extension._STATE = None
