# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 2.3 — the 04A cross-page fixture through the native MCP query tool.

复用 04A 的同快照 501 行夹具（前 500 行 type A、第 501 行 type B、第 10/11 行
明细重复对），经原生 ``query`` 工具与真实 SQL Serve 交付：验收问题答出明细重数
与 A=500、B=1 的分类计数；第二页 502、超时、缺快照与在途撤权都以受控错误终止
——无部分交付、无伪空集、无云端替代调用，重试留在同一预算与快照内。传输层
（真实 /mcp 端到端）由 1.4 套件覆盖，这里核对工具层到执行器的完整交付链。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    AGGREGATE_SQL,
    QUERY_BEARER,
    SNAPSHOT_BASIS,
    RecordingContext,
    ServeBackedClient,
    install_sql_route,
    run_query,
    serving_stack,
    stage_outcomes,
)

pytestmark = pytest.mark.unit

AGGREGATE_QUESTION = "按材料类型统计材料记录数"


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


class TestAcceptanceQuestions:
    """明细重数与分类计数跨第 500、501 行交付，读取按核准全序与快照基准。"""

    async def test_detail_multiplicity_and_type_counts_over_two_pages(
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
            detail = await run_query(ctx, timeoutMs=5000)
            rows = detail.structuredContent["result"]["result"]["resultRows"]
            assert len(rows) == 501
            names = [row["materials_name"] for row in rows]
            assert names.count("材料-0010") == 2  # the duplicate pair keeps its multiplicity

            stack.writer.sql = AGGREGATE_SQL
            aggregate = await run_query(ctx, AGGREGATE_QUESTION, timeoutMs=5000)
            counts = aggregate.structuredContent["result"]["result"]["resultRows"]
            assert counts == [
                {"materials_type": "A", "material_count": 500},
                {"materials_type": "B", "material_count": 1},
            ]

            # 两次交付都走 SQL 路由：同一客户端、审计关联号与载荷关联号一致
            assert len(client.payloads) == 2
            for payload, entry in zip(client.payloads, audit, strict=True):
                assert entry["correlation_id"] == payload["requestId"]
            # 每一页都按核准全序与声明快照读取，且只携带查询凭据
            reads = loopback.business_requests()
            assert reads
            for request in reads:
                assert request["params"]["sort"] == "id:asc,materials_id:asc"
                assert request["params"]["batch"] == SNAPSHOT_BASIS
                assert request["authorization"] == QUERY_BEARER
        finally:
            loopback.close()

    async def test_every_page_is_read_in_the_same_snapshot_within_one_budget(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            assert len(result.structuredContent["result"]["result"]["resultRows"]) == 501
            reads = loopback.business_requests()
            assert len(reads) == 2  # 501 rows over the fixture's 500-row pages
            assert {request["params"]["page"] for request in reads} == {"1", "2"}
            assert all(request["params"]["batch"] == SNAPSHOT_BASIS for request in reads)
            assert len({request["authorization"] for request in reads}) == 1
        finally:
            loopback.close()


class TestFaultMatrix:
    """第二页故障终止交付：受控错误而非部分行集，重试不越过预算与快照。"""

    async def test_second_page_502_delivers_no_partial_result(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        loopback.httpd.mode = "http_502"  # every page from the second one answers 502
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed  # 无部分交付、无伪空集
            assert client.payloads  # forwarded once through the SQL route, no cloud fallback
            assert audit[-1]["success"] is False
            # 校正重试留在同一快照内
            assert loopback.business_requests()
            assert all(request["params"]["batch"] == SNAPSHOT_BASIS for request in loopback.business_requests())
        finally:
            loopback.close()

    async def test_timeout_stops_the_delivery_within_the_caller_budget(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        loopback.httpd.mode = "slow"
        loopback.httpd.slow_seconds = 1.0
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=300)  # the caller budget narrows the deadline
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed
            assert client.payloads
            assert loopback.business_requests()  # the slow read happened, nothing delivered
        finally:
            loopback.close()

    async def test_missing_snapshot_refuses_mid_read(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        loopback.httpd.mode = "snapshot_drift"  # the second page answers a foreign snapshot basis
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed
            assert client.payloads
            assert audit[-1]["success"] is False
            # 声明快照的页正常读取；漂移页之后无交付
            page_one = [request for request in loopback.business_requests() if request["params"]["page"] == "1"]
            assert page_one and all(request["params"]["batch"] == SNAPSHOT_BASIS for request in page_one)
        finally:
            loopback.close()

    async def test_in_flight_revocation_delivers_nothing(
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

            def revoke_from_first_page(page: int) -> None:
                stack.revoke_probes()

            loopback.httpd.on_page_served = revoke_from_first_page
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "NAMESPACE_UNAVAILABLE"  # the serve's 403 maps to the caller-safe code
            assert "resultRows" not in parsed
            assert loopback.business_requests()  # pages were read, never delivered
            assert stage_outcomes(stack) == [("error", "dispatch")]
            assert audit[-1]["success"] is False
        finally:
            loopback.close()
