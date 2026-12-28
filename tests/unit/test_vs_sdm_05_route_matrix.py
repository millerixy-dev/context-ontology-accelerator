# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 1.1 — the SQL route matrix at the native MCP query tool.

沿用通用分派扩展的原注册点（``backend_extension.install``）接入真实 SQL Serve
客户端（进程内 ``SqlServeApp``），在无 Cypher 端点的配置下对照 ``execute`` 的
true、省略、false 与 mode/tierOverride 冲突：核对载荷、预算、进度通知、审计与
错误映射；路由约束拒绝发生在身份判权之前，不转发、不审计、不落入默认云客户端。
VS-SDM-014 之后每次交付是正式 SQL 路径上的一笔整体下推，Serve 拒绝与路由移除
后提交数不变，且任何路径都不读取模型行集。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server
from coa_mcp.auth.claims import ClaimsExtractionError

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    NS,
    TEST_TOKEN_VALUE,
    RecordingContext,
    ServeBackedClient,
    install_sql_route,
    run_query,
    serving_stack,
)

pytestmark = pytest.mark.unit

OTHER_NS = "22222222-2222-4222-8222-222222222222"


@pytest.fixture()
def reset_dispatch() -> Iterator[None]:
    yield
    backend_dispatch.reset_selector()
    backend_extension._STATE = None


@pytest.fixture()
def no_native_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> object:
        raise AssertionError("the native default client must never run for a routed SQL request")

    monkeypatch.setattr(server, "_get_cm_client", refuse)


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    recording: list[dict[str, Any]] = []

    def record(caller: Any, tool: str, namespace: str | None, **kwargs: Any) -> None:
        recording.append({"tool": tool, "namespace": namespace, "user_id": caller.user_id, **kwargs})

    monkeypatch.setattr(server, "log_tool_invocation", record)
    return recording


async def routed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, namespaces: str = NS
) -> tuple[Any, ServeBackedClient, RecordingContext]:
    loopback, stack = serving_stack(tmp_path)
    client = ServeBackedClient(stack)
    install_sql_route(monkeypatch, tmp_path, client, namespaces=namespaces)
    return loopback, client, RecordingContext()


def submissions(loopback: Any) -> list[dict[str, Any] | None]:
    """The SQL service bodies the serve submitted so far."""
    return list(loopback.sql_service.requests)


class TestDelivery:
    """execute=true 与省略都经 SQL 路由交付，载荷与预算按原生契约转发。"""

    async def test_execute_true_and_omitted_both_deliver(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        try:
            for index, execute in enumerate((True, None), start=1):
                ctx = RecordingContext()
                result = await run_query(ctx, execute=execute, timeoutMs=5000)
                parsed = result.structuredContent["result"]
                rows = parsed["result"]["resultRows"]
                assert len(rows) == 501
                assert rows[0]["materials_name"] == "材料-0001"
                assert len(client.payloads) == index
                assert len(submissions(loopback)) == index  # one whole-plan submission per delivery
                payload = client.payloads[-1]
                options = payload["options"]
                assert options["strategy"] == "nl_to_sql"
                assert options["tierOverride"] == 2
                assert options["mode"] == "standard"
                assert options["maxResults"] == 1000
                assert options["timeoutMs"] == 5000
                assert "execute" not in options  # native contract: only false is serialized
                assert payload["profile"] == {"userId": "alice", "groups": [], "namespace": NS}
                correlation_id = payload["requestId"]
                uuid.UUID(correlation_id)
                assert client.token_lengths == [len(TEST_TOKEN_VALUE)] * index
                # 通知与审计都携带同一个关联号：每阶段先进度后日志，进度恰为 0.0 与 1.0
                assert [entry[0] for entry in ctx.notifications if entry[0] is not None] == [0.0, 1.0]
                assert all(correlation_id in entry[1] for entry in ctx.notifications)
                assert audit[-1]["tool"] == "query" and audit[-1]["user_id"] == "alice"
                assert audit[-1]["correlation_id"] == correlation_id
            submitted = submissions(loopback)
            assert all(body is not None and body["maxRows"] == 1001 for body in submitted)  # maxResults 1000 + N+1
            assert loopback.business_requests() == []  # zero model rowset pages
        finally:
            loopback.close()

    async def test_out_of_scope_namespace_keeps_the_native_dispatch(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, client, ctx = await routed(tmp_path, monkeypatch, namespaces=OTHER_NS)
        try:

            def refuse_native_identity(header: Any) -> Any:
                raise ClaimsExtractionError("no usable claims")

            monkeypatch.setattr(server, "extract_caller_identity", refuse_native_identity)
            result = await run_query(ctx)
            assert result.structuredContent["result"]["code"] == "AUTHENTICATION_REQUIRED"
            assert client.payloads == []  # the route never claimed this namespace
            assert client.stack.validator.headers == []  # the serve saw nothing at all
            assert submissions(loopback) == [] and loopback.business_requests() == []
            assert ctx.notifications == []
            assert audit == []
        finally:
            loopback.close()


class TestRefusals:
    """约束拒绝发生在身份判权之前，且零转发、零审计、零替代调用。"""

    async def test_false_and_conflicts_refuse_before_identity(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, client, ctx = await routed(tmp_path, monkeypatch)
        try:
            validator = backend_dispatch.selector().query_routes()[0].authorize  # noqa: F841
            for kwargs in (
                {"execute": False},
                {"mode": "deep-reasoning"},
                {"tierOverride": 1},
            ):
                result = await run_query(ctx, **kwargs)
                assert result.structuredContent["result"]["code"] == "INVALID_REQUEST"
            assert client.payloads == []
            assert ctx.notifications == []
            assert audit == []
        finally:
            loopback.close()

    async def test_constraint_refusal_never_resolves_identity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reset_dispatch: None, no_native_fallback: None
    ) -> None:
        loopback, client, ctx = await routed(tmp_path, monkeypatch)
        try:
            route = backend_dispatch.selector().query_routes()[0]
            selection = backend_dispatch.selector().resolve_query(
                strategy="nl_to_sql", namespace_id=NS, execute=False, mode="standard", tier_override=2
            )
            assert selection.refusal is not None and selection.route is None
            assert client.payloads == []
            # the route's admission dependency is the only judge; it never ran
            assert route.constraints.violation(execute=False, mode="standard", tier_override=2) is not None
            assert ctx.notifications == []
        finally:
            loopback.close()

    async def test_serve_denial_completes_the_lifecycle_and_never_falls_back(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        """MCP 判权通过、Serve 准入再次判权拒绝：拒绝走 HTTP 状态而非受控体，
        客户端按生产契约映射为调用方安全的 503，无替代调用。"""
        loopback, stack = serving_stack(tmp_path)
        stack.cedar.allowed = False  # the serve's own Cedar check denies
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx)
            assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
            assert len(client.payloads) == 1  # forwarded once, refused by the serve
            assert stack.audit and stack.audit[-1]["outcome"] == "denied"
            assert submissions(loopback) == []  # the serve's own denial submitted nothing
            assert loopback.business_requests() == []
            # the lifecycle still completes around the refused forward
            assert [entry[0] for entry in ctx.notifications if entry[0] is not None] == [0.0, 1.0]
            assert audit and audit[0]["success"] is False
        finally:
            loopback.close()
