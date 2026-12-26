# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-06 — 失败隔离与交付（任务 2.1–2.3）的 serve 级验收。

第二侧 502、中途撤权、超时、容量超限与引擎失败的全局取消、临时资源清理和零
部分交付；逐表一次注册与声明列结构；MCP 层两个获准模型的联合交付与拒绝映射
（NAMESPACE_UNAVAILABLE / SERVICE_UNAVAILABLE）；停用联邦后单模型平价与多表
拒绝；无新增策略或载荷枚举。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from coa_mcp import backend_dispatch, backend_extension, server

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import QUERY_PATH, TABLE
from vs_sdm_05_harness import (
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
    COMPANION_QUERY_PATH,
    COMPANION_TABLE,
    FederationServeStack,
    JOIN_INNER_SQL,
    JOIN_NO_FK_SQL,
    QueryFixtureServer,
    RecordingSessionFactory,
    federation_stack,
)

from sdm_connector.query_executor import SdmExecutionFailed
from sdm_connector.sql_serve import SqlPayloadError, validate_sql_payload

pytestmark = pytest.mark.unit

# The single-table statement every federation-off replay uses.
DETAIL_SQL = "SELECT materials_name, copy_cnt, material_necessity FROM sdm_gz.item_material_requirement ORDER BY id"


def no_reads(stack: FederationServeStack) -> bool:
    """Whether the stub page reader saw no request on either model's query path."""
    return stack.reader.requests == []


def path_reads(stack: FederationServeStack, path: str) -> list[tuple[str, int, str, str]]:
    """The recorded page requests for one model's query path."""
    return [request for request in stack.reader.requests if request[0] == path]


def federated_stack(tmp_path, sql: str, **kwargs: Any) -> tuple[QueryFixtureServer, FederationServeStack]:
    """An activated federated serve stack with one pinned federated statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


class TestFailureIsolationAndMcp:
    """任务 2.1–2.3：全局取消、资源清理、MCP 层映射与停用回退。"""

    async def test_companion_mid_read_502_cancels_globally(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, fail_on={COMPANION_QUERY_PATH: 1})
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert path_reads(stack, QUERY_PATH)  # the primary was read first
        assert path_reads(stack, COMPANION_QUERY_PATH)[0][1] == 1
        assert stack.session_factory.sessions == []  # no session was ever opened
        loopback.close()

    async def test_mid_read_revocation_delivers_nothing(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        stack.reader.on_page_served = lambda path, page: stack.revoke_probes()
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert stack.reader.requests != []  # pages were read, never delivered
        assert stack.session_factory.sessions == []
        loopback.close()

    async def test_slow_companion_read_times_out(self, tmp_path) -> None:
        """超时：伴生读取拖过截止时间，全局取消且零交付。"""
        loopback, stack = federated_stack(
            tmp_path, JOIN_INNER_SQL, slow_on={COMPANION_QUERY_PATH: 1.2}, query_budget_s=1.0
        )
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert path_reads(stack, QUERY_PATH)
        assert "result" not in body
        loopback.close()

    async def test_full_row_ceiling_refuses_the_shared_budget(self, tmp_path) -> None:
        """容量超限共享预算：两表累计 4 行超过 2 行上限，整请求取消。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, max_full_rows=2)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert path_reads(stack, QUERY_PATH) and path_reads(stack, COMPANION_QUERY_PATH)
        assert stack.session_factory.sessions == []
        loopback.close()

    async def test_engine_failure_closes_the_session_and_delivers_nothing(self, tmp_path) -> None:
        """临时资源清理：引擎失败时注册过的会话仍然关闭，零部分交付。"""
        loopback, stack = federated_stack(
            tmp_path,
            JOIN_INNER_SQL,
            session_factory=RecordingSessionFactory(execute_raises=SdmExecutionFailed("engine", "engine exploded")),
        )
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert stack.session_factory.sessions != []
        assert all(session.closed for session in stack.session_factory.sessions)
        assert [relation for relation, _, _ in stack.session_factory.sessions[0].registered] == [
            TABLE,
            COMPANION_TABLE,
        ]
        assert "result" not in body
        loopback.close()

    async def test_registers_each_relation_once_with_declared_schema(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL)
        serve_body(await post_invoke(stack, sql_payload()))
        registered = stack.session_factory.sessions[0].registered
        assert [relation for relation, _, _ in registered] == [TABLE, COMPANION_TABLE]  # exactly once each
        schemas = {relation: dict(columns) for relation, columns, _ in registered}
        # Each relation registers the columns its credential scope returned, in published order.
        assert list(schemas[TABLE]) == [
            "id",
            "materials_id",
            "materials_name",
            "materials_type",
            "material_necessity",
            "copy_cnt",
        ]
        assert list(schemas[COMPANION_TABLE]) == ["id", "materials_id", "materials_name"]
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
        """空声明不自动产生关联在 MCP 层映射为受控拒绝，零读取、单次载荷。"""
        loopback, stack = federated_stack(tmp_path, JOIN_NO_FK_SQL)
        client = ServeBackedClient(stack)
        install_sql_route(monkeypatch, tmp_path, client)
        result = await run_query(RecordingContext())
        parsed = result.structuredContent["result"]
        assert parsed["code"] == "NAMESPACE_UNAVAILABLE"
        assert len(client.payloads) == 1
        assert no_reads(stack)
        loopback.close()

    async def test_mcp_mid_read_502_maps_to_service_unavailable(
        self, tmp_path, monkeypatch, reset_dispatch: None, no_native_fallback: None
    ) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, fail_on={COMPANION_QUERY_PATH: 1})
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
