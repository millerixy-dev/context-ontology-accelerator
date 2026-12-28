# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 2.3 — the 04A cross-page fixture through the native MCP query tool.

VS-SDM-014 之后同一 501 行快照夹具（前 500 行 type A、第 501 行 type B、第 10/11 行
明细重复对）经原生 ``query`` 工具与真实 SQL Serve 交付：每个问题向正式 SQL 路径提交
一次整体下推，答出明细重数与 A=500、B=1 的分类计数，不读取模型行集。服务 502、
超时、缺快照与在途撤权都以受控错误终止——无部分交付、无伪空集、无云端替代调用，
校正重试留在同一预算与快照内。传输层（真实 /mcp 端到端）由 1.4 套件覆盖，这里核对
工具层到执行器的完整交付链。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    DETAIL_COLUMNS,
    GROUP_COLUMN,
    QUERY_BEARER,
    SQL_PATH,
    sql_envelope,
)
from vs_sdm_05_harness import (
    AGGREGATE_SQL,
    SNAPSHOT_BASIS,
    RecordingContext,
    ServeBackedClient,
    ServeStack,
    TrustState,
    activated,
    canned_detail,
    fixture_server,
    install_sql_route,
    run_query,
    serving_stack,
    stage_outcomes,
)

pytestmark = pytest.mark.unit

AGGREGATE_QUESTION = "按材料类型统计材料记录数"

DETAIL_SUBMISSION = "SELECT materials_name, copy_cnt, material_necessity FROM S00017H ORDER BY id"
AGGREGATE_SUBMISSION = (
    "SELECT materials_type, COUNT(*) AS material_count FROM S00017H "
    "GROUP BY materials_type ORDER BY material_count DESC NULLS LAST, materials_type"
)
PARTICIPANT = {"code": "S00017H", "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS}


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


def serving_stack_with(tmp_path: Path, **stack_kwargs: Any) -> tuple[Any, ServeStack]:
    """``serving_stack`` with serve levers (budget, snapshot basis) the harness helper does not take."""
    loopback = fixture_server()
    trust = TrustState(tmp_path, loopback.endpoint)
    activated(trust)
    return loopback, ServeStack(trust, loopback, **stack_kwargs)


def submissions(loopback: Any) -> list[dict[str, Any] | None]:
    """The SQL service bodies this stack submitted."""
    return list(loopback.sql_service.requests)


def error_of(result: Any) -> dict[str, Any]:
    """The controlled error envelope the native tool returned."""
    return result.structuredContent["result"]


def respond_aggregate(loopback: Any) -> None:
    """Answer the renamed aggregate plan with the type counts over the whole input."""
    loopback.sql_service.respond_default(
        200,
        sql_envelope(
            (GROUP_COLUMN, "material_count"),
            [{GROUP_COLUMN: "A", "material_count": 500}, {GROUP_COLUMN: "B", "material_count": 1}],
            types={GROUP_COLUMN: "Utf8", "material_count": "Int64"},
        ),
    )


class TestAcceptanceQuestions:
    """明细重数与分类计数各以一次整体下推交付，提交体绑定核准模型与声明快照。"""

    async def test_detail_multiplicity_and_type_counts_each_in_one_submission(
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
            assert len(submissions(loopback)) == 1  # the whole 501-row answer is one submission

            stack.writer.sql = AGGREGATE_SQL
            respond_aggregate(loopback)
            aggregate = await run_query(ctx, AGGREGATE_QUESTION, timeoutMs=5000)
            counts = aggregate.structuredContent["result"]["result"]["resultRows"]
            assert counts == [
                {GROUP_COLUMN: "A", "material_count": 500},
                {GROUP_COLUMN: "B", "material_count": 1},
            ]

            # 两次交付都走 SQL 路由：同一客户端、审计关联号与载荷关联号一致
            assert len(client.payloads) == 2
            for payload, entry in zip(client.payloads, audit, strict=True):
                assert entry["correlation_id"] == payload["requestId"]
            # 每个问题一笔提交：计划按模型编码改名、参与者回显声明快照，且只携带查询凭据
            submitted = submissions(loopback)
            assert [body["statement"] if body else None for body in submitted] == [
                DETAIL_SUBMISSION,
                AGGREGATE_SUBMISSION,
            ]
            for body in submitted:
                assert body is not None
                assert body["participants"] == [PARTICIPANT]
                assert body["maxRows"] == 1001
            reads = loopback.sql_requests()
            assert len(reads) == 2
            for request in reads:
                assert request["path"] == SQL_PATH
                assert request["authorization"] == QUERY_BEARER
            # 零模型行集分页：任何路径都不读行集 GET
            assert loopback.business_requests() == []
        finally:
            loopback.close()

    async def test_the_whole_snapshot_is_read_in_one_submission_within_one_budget(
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
            # 501 行跨过历史每页 500 行的边界，仍是一笔完整下推：同一快照、同一凭据
            submitted = submissions(loopback)
            assert len(submitted) == 1
            assert submitted[0] is not None
            assert submitted[0]["participants"] == [PARTICIPANT]
            assert submitted[0]["statement"] == DETAIL_SUBMISSION
            reads = loopback.sql_requests()
            assert len(reads) == 1 and reads[0]["authorization"] == QUERY_BEARER
            # 两次探针：首次读取前与交付前，各在同一预算内复核一次
            assert [probe.calls for probe in stack.probes] == [2]
            assert loopback.business_requests() == []
        finally:
            loopback.close()


class TestFaultMatrix:
    """单次提交故障终止交付：受控错误而非部分行集，重试不越过预算与快照。"""

    async def test_service_502_delivers_no_partial_result(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        loopback, stack = serving_stack(tmp_path)
        loopback.sql_service.respond_default(502, {"message": "bad gateway"})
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
            assert stage_outcomes(stack) == [("error", "dispatch")]
            # 校正重试再提交一次，每笔都绑定声明快照；零行集读取、零其他引擎
            submitted = submissions(loopback)
            assert submitted
            assert all(body["participants"] == [PARTICIPANT] for body in submitted if body)
            assert loopback.business_requests() == []
        finally:
            loopback.close()

    async def test_a_failed_submission_is_corrected_once_and_only_the_verified_result_is_delivered(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
    ) -> None:
        """首笔 502 由校正重试补发一次；只有第二笔完整核验的结果交付，max_shots=2。"""
        loopback, stack = serving_stack(tmp_path)
        loopback.sql_service.respond(502, {"message": "bad gateway"})  # one-shot; the canned answer follows
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            rows = result.structuredContent["result"]["result"]["resultRows"]
            assert len(rows) == 501
            assert rows[0]["materials_name"] == "材料-0001"
            submitted = submissions(loopback)
            assert len(submitted) == 2
            assert [body["statement"] for body in submitted if body] == [DETAIL_SUBMISSION] * 2
            assert loopback.business_requests() == []
        finally:
            loopback.close()

    async def test_timeout_stops_the_delivery_within_the_caller_budget(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
    ) -> None:
        loopback, stack = serving_stack_with(tmp_path, query_budget_s=1.0)
        loopback.sql_service.on_submit = lambda: time.sleep(1.2)  # the service outruns the deadline
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            started = time.monotonic()
            result = await run_query(ctx)  # the serve's wall-clock budget bounds the wait
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed
            assert client.payloads
            assert submissions(loopback)  # the slow submission happened, nothing delivered
            # 预算耗尽后不再追加提交
            assert len(submissions(loopback)) == 1
            assert time.monotonic() - started < 5.0
            assert loopback.business_requests() == []
        finally:
            loopback.close()

    async def test_missing_snapshot_basis_refuses_with_zero_submissions(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
        audit: list[dict[str, Any]],
    ) -> None:
        """缺快照基准：提交体没有可回显的读取范围，提交前拒绝，零 SQL 提交、零行集读取。"""
        loopback, stack = serving_stack_with(tmp_path, snapshot_basis="")
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "NAMESPACE_UNAVAILABLE"  # the serve's 403 maps to the caller-safe code
            assert "resultRows" not in parsed
            assert client.payloads
            assert audit[-1]["success"] is False
            assert stage_outcomes(stack) == [("error", "dispatch")]
            assert submissions(loopback) == []
            assert loopback.business_requests() == []
        finally:
            loopback.close()

    async def test_version_drift_in_the_echo_refuses_the_whole_result(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reset_dispatch: None,
        no_native_fallback: None,
    ) -> None:
        """参与者回显的快照基准与提交不一致：结果按漂移契约计算，整单失败。"""
        loopback, stack = serving_stack(tmp_path)
        loopback.sql_service.respond_default(
            200,
            sql_envelope(
                DETAIL_COLUMNS,
                canned_detail(501),
                types={"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"},
                participants=[{"code": "S00017H", "publishedVersion": "v3", "snapshot": "batch-other"}],
            ),
        )
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        ctx = RecordingContext()
        try:
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "SERVICE_UNAVAILABLE"
            assert "resultRows" not in parsed
            assert submissions(loopback)  # the drifted answer arrived, never delivered
            assert loopback.business_requests() == []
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
            loopback.sql_service.on_submit = stack.revoke_probes
            result = await run_query(ctx, timeoutMs=5000)
            parsed = error_of(result)
            assert parsed["code"] == "NAMESPACE_UNAVAILABLE"  # the serve's 403 maps to the caller-safe code
            assert "resultRows" not in parsed
            assert submissions(loopback)  # the result arrived, never delivered
            assert loopback.business_requests() == []
            assert stage_outcomes(stack) == [("error", "dispatch")]
            assert audit[-1]["success"] is False
        finally:
            loopback.close()
