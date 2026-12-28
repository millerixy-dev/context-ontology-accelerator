# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-06 — 失败隔离与交付（任务 2.1–2.3）的 serve 级验收。

VS-SDM-014 之后执行是整体 SQL 下推：SQL 服务故障、中途撤权、超时与结果边界
超限整单失败、零部分交付，执行后端随请求关闭；提交体携带每个参与者的绑定
回显；MCP 层联合交付与拒绝映射（NAMESPACE_UNAVAILABLE / SERVICE_UNAVAILABLE）；
停用联邦后单模型平价与多表拒绝；无新增策略或载荷枚举。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    DETAIL_SQL,
    sql_envelope,
)
from vs_sdm_05_harness import (
    SNAPSHOT_BASIS,
    RecordingContext,
    ServeBackedClient,
    StubSqlWriter,
    install_sql_route,
    post_invoke,
    refusal_body,
    run_query,
    serve_body,
    sql_payload,
)
from vs_sdm_06_harness import (
    COMPANION_CODE,
    BackendTracker,
    FederationServeStack,
    FederationTrust,
    JOIN_INNER_SQL,
    JOIN_NO_FK_SQL,
    QueryFixtureServer,
    federation_stack,
    respond_join_inner,
)

from sdm_connector.sql_serve import SqlPayloadError, validate_sql_payload

pytestmark = pytest.mark.unit


def submissions(stack: FederationServeStack) -> list[dict[str, Any] | None]:
    """The SQL service bodies this stack submitted."""
    return list(stack.service.requests)


def federated_stack(tmp_path, sql: str, **kwargs: Any) -> tuple[QueryFixtureServer, FederationServeStack]:
    """An activated federated serve stack with one pinned federated statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


class TestFailureIsolationAndMcp:
    """任务 2.1–2.3：整单失败、后端清理、MCP 层映射与停用回退。"""

    async def test_service_502_fails_the_whole_request(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.service.respond_default(502, {"message": "bad gateway"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert submissions(stack)  # the plan went to the approved service
        assert loopback.business_requests() == []  # and no model rowset page was read
        assert "result" not in body
        loopback.close()

    async def test_mid_submission_revocation_delivers_nothing(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        stack.service.on_submit = stack.revoke_probes  # every submission re-arms the withdrawal
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert submissions(stack)  # the result arrived, never delivered
        assert loopback.business_requests() == []
        assert "result" not in body
        loopback.close()

    async def test_slow_service_times_out(self, tmp_path) -> None:
        """超时：服务拖过截止时间，整单取消且零交付。"""
        import time as _time

        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, query_budget_s=1.0)
        respond_join_inner(stack.service)
        stack.service.on_submit = lambda: _time.sleep(1.2)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert submissions(stack)
        assert "result" not in body
        loopback.close()

    async def test_open_ended_envelope_refuses_the_result_boundary(self, tmp_path) -> None:
        """结果边界：hasMore 携带的行数不是 N+1 证据时整单失败（014 服务结果边界）。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.service.respond_default(
            200,
            sql_envelope(
                ("id", "materials_id", "materials_name"),
                [{"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"}],
                has_more=True,
            ),
        )
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert submissions(stack)
        assert "result" not in body
        loopback.close()

    async def test_backend_failure_closes_the_engine_and_delivers_nothing(self, tmp_path) -> None:
        """临时资源清理：执行失败时创建的后端仍然关闭，零部分交付。"""
        loopback = QueryFixtureServer()
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate()
        tracker = BackendTracker(loopback)
        stack = FederationServeStack(trust, loopback, writer=StubSqlWriter(JOIN_INNER_SQL), backend_factory=tracker)
        stack.service.respond_default(502, {"message": "bad gateway"})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert tracker.engines and tracker.all_closed  # every backend the failure created was closed
        assert "result" not in body
        loopback.close()

    async def test_submission_carries_one_binding_per_participant(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        serve_body(await post_invoke(stack, sql_payload()))
        first = submissions(stack)[0]
        assert first is not None
        assert first["participants"] == [
            {"code": "S00017H", "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS},
            {"code": COMPANION_CODE, "publishedVersion": "v1", "snapshot": SNAPSHOT_BASIS},
        ]
        assert loopback.business_requests() == []
        loopback.close()

    # -- the MCP surface (task 2.2) ------------------------------------------

    @pytest.fixture()
    def reset_dispatch(self) -> Iterator[None]:
        yield
        backend_dispatch.reset_selector()
        backend_extension._STATE = None

    @pytest.fixture()
    def no_native_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse() -> object:
            raise AssertionError("the native default client must never run for a routed SQL request")

        monkeypatch.setattr(server, "_get_cm_client", refuse)

    async def test_mcp_delivers_the_federated_join(
        self, tmp_path, monkeypatch, reset_dispatch: None, no_native_fallback: None
    ) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        respond_join_inner(stack.service)
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        result = await run_query(RecordingContext())
        parsed = result.structuredContent["result"]
        rows = parsed["result"]["resultRows"]
        assert len(rows) == 2 and rows[0]["materials_name"] == "螺栓"
        assert len(client.payloads) == 1
        assert client.payloads[0]["options"]["strategy"] == "nl_to_sql"
        loopback.close()

    async def test_mcp_no_fk_refusal_maps_to_namespace_unavailable(
        self, tmp_path, monkeypatch, reset_dispatch: None, no_native_fallback: None
    ) -> None:
        """空声明不自动产生关联在 MCP 层映射为受控拒绝，零提交、单次载荷。"""
        loopback, stack = federated_stack(tmp_path, JOIN_NO_FK_SQL)
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        result = await run_query(RecordingContext())
        parsed = result.structuredContent["result"]
        assert parsed["code"] == "NAMESPACE_UNAVAILABLE"
        assert len(client.payloads) == 1
        assert stack.service.requests == []
        loopback.close()

    async def test_mcp_service_502_maps_to_service_unavailable(
        self, tmp_path, monkeypatch, reset_dispatch: None, no_native_fallback: None
    ) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.service.respond_default(502, {"message": "bad gateway"})
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        result = await run_query(RecordingContext())
        assert result.structuredContent["result"]["code"] == "SERVICE_UNAVAILABLE"
        loopback.close()

    # -- the closed surface (task 2.3) ---------------------------------------

    async def test_no_new_strategy_or_payload_surface(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, DETAIL_SQL)
        tier = stack.orchestrator._structured_query_tier
        assert [strategy.name for strategy in tier._strategies] == ["nl_to_sql"]
        validate_sql_payload(sql_payload())
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"execute": False}))
        loopback.close()
