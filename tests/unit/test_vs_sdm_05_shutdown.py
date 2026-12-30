# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 2.2 — withdrawal, route removal and the native baseline.

无权主体重复提问在 MCP 判权之后由 Serve 准入再次拒绝，每次零 SQL 提交、零业务读取；
撤回就绪记录后，后续提问在就绪阶段终止、提交数停在基线（VS-SDM-014：每次交付是
正式 SQL 路径上的一笔整体下推，任何路径都不读取模型行集）；移除 SQL 路由
配置并重装原生配置后，查询与发现路由回到空、非目标域与其他策略保持原生
契约，SDM 查询凭据不出解析器、Serve 与夹具零接触。Cypher 装配的显式图
查询回归由前置归档的分派扩展测试保留，这里证明 SQL 路由从不认领该策略。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server
from coa_mcp.auth.claims import ClaimsExtractionError
from coa_mcp.config import MCPConfig

# isort: off

# The harness puts deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    CODE,
    NS,
    QUERY_VALUE,
    READY_FLAG_FIELD,
    RecordingContext,
    ServeBackedClient,
    SRC,
    TrustState,
    install_sql_route,
    run_query,
    serving_stack,
    stage_outcomes,
)

pytestmark = pytest.mark.unit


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


def error_of(result: Any) -> dict[str, Any]:
    """The controlled error envelope the native tool returned."""
    return result.structuredContent["result"]


def submissions(loopback: Any) -> int:
    """How many whole-plan SQL submissions the serve made so far."""
    return len(loopback.sql_service.requests)


class TestWithdrawal:
    """拒绝与撤回都在业务读取前终止，重复提问每次都保持零读数。"""

    async def test_unauthorized_subject_repeats_refuse_with_zero_reads(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        stack.provider.bound = False  # the subject carries no local binding
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            for _ in range(2):
                result = await run_query(ctx, timeoutMs=5000)
                assert error_of(result)["code"] == "SERVICE_UNAVAILABLE"
            assert len(client.payloads) == 2  # forwarded each time, refused each time
            assert stack.validator.headers  # the serve judged every request itself
            assert stage_outcomes(stack) == [("denied", "identity"), ("denied", "identity")]
            assert submissions(loopback) == 0  # zero SQL submissions across the repeats
            assert loopback.business_requests() == []  # zero rowset reads across the repeats
            assert all(entry["success"] is False for entry in audit)
        finally:
            loopback.close()

    async def test_withdrawn_readiness_refuses_before_any_read(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        trust: TrustState = stack.trust
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            assert len(result.structuredContent["result"]["result"]["resultRows"]) == 501
            assert submissions(loopback) == 1  # the delivered plan went once to the SQL service
            submissions_baseline = submissions(loopback)

            assert trust.coordinator.withdraw(NS, SRC, CODE) is True
            assert trust.source_row[READY_FLAG_FIELD] is False  # the cleanup flag followed the record

            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed
            assert submissions(loopback) == submissions_baseline  # zero submissions after withdrawal
            assert loopback.business_requests() == []  # and never a model rowset page, before or after
            assert ("error", "readiness") in stage_outcomes(stack)
            assert audit[-1]["success"] is False
        finally:
            loopback.close()


class TestRouteRemoval:
    """移除 SQL 路由并重启原生装配后，SDM 专有配置不影响任何原生行为。"""

    async def test_removed_sql_route_restores_the_native_dispatch(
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
        ctx = RecordingContext()
        try:
            # the SQL route never claims the Cypher strategy while it is installed
            selection = backend_dispatch.selector().resolve_query(
                strategy="nl_to_cypher", namespace_id=NS, execute=True, mode="standard", tier_override=2
            )
            assert selection.route is None and selection.refusal is None

            result = await run_query(ctx, timeoutMs=5000)
            assert len(result.structuredContent["result"]["result"]["resultRows"]) == 501
            assert submissions(loopback) == 1  # one whole-plan submission delivered the rows
            baseline_payloads = len(client.payloads)
            baseline_submissions = submissions(loopback)
            baseline_serve_headers = len(stack.validator.headers)

            # remove the SQL route configuration and restart the native assembly
            backend_dispatch.reset_selector()
            backend_extension._STATE.shutdown(wait=False)
            backend_extension._STATE = None

            selector = backend_dispatch.selector()
            assert selector.query_routes() == ()
            assert selector.discovery_routes() == ()
            # the default native configuration installs nothing
            assert backend_extension.install(MCPConfig()) is False
            assert backend_dispatch.selector().query_routes() == ()

            def refuse_native_identity(header: Any) -> Any:
                raise ClaimsExtractionError("no usable claims")

            monkeypatch.setattr(server, "extract_caller_identity", refuse_native_identity)
            # Without the route the native dispatch answers for itself: an
            # unrouted SQL pin reaches the native authentication boundary,
            # while the native Cypher capability gate (off in this assembly)
            # precedes identity entirely.
            result = await run_query(ctx, strategy="nl_to_sql")
            assert error_of(result)["code"] == "AUTHENTICATION_REQUIRED"
            result = await run_query(ctx, strategy="nl_to_cypher")
            assert error_of(result)["code"] == "STRATEGY_UNAVAILABLE"
            assert len(client.payloads) == baseline_payloads  # no further SQL forwards
            assert submissions(loopback) == baseline_submissions  # no further SQL submissions
            assert loopback.business_requests() == []
            assert len(stack.validator.headers) == baseline_serve_headers  # the serve was never contacted again
            # 无 SDM 凭据串用：转发的载荷从不携带查询凭据值
            assert all(QUERY_VALUE not in json.dumps(payload) for payload in client.payloads)
        finally:
            loopback.close()
