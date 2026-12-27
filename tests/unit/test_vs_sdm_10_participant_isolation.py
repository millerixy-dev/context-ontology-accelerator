# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-10 — 参与模型隔离（任务 1.1–1.2）的 serve 级验收。

A 就绪、B 未就绪：仅查 A 的结果与权限在联邦启停两栈完全一致，B 的就绪记录
从未被核验、B 的业务接口零请求；引用 B 的联合计划在两侧业务读取前整体拒绝，
不退化成只执行 A。别名连接、跨库、未知关系、未批准关系与纠错后引入 B 的新
计划都按计划解析重新核验；非法的静态联邦配置仍在启动时拒绝。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from test_vs_sdm_07_integration import (
    SOURCES_TABLE,
    activate_models,
    invoke,
    prepare_replay_env,
    serve_body,
    sql_payload,
)
from vs_sdm_04_harness import DATABASE, NS, QUERY_PATH, SRC, TABLE
from vs_sdm_05_harness import TEST_SUBJECT, StubSqlWriter, post_invoke, refusal_body, stage_outcomes
from vs_sdm_06_harness import (
    COMPANION_CODE,
    COMPANION_QUERY_PATH,
    COMPANION_TABLE,
    JOIN_CROSS_DB_SQL,
    JOIN_INNER_SQL,
    JOIN_NO_FK_SQL,
    JOIN_UNKNOWN_SQL,
    FederationTrust,
    build_companion_entry,
    QueryFixtureServer,
    federation_stack,
)
from vs_sdm_07_harness import (
    NAMED_CODE,
    admit_named_source_in_dynamo,
    build_named_entry,
    named_protocol_doc,
    stub_replay_admission,
    write_named_serve_config,
    write_named_trust_files,
)

pytestmark = pytest.mark.unit

DETAIL_SQL = f"SELECT materials_name, copy_cnt, material_necessity FROM {DATABASE}.{TABLE} ORDER BY id"
UNAUTHORIZED_SQL = f"SELECT materials_name, warehouse_code FROM {DATABASE}.{TABLE} ORDER BY id"
# The join resolved through table aliases: r and m name the two participants.
JOIN_UNQUALIFIED_ON_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON materials_id = materials_id ORDER BY r.id"
)

DETAIL_GRANT = ("id", "materials_id", "materials_name", "copy_cnt", "material_necessity")


def federated_stack(tmp_path: Any, sql: str, **kwargs: Any) -> tuple[Any, Any]:
    """An activated federated serve stack (or a primary-only one) with one pinned statement."""
    return federation_stack(tmp_path, StubSqlWriter(sql), **kwargs)


def no_reads(stack: Any) -> bool:
    return stack.reader.requests == []


def companion_reads(stack: Any) -> list[Any]:
    return [request for request in stack.reader.requests if request[0] == COMPANION_QUERY_PATH]


def verified_codes(trust: FederationTrust) -> list[str]:
    """Wrap the coordinator so every readiness verification is recorded by model code."""
    codes: list[str] = []
    original = trust.coordinator.verify

    def spy(namespace_id: str, source_id: str, code: str) -> dict[str, Any]:
        codes.append(code)
        return original(namespace_id, source_id, code)

    trust.coordinator.verify = spy  # type: ignore[method-assign]
    return codes


class TestUnreadyCompanionIsolation:
    """任务 1.1：B 未就绪不阻断 A，A 的结果与权限在联邦启停两栈一致。"""

    async def test_an_unready_companion_does_not_block_the_primary_single_table(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        codes = verified_codes(stack.trust)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert rows  # A's rows are delivered
        assert QUERY_PATH in {request[0] for request in stack.reader.requests}
        assert companion_reads(stack) == []  # B's business interface saw nothing
        assert COMPANION_CODE not in codes  # B's readiness was never consulted
        loopback.close()

    async def test_the_primary_single_table_matches_the_federation_off_stack(self, tmp_path) -> None:
        loopback_on, stack_on = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        rows_on = serve_body(await post_invoke(stack_on, sql_payload()))["result"]["resultRows"]
        loopback_off, stack_off = federated_stack(tmp_path, DETAIL_SQL, federation=False)
        rows_off = serve_body(await post_invoke(stack_off, sql_payload()))["result"]["resultRows"]
        assert rows_on == rows_off
        assert [column for column in rows_on[0]] == [column for column in rows_off[0]]
        loopback_on.close()
        loopback_off.close()

    async def test_the_primary_permissions_match_the_federation_off_stack(self, tmp_path) -> None:
        """A 的越权列在两栈同样拒绝，且拒绝发生在任何业务读取之前。"""
        loopback_on, stack_on = federated_stack(tmp_path, UNAUTHORIZED_SQL, companion=False)
        body_on = refusal_body(await post_invoke(stack_on, sql_payload()))
        loopback_off, stack_off = federated_stack(tmp_path, UNAUTHORIZED_SQL, federation=False)
        body_off = refusal_body(await post_invoke(stack_off, sql_payload()))
        assert {key: value for key, value in body_on.items() if key != "requestId"} == {
            key: value for key, value in body_off.items() if key != "requestId"
        }
        assert body_on["statusCode"] == 403
        assert no_reads(stack_on) and no_reads(stack_off)
        loopback_on.close()
        loopback_off.close()

    async def test_an_unready_companion_needs_no_scope_evidence_at_entry(self, tmp_path) -> None:
        """入口不再为 B 解析范围证据：撤销调用方对 B 的全部授权，A 仍可交付。"""
        loopback, stack = federated_stack(tmp_path, DETAIL_SQL, companion=False)
        del stack.subject_grants[(TEST_SUBJECT, NS, COMPANION_CODE)]
        del stack.credential_scopes[(NS, COMPANION_CODE)]
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert body["result"]["resultRows"]
        assert companion_reads(stack) == []
        loopback.close()


class TestPlanParticipantResolution:
    """任务 1.1–1.2：引用 B 的计划在两侧业务读取前拒绝，不退化成只执行 A。"""

    async def test_a_join_naming_an_unready_companion_refuses_before_both_reads(self, tmp_path) -> None:
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL, companion=False)
        codes = verified_codes(stack.trust)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert no_reads(stack)  # neither A nor B was read
        assert stack.session_factory.sessions == []
        assert COMPANION_CODE in codes  # the plan resolved B on demand and caught its state
        loopback.close()

    async def test_an_alias_resolved_join_is_refused_the_same_way(self, tmp_path) -> None:
        """别名连接：解析后的参与集合仍包含 B，B 未就绪时整体拒绝。"""
        loopback, stack = federated_stack(tmp_path, JOIN_INNER_SQL.replace("JOIN", "INNER JOIN"), companion=False)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == 502
        assert no_reads(stack)
        loopback.close()

    @pytest.mark.parametrize(
        ("sql", "reason"),
        [
            pytest.param(JOIN_CROSS_DB_SQL, 403, id="cross-database relation"),
            pytest.param(JOIN_UNKNOWN_SQL, 403, id="unknown relation"),
            pytest.param(JOIN_NO_FK_SQL, 403, id="relation without approved evidence"),
            pytest.param(JOIN_UNQUALIFIED_ON_SQL, 403, id="unqualified join columns"),
        ],
    )
    async def test_the_admission_matrix_refuses_before_reads(self, tmp_path, sql: str, reason: int) -> None:
        """计划准入矩阵：跨库、未知关系、无批准关系与未限定连接列均零读取拒绝。"""
        loopback, stack = federated_stack(tmp_path, sql)
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] == reason
        assert no_reads(stack)
        assert stack.session_factory.sessions == []
        loopback.close()

    async def test_the_same_matrix_refuses_when_the_companion_is_unready(self, tmp_path) -> None:
        """B 未就绪时，矩阵中引用 B 的计划仍整体拒绝，且不读取 A。"""
        for sql in (JOIN_INNER_SQL, JOIN_CROSS_DB_SQL, JOIN_UNKNOWN_SQL, JOIN_NO_FK_SQL):
            loopback, stack = federated_stack(tmp_path, sql, companion=False)
            body = refusal_body(await post_invoke(stack, sql_payload()))
            assert body["statusCode"] in (403, 502), sql
            assert no_reads(stack), sql
            loopback.close()

    async def test_a_corrected_plan_introducing_the_companion_is_reverified(self, tmp_path) -> None:
        """纠错引入 B 的新计划按计划重新核验：首计划只读 A，纠错计划引用失效的 B 时整体拒绝。"""
        loopback, stack = federated_stack(tmp_path, UNAUTHORIZED_SQL)  # the first shot is refused (no reads)
        stack.trust.records.remove(NS, SRC, COMPANION_CODE)

        async def correct(question: str, ddl_context: str = "", **kwargs: Any) -> tuple[str, float]:
            return JOIN_INNER_SQL, 0.9

        stack.writer.correct = correct  # type: ignore[method-assign]
        body = refusal_body(await post_invoke(stack, sql_payload()))
        assert body["statusCode"] in (403, 502)
        assert no_reads(stack)  # the corrected plan never reached either business read
        loopback.close()


class TestStartupConfiguration:
    """任务 1.1：静态配置错误仍在启动时拒绝。"""

    def test_a_companion_without_a_discovered_contract_refuses_at_startup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime

        prepare_replay_env(monkeypatch)
        server = QueryFixtureServer()
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(
                tmp_path, server.endpoint, entry, approved=DETAIL_GRANT, companion_entry=build_companion_entry()
            )
            config_path = write_named_serve_config(
                tmp_path,
                paths,
                execution_backend="datafusion",
                federation_models=("S00000Z",),
                scope_columns={NAMED_CODE: DETAIL_GRANT},
            )
            args = build_parser().parse_args(["--config", str(config_path)])
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                with pytest.raises(SqlServeConfigError, match="S00000Z"):
                    build_sql_serve_runtime(args)
        finally:
            server.close()


class TestRealFactoryReplay:
    """任务 1.1：经真实启动工厂装配的服务在 B 未就绪时仍交付 A，联合计划整体拒绝。"""

    async def test_the_factory_serves_the_primary_and_refuses_the_join(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
        from test_vs_sdm_07_integration import write_federated_files
        from vs_sdm_05_harness import DETAIL_SQL as FACTORY_DETAIL_SQL
        from vs_sdm_05_harness import SNAPSHOT_BASIS
        from vs_sdm_06_harness import COMPANION_CHECKSUM, COMPANION_VERSION, build_companion_rowset, companion_protocol
        from vs_sdm_07_harness import ContractRecordingServer, NAMED_QUERY_PATH, NAMED_VIEW_ID

        server = ContractRecordingServer(
            row_count=2,
            route_console_for={NAMED_VIEW_ID: named_protocol_doc(), COMPANION_CODE: companion_protocol()},
            query_specs={
                COMPANION_QUERY_PATH: {
                    "rows": build_companion_rowset(),
                    "sort": "id:asc",
                    "batch": SNAPSHOT_BASIS,
                    "version": COMPANION_VERSION,
                    "checksum": COMPANION_CHECKSUM,
                    "max_page_size": 500,
                }
            },
        )
        try:
            config_path, paths = write_federated_files(server, tmp_path)
            args = build_parser().parse_args(["--config", str(config_path), "--port", "8903"])
            prepare_replay_env(monkeypatch)
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                # Only the primary is activated: the companion's readiness record never exists.
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
                assert [model.code for model in strategy._federation.companions] == [COMPANION_CODE]
                strategy._sql_generator = StubSqlWriter(FACTORY_DETAIL_SQL)
                body = serve_body(await invoke(app, sql_payload()))
                assert body["result"]["resultRows"]
                assert server.business_requests(NAMED_QUERY_PATH)
                assert server.business_requests(COMPANION_QUERY_PATH) == []
                strategy._sql_generator = StubSqlWriter(JOIN_INNER_SQL)
                refused = await invoke(app, sql_payload())
                assert "result" not in refused.json()
                assert len(server.business_requests(NAMED_QUERY_PATH)) == 1  # the join read nothing further
                assert server.business_requests(COMPANION_QUERY_PATH) == []
        finally:
            server.close()
