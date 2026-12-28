# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 1.4 — the two-tool surface on the native /mcp endpoint.

真实 Streamable HTTP /mcp（uvicorn 回环 + FastMCP session manager）上启动 SDM
装配：发现共享路由 + SQL 查询路由（``backend_extension.install`` 的原注册点）
经进程内 ``SqlServeApp`` 交付。先取同构建未装扩展的工具基线，再对照
initialize、tools/list 的 15 项与 Schema 平价。四类主体——仅发现、仅查询、
两者都有、跨域令牌——逐项核对词表版本与激活记录一致、两项授权独立判断、
拒绝时零转发（Serve 与发现读取都未见请求）。VS-SDM-014 之后每次交付是正式 SQL
路径上的一笔整体下推（零模型行集读取），拒绝路径零提交。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
import uvicorn
from coa_mcp import backend_dispatch, backend_extension, local_native, server
from coa_mcp.local_auth import http_identity
from coa_mcp.local_auth.oidc_token import LocalOidcError
from coa_mcp.local_auth.service import Decision
from coa_mcp.local_discovery import DiscoveryResult
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from pytest import MonkeyPatch

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    NS,
    SERVE_PORT,
    TEST_CLIENT,
    ServeBackedClient,
    ServeStack,
    TrustState,
    activated,
    fixture_server,
    post_invoke,
    refusal_body,
    sql_payload,
    stage_outcomes,
)

from sdm_connector.query_executor import ModelScopeProof
from sdm_connector.scope_resolution import (
    CREDENTIAL_RECORD_FIELDS,
    SUBJECT_RECORD_FIELDS,
    CredentialScope,
    ModelScopeEvidence,
    RequestScopePin,
    SubjectGrant,
)

pytestmark = pytest.mark.unit

OTHER_NS = "22222222-2222-4222-8222-222222222222"
ISSUER = "http://127.0.0.1:9/realms/coa-local-test"  # never contacted; JWKS is mocked
AUDIENCE = "coa-local-api"
KID = "kid-sdm05-surface"
QUESTION = "该事项的每份材料叫什么、需要几份、是否必需？"
DETAIL_SUBMISSION = "SELECT materials_name, copy_cnt, material_necessity FROM S00017H ORDER BY id"
PARTICIPANT = {"code": "S00017H", "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}

SUBJECT_BOTH = "subject-both"
SUBJECT_QUERY = "subject-query"
SUBJECT_DISCOVER = "subject-discover"
SUBJECT_CROSS = "subject-cross"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk() -> dict[str, Any]:
    numbers = _PRIVATE_KEY.public_key().public_numbers()

    def b64(value: int, length: int) -> str:
        return jwt.utils.base64url_encode(value.to_bytes(length, byteorder="big")).decode()

    return {"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256", "n": b64(numbers.n, 256), "e": b64(numbers.e, 3)}


def make_token(sub: str = SUBJECT_BOTH, *, namespaces: list[str] | None = None) -> str:
    """An RS256 access token; ``namespaces`` pins the token's domain restriction."""
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": sub,
        "aud": AUDIENCE,
        "azp": TEST_CLIENT,
        "exp": int(time.time()) + 3600,
        "coa_token_use": "access",
    }
    if namespaces is not None:
        claims["namespaces"] = namespaces
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})


class JwtAdmissionValidator:
    """The serve-side admission validator over the forwarded RS256 token.

    生产上 Serve 独立校验转发的凭据；harness 以同一密钥验证签名、受众、签发方
    与客户端，伪造或越权令牌照旧拒绝。
    """

    def __init__(self) -> None:
        self.headers: list[str] = []

    def validate(self, header: str | None) -> Any:
        self.headers.append(header or "")
        token = (header or "").removeprefix("Bearer ")
        try:
            jwt.decode(
                token,
                _PRIVATE_KEY.public_key(),
                algorithms=["RS256"],
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["exp", "iss", "sub", "aud"]},
            )
        except jwt.PyJWTError as error:
            raise LocalOidcError(f"token rejected: {error}") from None
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
        if claims.get("azp") != TEST_CLIENT:
            raise LocalOidcError("client_not_permitted_for_query")
        return SimpleNamespace(client_id=TEST_CLIENT)


class StubBindingStore:
    """Issuer+subject to principal mapping with per-request read evidence."""

    def __init__(self) -> None:
        self.bindings = {
            SUBJECT_BOTH: "alice",
            SUBJECT_QUERY: "query_user",
            SUBJECT_DISCOVER: "discover_user",
            SUBJECT_CROSS: "cross_user",
        }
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


def write_oidc_config(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "issuers": [
                    {
                        "issuer": ISSUER,
                        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                        "clients": [TEST_CLIENT, "coa-local-api"],
                        "audience": AUDIENCE,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def write_trust_config(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "principals": {
                    user: {"user_id": user, "email": f"{user}@example.com", "email_verified": True, "enabled": True}
                    for user in ("alice", "query_user", "discover_user", "cross_user")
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


class RunningSurface:
    """The started native server plus every observable the tests assert on."""

    def __init__(
        self,
        port: int,
        store: StubBindingStore,
        service: StubService,
        stack: ServeStack,
        trust: TrustState,
        server: Any = None,
    ) -> None:
        self.port = port
        self.store = store
        self.service = service
        self.stack = stack
        self.trust = trust
        self.server = server  # the fixture SDM origin: its SQL service records every submission
        self.discovery_calls: list[dict[str, Any]] = []
        self.audit_calls: list[tuple[Any, str, str | None, dict[str, Any]]] = []
        self.client: ServeBackedClient | None = None
        self.baseline: dict[str, dict[str, Any]] = {}
        self.published_version: str = ""

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def reset_evidence(self) -> None:
        self.discovery_calls.clear()
        self.audit_calls.clear()
        self.store.calls.clear()
        self.service.calls.clear()
        self.stack.audit.clear()
        self.stack.validator.headers.clear()
        assert self.server is not None
        self.server.sql_service.requests.clear()
        assert self.client is not None
        self.client.payloads.clear()
        self.client.token_lengths.clear()


@pytest.fixture(scope="module")
def sdm_surface(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """Start the native FastMCP server once with the SDM assembly installed."""
    from coa_mcp.config import MCPConfig

    tmp_path = tmp_path_factory.mktemp("sdm05-surface")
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
        ("SCL_MCPX_OIDC_CONFIG", str(tmp_path / "oidc.json")),
        ("SCL_MCPX_TRUST_CONFIG", str(tmp_path / "trust.json")),
        ("SCL_MCPX_STATE_DIR", str(tmp_path)),
        ("SCL_MCPX_SQL_ENDPOINT", f"http://127.0.0.1:{SERVE_PORT}/invoke"),
        ("SCL_MCPX_SQL_NAMESPACES", NS),
    ):
        os.environ[name] = value
    write_oidc_config(tmp_path / "oidc.json")
    write_trust_config(tmp_path / "trust.json")

    mp = MonkeyPatch()
    loopback = fixture_server()
    trust = TrustState(tmp_path, loopback.endpoint)
    record = activated(trust)
    store = StubBindingStore()
    service = StubService()
    stack = ServeStack(trust, loopback, validator=JwtAdmissionValidator())
    running = RunningSurface(reserve_port(), store, service, stack, trust, server=loopback)
    running.published_version = record["publishedVersion"]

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
            entry = trust.entry
            running.discovery_calls.append({"namespace_id": namespace_id, "limit": limit, "username": username})
            return DiscoveryResult(
                payload={
                    "state": "OK",
                    "classes": [
                        {
                            "iri": f"http://coa.local/sdm#{entry['table']}",
                            "properties": [column["name"] for column in entry["columns"]],
                        }
                    ],
                    "ontologyVersion": entry["publishedVersion"],
                }
            )

        mp.setattr(backend_dispatch, "resolve_schema", stub_resolve_schema)
        mp.setattr(
            server,
            "log_tool_invocation",
            lambda caller, tool_name, namespace_id, **kwargs: running.audit_calls.append(
                (caller, tool_name, namespace_id, kwargs)
            ),
        )

        # The same-build baseline: tools and schemas before any extension install.
        running.baseline = {tool.name: tool.model_dump() for tool in asyncio.run(server.mcp.list_tools())}

        client = ServeBackedClient(running.stack)
        running.client = client
        config = MCPConfig(
            mcpx_oidc_config=tmp_path / "oidc.json",
            mcpx_trust_config=tmp_path / "trust.json",
            mcpx_state_dir=tmp_path,
            mcpx_sql_endpoint=f"http://127.0.0.1:{SERVE_PORT}/invoke",
            mcpx_sql_namespaces=NS,
        )
        assert local_native.install(config) is False
        assert backend_extension.install(config, query_client_factory=lambda: client) is True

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
        loopback.close()


@pytest.fixture()
def jwks_mock() -> Any:
    """Serve the test JWKS without any network access for the token validator."""

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"keys": [_jwk()]}

    with MonkeyPatch.context() as mp:
        mp.setattr("coa_mcp.local_auth.oidc_token.requests.get", lambda *a, **k: FakeResponse())
        yield


@pytest.fixture(autouse=True)
def fresh_evidence(sdm_surface: RunningSurface, jwks_mock: None) -> Any:
    running = sdm_surface
    running.reset_evidence()
    yield
    running.reset_evidence()


async def open_session(running: RunningSurface, token: str) -> tuple[Any, ClientSession, Any]:
    """Open an initialized MCP client session with one fixed Bearer token."""
    context = streamablehttp_client(running.mcp_url, headers={"Authorization": f"Bearer {token}"})
    read, write, _ = await context.__aenter__()
    session = ClientSession(read, write)
    await session.__aenter__()
    init = await session.initialize()
    return context, session, init


async def call_tool(running: RunningSurface, token: str, name: str, arguments: dict[str, Any]) -> Any:
    context, session, _ = await open_session(running, token)
    try:
        return await session.call_tool(name, arguments)
    finally:
        await session.__aexit__(None, None, None)
        await context.__aexit__(None, None, None)


QUERY_ARGS = {"query": QUESTION, "namespaceId": NS, "strategy": "nl_to_sql", "mode": "standard", "tierOverride": 2}
DESCRIBE_ARGS = {"namespaceId": NS, "includeProperties": True}


@pytest.mark.unit
class TestSurfaceParity:
    """initialize 与 tools/list 对照同构建默认基线，扩展装配不改工具契约。"""

    async def test_initialize_and_tools_list_match_the_baseline(self, sdm_surface: RunningSurface) -> None:
        running = sdm_surface
        context, session, init = await open_session(running, make_token())
        try:
            assert init.serverInfo.name
            tools = await session.list_tools()
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)

        assert {tool.name: tool.model_dump() for tool in tools.tools} == running.baseline
        assert len(tools.tools) == 15
        assert {"describe_schema", "query"} <= {tool.name for tool in tools.tools}


@pytest.mark.unit
class TestAuthorizationIndependence:
    """仅发现、仅查询、两者都有、跨域主体：授权独立判断，拒绝零转发。"""

    async def test_discovery_only_principal_sees_the_vocabulary_but_never_queries(
        self, sdm_surface: RunningSurface
    ) -> None:
        running = sdm_surface
        running.service.decisions = {"query": (False, "ACCESS_DENIED")}
        token = make_token(SUBJECT_DISCOVER)
        described = await call_tool(running, token, "describe_schema", DESCRIBE_ARGS)
        result = await call_tool(running, token, "query", QUERY_ARGS)
        running.service.decisions = None

        payload = described.structuredContent["result"]
        assert payload["state"] == "OK"
        # 词表版本与激活记录核验的发布版本一致
        assert payload["ontologyVersion"] == running.trust.entry["publishedVersion"]
        assert payload["classes"][0]["properties"] == [column["name"] for column in running.trust.entry["columns"]]
        assert running.discovery_calls == [{"namespace_id": NS, "limit": 100, "username": "reader"}]
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.client is not None and running.client.payloads == []
        assert running.stack.validator.headers == []  # the serve saw nothing at all
        assert submissions(running) == [] and zero_rowset_reads(running)

    async def test_query_only_principal_delivers_rows_without_discovery(self, sdm_surface: RunningSurface) -> None:
        running = sdm_surface
        running.service.decisions = {"viewOntology": (False, "ACCESS_DENIED")}
        token = make_token(SUBJECT_QUERY)
        described = await call_tool(running, token, "describe_schema", DESCRIBE_ARGS)
        result = await call_tool(running, token, "query", QUERY_ARGS)
        running.service.decisions = None

        assert described.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.discovery_calls == []  # refused discovery read nothing
        rows = result.structuredContent["result"]["result"]["resultRows"]
        assert len(rows) == 501
        assert rows[0]["materials_name"] == "材料-0001"
        assert running.client is not None and len(running.client.payloads) == 1
        payload = running.client.payloads[0]
        assert payload["profile"]["userId"] == "query_user"
        assert payload["profile"]["namespace"] == NS
        assert stage_outcomes(running.stack) == [("admitted", "dispatch")]
        # 501 行交付是一笔整体下推：模型编码改名、参与者回显、零行集读取
        submitted = submissions(running)
        assert len(submitted) == 1
        assert submitted[0] is not None
        assert submitted[0]["statement"] == DETAIL_SUBMISSION
        assert submitted[0]["participants"] == [PARTICIPANT]
        assert zero_rowset_reads(running)

    async def test_both_permissions_deliver_end_to_end(self, sdm_surface: RunningSurface) -> None:
        running = sdm_surface
        token = make_token()
        described = await call_tool(running, token, "describe_schema", DESCRIBE_ARGS)
        result = await call_tool(running, token, "query", QUERY_ARGS)

        assert described.structuredContent["result"]["state"] == "OK"
        rows = result.structuredContent["result"]["result"]["resultRows"]
        assert len(rows) == 501
        audits = {entry[1]: entry for entry in running.audit_calls}
        assert audits["describe_schema"][0].user_id == "alice"
        assert audits["query"][0].user_id == "alice"
        client = running.client
        assert client is not None
        assert audits["query"][3]["correlation_id"] == client.payloads[0]["requestId"]
        assert len(submissions(running)) == 1 and zero_rowset_reads(running)

    async def test_cross_domain_token_is_refused_before_any_forward(self, sdm_surface: RunningSurface) -> None:
        """令牌只携带其他域：绑定照读，域限制在判权前终止，两项零转发。"""
        running = sdm_surface
        token = make_token(SUBJECT_CROSS, namespaces=[OTHER_NS])
        described = await call_tool(running, token, "describe_schema", DESCRIBE_ARGS)
        result = await call_tool(running, token, "query", QUERY_ARGS)

        assert described.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert result.structuredContent["result"]["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.store.calls == [(ISSUER, SUBJECT_CROSS), (ISSUER, SUBJECT_CROSS)]
        assert running.service.calls == []  # Cedar never ran for the other domain
        assert running.discovery_calls == []
        assert running.client is not None and running.client.payloads == []
        assert running.stack.validator.headers == []


NON_TARGET_SOURCE = "DS-not-this-source"
CREDENTIAL_MATERIAL_FIELDS = frozenset({"secret", "token", "password", "credential", "api_key", "bearer"})


def submissions(running: RunningSurface) -> list[dict[str, Any] | None]:
    """The SQL service bodies the serve submitted since the last evidence reset."""
    assert running.server is not None
    return list(running.server.sql_service.requests)


def zero_rowset_reads(running: RunningSurface) -> bool:
    """Whether the fixture origin saw no request on the model rowset path."""
    assert running.server is not None
    return running.server.business_requests() == []


def _strategy(running: RunningSurface) -> Any:
    """The serve's SQL strategy behind the native dispatch."""
    return running.stack.app._deps.orchestrator._structured_query_tier._strategies[0]


@pytest.mark.unit
class TestScopeProviderClosure:
    """VS-SDM-08 任务 4.1 — 移除范围提供器后重放实际工具调用。

    移除提供器等价于 serve 配置不带 subjectScopePath / credentialScopePath：
    目标查询以受控拒绝终止且零业务读取，发现权限走原生层 Cedar 独立判断，
    非目标源在分派层按既有 ValidationError 拒绝，工具 Schema 与授权动作不变。
    """

    async def test_a_target_query_refuses_and_recovers_when_the_stores_return(
        self, sdm_surface: RunningSurface
    ) -> None:
        running = sdm_surface
        strategy = _strategy(running)
        saved = strategy._scope_resolver
        strategy._scope_resolver = None
        try:
            result = await call_tool(running, make_token(SUBJECT_QUERY), "query", QUERY_ARGS)
        finally:
            strategy._scope_resolver = saved
        payload = result.structuredContent["result"]
        assert payload["code"] == "NAMESPACE_UNAVAILABLE"
        assert running.client is not None and len(running.client.payloads) == 1  # forwarded, nothing executed
        assert not any(record.get("outcome") == "ok" for record in running.stack.audit)
        assert submissions(running) == [] and zero_rowset_reads(running)  # refused before any submission
        recovered = await call_tool(running, make_token(SUBJECT_QUERY), "query", QUERY_ARGS)
        assert len(recovered.structuredContent["result"]["result"]["resultRows"]) == 501
        assert len(submissions(running)) == 1  # the recovered replay is one whole-plan submission

    async def test_discovery_stays_permitted_without_the_scope_stores(self, sdm_surface: RunningSurface) -> None:
        running = sdm_surface
        strategy = _strategy(running)
        saved = strategy._scope_resolver
        strategy._scope_resolver = None
        try:
            described = await call_tool(running, make_token(SUBJECT_QUERY), "describe_schema", DESCRIBE_ARGS)
        finally:
            strategy._scope_resolver = saved
        payload = described.structuredContent["result"]
        assert payload["state"] == "OK"
        assert payload["ontologyVersion"] == running.trust.entry["publishedVersion"]
        assert running.discovery_calls == [{"namespace_id": NS, "limit": 100, "username": "reader"}]

    async def test_native_tool_schema_and_cedar_actions_are_unchanged(self, sdm_surface: RunningSurface) -> None:
        running = sdm_surface
        context, session, _ = await open_session(running, make_token(SUBJECT_QUERY))
        try:
            tools = await session.list_tools()
        finally:
            await session.__aexit__(None, None, None)
            await context.__aexit__(None, None, None)
        assert {tool.name: tool.model_dump() for tool in tools.tools} == running.baseline

        strategy = _strategy(running)
        saved = strategy._scope_resolver
        strategy._scope_resolver = None
        try:
            await call_tool(running, make_token(SUBJECT_QUERY), "describe_schema", DESCRIBE_ARGS)
            await call_tool(running, make_token(SUBJECT_QUERY), "query", QUERY_ARGS)
        finally:
            strategy._scope_resolver = saved
        actions = [call[0] for call in running.service.calls]
        assert "viewOntology" in actions and "query" in actions

    async def test_a_non_target_source_is_refused_the_same_way(self, sdm_surface: RunningSurface) -> None:
        """非目标源在分派层按既有 ValidationError 拒绝，与范围提供器无关。"""
        running = sdm_surface
        token = make_token(SUBJECT_QUERY)
        with_scope = refusal_body(
            await post_invoke(running.stack, sql_payload(options={"dataSourceId": NON_TARGET_SOURCE}), token=token)
        )
        strategy = _strategy(running)
        saved = strategy._scope_resolver
        strategy._scope_resolver = None
        try:
            without_scope = refusal_body(
                await post_invoke(running.stack, sql_payload(options={"dataSourceId": NON_TARGET_SOURCE}), token=token)
            )
        finally:
            strategy._scope_resolver = saved
        assert with_scope["statusCode"] == 400 and without_scope["statusCode"] == 400
        assert with_scope["error"] == "ValidationError" == without_scope["error"]
        assert "Invalid options.dataSourceId." in with_scope["message"]
        assert without_scope["message"] == with_scope["message"]


@pytest.mark.unit
class TestCredentialReferenceContract:
    """VS-SDM-08 任务 4.2 — 与 07 的受信凭据引用契约核对：范围解析不依赖明文凭据。"""

    @pytest.mark.parametrize(
        "evidence_type", (SubjectGrant, CredentialScope, ModelScopeEvidence, RequestScopePin, ModelScopeProof)
    )
    def test_scope_chain_types_carry_no_credential_material(self, evidence_type: Any) -> None:
        fields = {field.name for field in dataclasses.fields(evidence_type)}
        assert not fields & CREDENTIAL_MATERIAL_FIELDS
        if evidence_type is RequestScopePin:
            assert "credential_ref" in fields  # the 07 trusted reference by name only

    def test_store_records_carry_no_credential_keys(self) -> None:
        assert not set(SUBJECT_RECORD_FIELDS) & CREDENTIAL_MATERIAL_FIELDS
        assert not set(CREDENTIAL_RECORD_FIELDS) & CREDENTIAL_MATERIAL_FIELDS

    async def test_a_refused_query_leaves_no_credential_trace_on_the_wire(self, sdm_surface: RunningSurface) -> None:
        """提供器移除后的拒绝响应不携带凭据引用或主体细节。"""
        running = sdm_surface
        strategy = _strategy(running)
        saved = strategy._scope_resolver
        strategy._scope_resolver = None
        try:
            result = await call_tool(running, make_token(SUBJECT_QUERY), "query", QUERY_ARGS)
        finally:
            strategy._scope_resolver = saved
        body = result.structuredContent["result"]
        assert body["code"] == "NAMESPACE_UNAVAILABLE"
        assert "SDM_CREDENTIAL" not in str(body) and SUBJECT_QUERY not in str(body)
        assert submissions(running) == [] and zero_rowset_reads(running)

    async def test_the_delivered_rows_never_carry_credential_material(self, sdm_surface: RunningSurface) -> None:
        """正常交付路径同样只含业务列：凭据引用只存在于服务端配置。"""
        running = sdm_surface
        result = await call_tool(running, make_token(SUBJECT_QUERY), "query", QUERY_ARGS)
        rows = result.structuredContent["result"]["result"]["resultRows"]
        assert rows
        assert not any(set(row) & CREDENTIAL_MATERIAL_FIELDS for row in rows)
        assert len(submissions(running)) == 1 and zero_rowset_reads(running)
