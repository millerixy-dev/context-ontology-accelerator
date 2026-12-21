# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local order query tool and the loopback Serve client.

The guarded context, the Cedar service and the forward target are recording
stubs, so each test asserts exactly which layers a request reached and that a
refused query never produced a forward, a credential hand-off or a Serve call.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from coa_mcp.clients.context_manager import ContextManagerError
from coa_mcp.clients.local_serve import LocalServeClient, LocalServeEndpointError, validate_loopback_endpoint
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_auth.service import Decision
from coa_mcp.local_http.audit import LAYER_INVALID_REQUEST, LAYER_NAMESPACE_RESTRICTED, LAYER_SERVICE_UNAVAILABLE
from coa_mcp.local_http.guard import LocalHttpCallContext
from coa_mcp.local_http.server import DISCOVERY_TOOL_NAME, ServerDeps, build_server
from coa_mcp.tools.execution import QueryInvokeClient
from starlette.datastructures import State

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
SERVE_ENDPOINT = "http://127.0.0.1:8976/invoke"


class RecordingSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class StubService:
    """Cedar service stand-in: allow ``query`` unless told otherwise."""

    def __init__(self, allowed: bool = True, code: str = "ALLOWED", explode: bool = False) -> None:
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


def make_identity(namespaces: tuple[str, ...] | None = None, user_id: str = "alice") -> RequestIdentity:
    return RequestIdentity(principal=PrincipalIdentity(user_id=user_id), namespaces=namespaces)


class FakeContext:
    """A guarded per-request context with a correlation id and a bearer token."""

    def __init__(self, identity: RequestIdentity, correlation_id: str = "corr-query", token: str = "tok-123") -> None:
        call = LocalHttpCallContext(identity=identity, correlation_id=correlation_id)
        request = type(
            "R",
            (),
            {"state": State({"coa_local_http_call": call}), "headers": {"authorization": f"Bearer {token}"}},
        )()
        holder = type("RC", (), {"request": request})()
        self._holder = holder

    @property
    def request_context(self) -> Any:
        return self._holder


def make_deps(
    tmp_path: Any, sink: RecordingSink, executor: ThreadPoolExecutor, service: StubService, client: Any
) -> ServerDeps:
    return ServerDeps(
        validator=object(),
        identity_provider_factory=lambda: None,
        service_factory=lambda: service,
        state_dir=tmp_path,
        username="reader",
        password="reader-pass",
        audit_sink=sink,
        executor=executor,
        request_timeout_s=5.0,
        mcp_allowed_clients=frozenset({"coa-local-mcp"}),
        query_client=client,
    )


def query_arguments(
    query: str = "订单 O001 的支付状态是什么？", namespace: str = RETAIL, **extra: Any
) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "query": query,
        "namespaceId": namespace,
        "strategy": "nl_to_cypher",
        "tierOverride": 2,
    }
    arguments.update(extra)
    return arguments


async def build_with_query(tmp_path: Any, service: StubService, client: Any, sink: RecordingSink | None = None):
    sink = sink or RecordingSink()
    # The pool stays open for the whole test: closing it would make the next
    # run_in_executor call raise, which no assertion here wants to observe.
    pool = ThreadPoolExecutor(max_workers=2)
    mcp, _guard = build_server(make_deps(tmp_path, sink, pool, service, client), host="127.0.0.1", port=8907)
    return mcp, sink


@pytest.fixture()
def cypher_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
    monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")


@pytest.mark.unit
class TestLocalServeClient:
    def test_non_loopback_endpoints_are_refused(self) -> None:
        for endpoint in (
            "https://serve.example/invoke",
            "http://10.0.0.5/invoke",
            "http://127.0.0.1/invoke?x=1",
            "http://user:pw@127.0.0.1/invoke",
        ):
            with pytest.raises(LocalServeEndpointError):
                validate_loopback_endpoint(endpoint)

    def test_loopback_endpoints_normalize(self) -> None:
        assert validate_loopback_endpoint("http://127.0.0.1:8976/invoke") == "http://127.0.0.1:8976/invoke"
        assert validate_loopback_endpoint("http://localhost:8976/invoke/") == "http://localhost:8976/invoke"

    async def test_invoke_forwards_token_and_body_once(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"result": {}, "requestId": "r"})

        client = LocalServeClient(endpoint=SERVE_ENDPOINT, timeout_s=2, transport=httpx.MockTransport(handler))
        body = await client.invoke({"query": "q", "requestId": "r"}, "tok-abc")
        assert body == {"result": {}, "requestId": "r"}
        assert len(seen) == 1
        assert seen[0].url == "http://127.0.0.1:8976/invoke"
        assert seen[0].headers["authorization"] == "Bearer tok-abc"

    async def test_redirect_is_never_followed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://evil.example/invoke"})

        client = LocalServeClient(endpoint=SERVE_ENDPOINT, timeout_s=2, transport=httpx.MockTransport(handler))
        with pytest.raises(ContextManagerError) as error:
            await client.invoke({}, "tok-abc")
        assert error.value.status_code == 503

    async def test_transport_failure_is_a_caller_safe_503(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        client = LocalServeClient(endpoint=SERVE_ENDPOINT, timeout_s=2, transport=httpx.MockTransport(handler))
        with pytest.raises(ContextManagerError) as error:
            await client.invoke({}, "tok-abc")
        assert error.value.status_code == 503

    async def test_controlled_error_body_passes_through(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"error": "QueryAccessDeniedError", "statusCode": 403, "message": "denied", "requestId": "r"},
            )

        client = LocalServeClient(endpoint=SERVE_ENDPOINT, timeout_s=2, transport=httpx.MockTransport(handler))
        body = await client.invoke({}, "tok-abc")
        assert body["error"] == "QueryAccessDeniedError"

    def test_both_clients_satisfy_the_invoke_protocol(self) -> None:
        from coa_mcp.clients.context_manager import ContextManagerClient

        assert isinstance(ContextManagerClient(runtime_arn="arn", region="us-east-1"), QueryInvokeClient)
        assert isinstance(LocalServeClient(endpoint=SERVE_ENDPOINT, timeout_s=2), QueryInvokeClient)


@pytest.mark.unit
class TestToolSurface:
    async def test_default_surface_stays_discovery_only(self, tmp_path: Any) -> None:
        sink = RecordingSink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            deps = make_deps(tmp_path, sink, pool, StubService(), None)
            mcp, _guard = build_server(deps, host="127.0.0.1", port=8908)
            tools = await mcp.list_tools()
        assert [tool.name for tool in tools] == [DISCOVERY_TOOL_NAME]

    async def test_enabled_surface_lists_describe_schema_and_query(self, tmp_path: Any, cypher_enabled: None) -> None:
        mcp, _sink = await build_with_query(tmp_path, StubService(), StubServeClient())
        tools = await mcp.list_tools()
        assert [tool.name for tool in tools] == [DISCOVERY_TOOL_NAME, "query"]
        schema = next(tool for tool in tools if tool.name == "query").inputSchema
        assert set(schema.get("properties", {})) <= {
            "query",
            "namespaceId",
            "strategy",
            "tierOverride",
            "mode",
            "execute",
            "maxResults",
            "timeoutMs",
            "allowClarification",
            "includeDebugInfo",
        }
        assert set(schema.get("required", {})) == {"query", "namespaceId"}


@pytest.mark.unit
class TestRawArgumentGate:
    async def _call(self, mcp: Any, arguments: dict[str, Any]) -> Any:
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        return await mcp.call_tool("query", arguments)

    async def test_missing_strategy_is_invalid_request(self, tmp_path: Any, cypher_enabled: None) -> None:
        mcp, sink = await build_with_query(tmp_path, StubService(), StubServeClient())
        result = await self._call(mcp, {"query": "q", "namespaceId": RETAIL})
        assert result.isError is True
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INVALID_REQUEST"
        records = [record for record in sink.records if record["reject_layer"] == LAYER_INVALID_REQUEST]
        assert records and records[0]["detail"] == "unexpected_arguments"

    async def test_other_strategy_shape_is_invalid_request(self, tmp_path: Any, cypher_enabled: None) -> None:
        mcp, _sink = await build_with_query(tmp_path, StubService(), StubServeClient())
        result = await self._call(mcp, query_arguments(strategy="nl_to_sql"))
        assert result.isError is True
        assert json.loads(result.content[0].text)["code"] == "INVALID_REQUEST"

    async def test_identity_fields_in_input_are_invalid_request(self, tmp_path: Any, cypher_enabled: None) -> None:
        mcp, _sink = await build_with_query(tmp_path, StubService(), StubServeClient())
        result = await self._call(mcp, query_arguments(subject="alice", graphSource="s2-neo4j"))
        assert result.isError is True
        assert json.loads(result.content[0].text)["code"] == "INVALID_REQUEST"

    async def test_raw_cypher_input_is_refused_before_conversion(self, tmp_path: Any, cypher_enabled: None) -> None:
        mcp, _sink = await build_with_query(tmp_path, StubService(), StubServeClient())
        result = await self._call(mcp, query_arguments(query="MATCH (o:SalesOrder) RETURN o"))
        assert result.isError is True
        assert json.loads(result.content[0].text)["code"] == "INVALID_REQUEST"


@pytest.mark.unit
class TestAdmission:
    async def test_namespace_restricted_query_never_reaches_cedar_or_serve(
        self, tmp_path: Any, cypher_enabled: None
    ) -> None:
        service = StubService()
        client = StubServeClient()
        mcp, sink = await build_with_query(tmp_path, service, client)
        context = FakeContext(make_identity(namespaces=(LOGISTICS,)))
        mcp.get_context = lambda: context  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments())
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "NAMESPACE_UNAVAILABLE"
        assert payload["correlationId"] == "corr-query"
        assert service.calls == []
        assert client.calls == []
        records = [record for record in sink.records if record["reject_layer"] == LAYER_NAMESPACE_RESTRICTED]
        assert records and records[0]["action"] == "query"

    async def test_cedar_denied_query_is_not_forwarded(self, tmp_path: Any, cypher_enabled: None) -> None:
        service = StubService(allowed=False, code="NAMESPACE_UNAVAILABLE")
        client = StubServeClient()
        mcp, sink = await build_with_query(tmp_path, service, client)
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments())
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "NAMESPACE_UNAVAILABLE"
        assert service.calls == [("alice", "query", RETAIL)]
        assert client.calls == []
        denied = [record for record in sink.records if record["reject_layer"] == "cedar-denied"]
        assert denied and denied[-1]["decision_code"] == "NAMESPACE_UNAVAILABLE"

    async def test_authorization_dependency_failure_is_service_unavailable(
        self, tmp_path: Any, cypher_enabled: None
    ) -> None:
        service = StubService(explode=True)
        client = StubServeClient()
        mcp, sink = await build_with_query(tmp_path, service, client)
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments())
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "SERVICE_UNAVAILABLE"
        assert client.calls == []
        records = [record for record in sink.records if record["reject_layer"] == LAYER_SERVICE_UNAVAILABLE]
        assert records and records[0]["detail"].startswith("authorization_unexpected")

    async def test_closed_capability_gate_answers_strategy_unavailable(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("COA_LPG_CYPHER_ENABLED", raising=False)
        service = StubService()
        client = StubServeClient()
        mcp, sink = await build_with_query(tmp_path, service, client)
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments())
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "STRATEGY_UNAVAILABLE"
        assert service.calls == []  # gate stops before Cedar
        assert client.calls == []


@pytest.mark.unit
class TestForwarding:
    async def test_allowed_query_is_forwarded_with_request_identity(self, tmp_path: Any, cypher_enabled: None) -> None:
        service = StubService()
        client = StubServeClient()
        mcp, sink = await build_with_query(tmp_path, service, client)
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments(maxResults=10))
        assert result.isError is False
        payload = result.structuredContent["result"]
        assert payload["result"]["rowCount"] == 1
        assert payload["state"] == "OK"
        forward = client.calls[0]
        assert forward["token"] == "tok-123"
        assert forward["runtime_session_id"] is None
        payload = forward["payload"]
        assert payload["query"] == "订单 O001 的支付状态是什么？"
        assert payload["namespace"] == RETAIL
        assert payload["profile"] == {"userId": "alice", "namespace": RETAIL, "groups": []}
        assert payload["options"]["strategy"] == "nl_to_cypher"
        assert payload["options"]["tierOverride"] == 2
        assert payload["requestId"] == "corr-query"
        records = [record for record in sink.records if record["action"] == "query" and not record["reject_layer"]]
        assert records and records[0]["decision_code"] == "ALLOWED"

    async def test_serve_denial_maps_to_query_access_denied(self, tmp_path: Any, cypher_enabled: None) -> None:
        client = StubServeClient(error=ContextManagerError(403, "denied", error_type="QueryAccessDeniedError"))
        mcp, _sink = await build_with_query(tmp_path, StubService(), client)
        mcp.get_context = lambda: FakeContext(make_identity())  # type: ignore[method-assign]
        result = await mcp.call_tool("query", query_arguments())
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "QUERY_ACCESS_DENIED"
        assert payload["correlationId"] == "corr-query"
