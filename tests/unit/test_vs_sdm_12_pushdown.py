# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-12 — 任务 1-3：受信模型 SQL 整体下推（EP12）。

任务 1.1-1.2：SdmSqlClient 按批准引用提交整条计划，凭据每请求解析、重定向拒绝、
错误脱敏；SdmSqlCompiler 渲染实证的 PG 方言子集，提交前把批准关系重命名为逐模型
code 并以回改名比对证明等价，非只读 AST 与未批准关系拒绝。
任务 2.1-2.2：注入 SdmPushdownEngine —— 501 行授权快照上 COUNT、分组、嵌套聚合与
获准 INNER/LEFT JOIN 一次 SQL、零明细分页；空集带类型、缺列、错版回显、类型与行宽
漂移、用户 LIMIT、N 与 N+1 边界及服务上限歧义。
任务 3.1-3.2：401/403/502/函数不支持/撤权/超时全部终止 —— 无换路、无换凭据、
资源释放一次、错误不含 SQL 或业务值。VS-SDM-014 之后不存在"关闭下推走分页"的
路径：旧配置在加载处拒绝并指向迁移说明，缺少 backend_factory 的策略不能执行。
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    CODE,
    DATABASE,
    DETAIL_SQL,
    NS,
    QUERY_BEARER,
    QUERY_PATH,
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    SQL_PATH,
    TABLE,
    QueryFixtureServer,
    RequestBudget,
    SqlFixtureService,
    build_binding,
    build_manifest_entry,
    make_context,
    make_executor,
    make_sql_client,
    sql_envelope,
)
from vs_sdm_05_harness import (
    SNAPSHOT_BASIS,
    ServeStack,
    StubSqlWriter,
    TrustState,
    activated,
    fixture_server,
    post_invoke,
    serve_body,
    sql_payload,
)
from vs_sdm_06_harness import (
    COMPANION_CODE,
    COMPANION_TABLE,
    FederationServeStack,
    FederationTrust,
    join_participants,
)
from sdm_connector.credentials import CredentialResolutionError
from sdm_connector.execution_backend import LogicalPlan
from sdm_connector.query_executor import (
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    SingleModelPolicy,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine, SdmSqlClient, SdmSqlCompiler
from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

pytestmark = pytest.mark.unit

PRIMARY_TABLE = TABLE
PRIMARY_VERSION = "v3"
COUNT_SQL = f"SELECT COUNT(materials_name) AS row_cnt FROM {DATABASE}.{TABLE}"
NESTED_SQL = (
    f"SELECT materials_type, COUNT(*) AS material_count, SUM(copy_cnt) AS copy_total FROM {DATABASE}.{TABLE} "
    "GROUP BY materials_type ORDER BY material_count DESC, materials_type"
)
LIMITED_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} ORDER BY id LIMIT 10"
DESC_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} ORDER BY copy_cnt DESC"

PRIMARY_BINDING = {"code": CODE, "publishedVersion": PRIMARY_VERSION, "snapshot": SNAPSHOT_BASIS}


def make_pushdown_client(server: QueryFixtureServer, *, mode: str = "bearer") -> SdmSqlClient:
    """A real client over the loopback origin with the harness credential env."""
    return make_sql_client(server, kind=mode)


class CountingPushdown(SdmPushdownEngine):
    """The real engine plus a release counter the lifecycle assertions read."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


def rowset_reads(server: QueryFixtureServer) -> list[dict[str, Any]]:
    """Every recorded GET that addressed a model rowset path (primary or companion)."""
    return [
        request
        for request in server.served_paths()
        if "method" not in request and request["path"].startswith("/api/v1/semantic/")
    ]


class TestSqlClientSubmission:
    """任务 1.1 — SdmSqlClient 按批准引用提交、身份、重定向拒绝与错误脱敏。"""

    def test_a_submission_posts_the_whole_plan_with_bindings(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 501}], types={"row_cnt": "Int64"}))
        service.attach(server)
        client = make_pushdown_client(server)
        try:
            payload = client.submit(
                f"SELECT COUNT(*) FROM {CODE}",
                (PRIMARY_BINDING,),
                max_rows=501,
                timeout=5.0,
            )
        finally:
            server.close()
        assert payload["rows"] == [{"row_cnt": 501}]
        assert len(service.requests) == 1  # exactly one whole-plan submission
        body = service.requests[0]
        assert body is not None
        assert body["statement"] == f"SELECT COUNT(*) FROM {CODE}"
        assert body["maxRows"] == 501
        assert body["participants"] == [PRIMARY_BINDING]
        assert server.served_paths()[0]["path"] == SQL_PATH  # the formal SQL path, never the rowset
        assert server.served_paths()[0]["authorization"] == QUERY_BEARER

    def test_an_api_key_submission_sends_the_key_header_only(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 1}]))
        service.attach(server)
        client = make_pushdown_client(server, mode="api_key")
        try:
            payload = client.submit("SELECT 1", (), max_rows=10, timeout=5.0)
        finally:
            server.close()
        assert payload["rows"] == [{"row_cnt": 1}]
        record = server.served_paths()[0]
        assert record["x_api_key"] == QUERY_VALUE
        assert record["authorization"] == ""  # an API key never rides the bearer field

    @pytest.mark.parametrize("status", (401, 403, 502))
    def test_http_rejections_terminate_with_sanitized_reasons(self, status: int) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(status, {"message": "denied"})
        service.attach(server)
        client = make_pushdown_client(server)
        statement = f"SELECT COUNT(*) FROM {CODE}"
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                client.submit(statement, (), max_rows=10, timeout=5.0)
        finally:
            server.close()
        assert failed.value.reason == ("sql-service-refused" if status in (401, 403) else "sql-service-unavailable")
        assert statement not in failed.value.message  # no SQL text in the failure detail
        assert "denied" not in failed.value.message  # no service body text either
        assert len(service.requests) == 1  # one attempt; no retry over the rowset or a second identity

    def test_a_redirect_is_refused_and_the_credential_stays_home(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(302, {"message": "moved", "location": "http://elsewhere/v1/sql"})
        service.attach(server)
        client = make_pushdown_client(server)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                client.submit("SELECT 1", (), max_rows=10, timeout=5.0)
        finally:
            server.close()
        assert failed.value.reason == "sql-service-unavailable"
        assert len(service.requests) == 1  # one attempt; the redirect was never followed
        assert [request["path"] for request in server.served_paths()] == [SQL_PATH]

    def test_an_unresolvable_credential_refuses_before_any_request(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.attach(server)

        class MissingProvider:
            kind = "bearer"

            def resolve(self) -> str:
                raise CredentialResolutionError("the ref resolves to nothing")

        client = SdmSqlClient(server.endpoint, SQL_PATH, credential_provider=MissingProvider())  # type: ignore[arg-type]
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                client.submit("SELECT 1", (), max_rows=10, timeout=5.0)
        finally:
            server.close()
        assert failed.value.reason == "query-credential-unavailable"
        assert service.requests == []  # nothing was sent without a credential
        assert server.served_paths() == []

    def test_a_slow_service_is_cut_by_the_submission_timeout(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.on_submit = lambda: time.sleep(1.0)
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 1}]))
        service.attach(server)
        client = make_pushdown_client(server)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                client.submit("SELECT 1", (), max_rows=10, timeout=0.2)
        finally:
            server.close()
        assert failed.value.reason == "sql-service-unavailable"


class TestTargetCompiler:
    """任务 1.2 — 目标渲染、只读限定与提交前关系重命名的等价证明。

    The approval chain freezes plans over bare logical relations — the two-part
    physical name never reaches a LogicalPlan — so these plans carry bare names.
    """

    def _plan(self, statement: str) -> LogicalPlan:
        return LogicalPlan(
            normalized_statement=statement,
            params=(),
            column_map={PRIMARY_TABLE: frozenset({"id", "materials_name", "copy_cnt"})},
            policy_digest="digest",
        )

    def test_the_target_renders_the_proven_pg_subset(self) -> None:
        compiler = SdmSqlCompiler()
        plan = self._plan(f"SELECT materials_name, copy_cnt, material_necessity FROM {PRIMARY_TABLE} ORDER BY id")
        target = compiler.prepare(plan)
        assert target.dialect == "postgres"
        assert PRIMARY_TABLE in target.statement  # the verified target still names approved relations
        assert DATABASE not in target.statement  # no physical catalog is ever addressed
        assert target.statement.endswith("ORDER BY id")  # the approved ascending total order stays untouched

    def test_a_descending_order_is_rendered_nulls_last_in_the_pg_dialect(self) -> None:
        compiler = SdmSqlCompiler()
        target = compiler.prepare(self._plan(DESC_SQL))
        assert target.statement.endswith("ORDER BY copy_cnt DESC NULLS LAST")  # the PG dialect's explicit NULL order

    @pytest.mark.parametrize(
        "statement",
        (
            f"SELECT 1; DROP TABLE {PRIMARY_TABLE}",  # multi-statement Block
            f"INSERT INTO {PRIMARY_TABLE} VALUES (1)",
            f"UPDATE {PRIMARY_TABLE} SET materials_name = 'x'",
            f"DELETE FROM {PRIMARY_TABLE}",
            f"CREATE TABLE copy AS SELECT * FROM {PRIMARY_TABLE}",
            "SET search_path = public",
            "VACUUM",
            f"GRANT SELECT ON {PRIMARY_TABLE} TO reader",
        ),
    )
    def test_only_a_top_level_read_only_select_is_pushed_down(self, statement: str) -> None:
        compiler = SdmSqlCompiler()
        with pytest.raises(SdmExecutionRefused) as refused:
            compiler.prepare(self._plan(statement))
        assert refused.value.reason == "backend-plan-unreadable"

    def test_the_submission_renames_relations_to_approved_codes(self) -> None:
        compiler = SdmSqlCompiler()
        plan = self._plan(f"SELECT materials_name, copy_cnt, material_necessity FROM {PRIMARY_TABLE} ORDER BY id")
        target = compiler.prepare(plan)
        specs = [
            type("Spec", (), {"relation": PRIMARY_TABLE, "model_code": CODE})(),  # type: ignore[list-item]
        ]
        submission = compiler.render_submission(target, specs)  # type: ignore[arg-type]
        assert f"FROM {CODE} " in submission or submission.rstrip().endswith(CODE)
        assert PRIMARY_TABLE not in submission  # the service only ever sees published codes
        assert DATABASE not in submission

    def test_a_join_submission_renames_every_participant(self) -> None:
        compiler = SdmSqlCompiler()
        join_sql = f"SELECT a.id FROM {PRIMARY_TABLE} a JOIN {COMPANION_TABLE} b ON a.id = b.id"
        plan = LogicalPlan(
            normalized_statement=join_sql,
            params=(),
            column_map={PRIMARY_TABLE: frozenset({"id"}), COMPANION_TABLE: frozenset({"id"})},
            policy_digest="digest",
        )
        target = compiler.prepare(plan)
        specs = [
            type("Spec", (), {"relation": PRIMARY_TABLE, "model_code": CODE})(),  # type: ignore[list-item]
            type("Spec", (), {"relation": COMPANION_TABLE, "model_code": COMPANION_CODE})(),  # type: ignore[list-item]
        ]
        submission = compiler.render_submission(target, specs)  # type: ignore[arg-type]
        assert CODE in submission and COMPANION_CODE in submission
        assert PRIMARY_TABLE not in submission and COMPANION_TABLE not in submission

    def test_an_unmapped_relation_refuses_before_any_submission(self) -> None:
        compiler = SdmSqlCompiler()
        target = compiler.prepare(self._plan(DETAIL_SQL))
        with pytest.raises(SdmExecutionRefused) as refused:
            compiler.render_submission(target, ())  # type: ignore[arg-type]
        assert refused.value.reason == "backend-target-invalid"


class TestPushdownDelivery:
    """任务 2.1 — 一次 SQL、零明细分页、零自托管会话。"""

    async def test_count_over_501_rows_arrives_in_one_sql_request(self, tmp_path: Any) -> None:
        server = fixture_server(rows=501)
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 501}], types={"row_cnt": "Int64"}))
        service.attach(server)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(COUNT_SQL))
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert body["result"]["resultRows"] == [{"row_cnt": 501}]
        assert server.business_requests() == []  # zero page reads: the service computed the whole input
        assert rowset_reads(server) == []
        assert [request["path"] for request in server.sql_requests()] == [SQL_PATH]  # exactly one SQL submission
        assert len(service.requests) == 1
        submitted = service.requests[0]
        assert submitted is not None
        assert submitted["statement"] == f"SELECT COUNT(materials_name) AS row_cnt FROM {CODE}"  # bare code, no catalog
        assert submitted["maxRows"] == 10001  # the serve's 10000-row ceiling plus one: the N+1 evidence

    async def test_grouping_and_nested_aggregates_stay_one_submission(self, tmp_path: Any) -> None:
        server = fixture_server(rows=501)
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_type", "material_count", "copy_total"),
                [
                    {"materials_type": "A", "material_count": 500, "copy_total": 1000},
                    {"materials_type": "B", "material_count": 1, "copy_total": 2},
                ],
                types={"materials_type": "Utf8", "material_count": "Int64", "copy_total": "Int64"},
            ),
        )
        service.attach(server)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(NESTED_SQL))
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert [row["material_count"] for row in body["result"]["resultRows"]] == [500, 1]
        assert server.business_requests() == []
        assert len(service.requests) == 1

    async def test_an_approved_join_arrives_in_one_submission_with_both_bindings(self, tmp_path: Any) -> None:
        loopback = QueryFixtureServer()
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate()
        stack = FederationServeStack(
            trust,
            loopback,
            writer=StubSqlWriter(
                f"SELECT r.id FROM {DATABASE}.{PRIMARY_TABLE} r "
                f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.id"
            ),
        )
        service = stack.service
        service.respond_default(200, sql_envelope(("id",), [{"id": 1}, {"id": 2}], participants=join_participants()))
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            loopback.close()
        assert len(body["result"]["resultRows"]) == 2
        assert rowset_reads(loopback) == []  # zero participant page reads
        assert len(service.requests) == 1
        submitted = service.requests[0]
        assert submitted is not None
        assert {entry["code"] for entry in submitted["participants"]} == {CODE, COMPANION_CODE}
        assert CODE in submitted["statement"] and COMPANION_CODE in submitted["statement"]
        assert PRIMARY_TABLE not in submitted["statement"] and COMPANION_TABLE not in submitted["statement"]


class TestResultEnvelope:
    """任务 2.2 — 空集、缺列、错版、类型与行宽漂移、用户 LIMIT、N 与 N+1 边界。"""

    async def _execute(
        self,
        server: QueryFixtureServer,
        *,
        max_rows: int = 1000,
        statement: str = DETAIL_SQL,
    ) -> Any:
        executor = make_executor(server, make_context(server.endpoint))
        try:
            return await executor.execute(statement, namespace=NS, data_source_id=SRC, max_rows=max_rows)
        finally:
            server.close()

    async def test_an_empty_set_still_carries_the_declared_types(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name", "copy_cnt", "material_necessity"),
                [],
                types={"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"},
            ),
        )
        service.attach(server)
        result = await self._execute(server)
        assert result.row_count == 0
        assert result.truncated is False
        assert result.column_types == {"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"}
        assert len(service.requests) == 1  # the empty answer still cost one submission

    async def test_a_missing_column_type_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("materials_name", "copy_cnt"), [], types={"materials_name": "Utf8"}))
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "sql-result-types"

    async def test_unusable_or_duplicate_columns_refuse_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        # the same column twice is no ordered projection — the envelope is refused
        # before any row is read, whatever the rows carry
        service.respond_default(200, sql_envelope(("materials_name", "materials_name"), []))
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "sql-result-columns"
        assert len(service.requests) == 1  # one submission, then the whole result was dropped

    async def test_columns_outside_or_reordered_against_the_plan_refuse_the_whole_result(self) -> None:
        """列与声明不一致：缺列、多列或重排的结果整单丢弃（014 真实响应与声明不一致）。"""
        for columns in (
            ("copy_cnt", "materials_name", "material_necessity"),
            ("materials_name", "copy_cnt"),
            ("materials_name", "copy_cnt", "material_necessity", "id"),
        ):
            server = QueryFixtureServer()
            service = SqlFixtureService()
            service.respond_default(200, sql_envelope(columns, [{column: None for column in columns}]))
            service.attach(server)
            with pytest.raises(SdmExecutionFailed) as failed:
                await self._execute(server)
            assert failed.value.reason == "sql-result-columns"
            assert len(service.requests) == 1
            assert server.business_requests() == []

    async def test_a_row_width_drift_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("materials_name", "copy_cnt"), [{"materials_name": "材料-0001"}]))
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "sql-result-rows"

    async def test_a_drifted_participant_echo_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name",),
                [{"materials_name": "材料-0001"}],
                participants=[{"code": CODE, "publishedVersion": "v2", "snapshot": SNAPSHOT_BASIS}],
            ),
        )
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "version-drift"

    async def test_a_missing_participant_echo_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        payload = sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}])
        del payload["participants"]
        service.respond_default(200, payload)
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "sql-result-echo"

    async def test_a_missing_end_flag_refuses_instead_of_guessing(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        payload = sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}])
        del payload["hasMore"]
        service.respond_default(200, payload)
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server)
        assert failed.value.reason == "sql-result-end"

    async def test_a_user_limit_is_kept_and_never_counts_as_truncation(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(("materials_name",), [{"materials_name": f"材料-{n:04d}"} for n in range(1, 11)]),
        )
        service.attach(server)
        result = await self._execute(server, statement=LIMITED_SQL)
        assert result.row_count == 10
        assert result.truncated is False
        submitted = service.requests[0]
        assert submitted is not None
        assert submitted["statement"].endswith("LIMIT 10")  # the statement's own LIMIT stayed

    async def test_the_n_plus_one_boundary_marks_truncation(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name", "copy_cnt", "material_necessity"),
                [{"materials_name": f"材料-{n:04d}", "copy_cnt": 2, "material_necessity": True} for n in range(1, 502)],
                has_more=True,
            ),
        )
        service.attach(server)
        result = await self._execute(server, max_rows=500)
        assert result.row_count == 500  # capped to the final ceiling
        assert result.truncated is True  # the N+1st row proved there was more
        submitted = service.requests[0]
        assert submitted is not None
        assert submitted["maxRows"] == 501  # the ceiling rode as plan.max_rows + 1

    async def test_more_rows_than_the_ceiling_without_an_end_flag_refuses(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name",),
                [{"materials_name": f"材料-{n:04d}"} for n in range(1, 5)],  # four rows against a ceiling of three
                has_more=False,  # claims completeness yet exceeds the requested ceiling
            ),
        )
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server, max_rows=2)
        assert failed.value.reason == "sql-result-end"

    async def test_an_ambiguous_service_cap_refuses_instead_of_guessing(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name",),
                [{"materials_name": f"材料-{n:04d}"} for n in range(1, 4)],
                has_more=True,  # more rows exist, but fewer than the requested ceiling arrived
            ),
        )
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server, max_rows=500)
        assert failed.value.reason == "sql-result-end"

    async def test_internal_fields_are_dropped_never_forwarded(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name", "copy_cnt", "material_necessity"),
                [{"materials_name": "材料-0001", "copy_cnt": 1, "material_necessity": True}],
                resolved_sql="SELECT secret_physical_column FROM internal_physical_table",
            ),
        )
        service.attach(server)
        result = await self._execute(server)
        assert result.row_count == 1
        assert "secret_physical_column" not in str(result.rows)
        assert result.sql == result.sql and "internal_physical_table" not in result.sql


class TestTermination:
    """任务 3.1 — 401/403/502/撤权/超时全部终止，无换路、无换凭据、资源释放一次。"""

    async def _terminated(
        self,
        server: QueryFixtureServer,
        *,
        engine: CountingPushdown | None = None,
        max_rows: int = 1000,
    ) -> SdmExecutionFailed:
        engine = engine or CountingPushdown(client=make_pushdown_client(server))
        executor = make_executor(server, make_context(server.endpoint), backend_factory=lambda: engine)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=max_rows)
        finally:
            server.close()
        return failed.value

    @pytest.mark.parametrize("status", (401, 403, 502))
    async def test_service_rejections_terminate_without_a_route_switch(self, status: int) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(status, {"message": "denied"})
        service.attach(server)
        engine = CountingPushdown(client=make_pushdown_client(server))
        failure = await self._terminated(server, engine=engine)
        assert failure.reason == ("sql-service-refused" if status in (401, 403) else "sql-service-unavailable")
        assert server.business_requests() == []  # never fell back to the paged detail path
        assert len(service.requests) == 1  # one submission; the failure is final
        assert engine.closed == 1  # the execution's resources released exactly once

    async def test_a_failing_service_response_leaks_no_business_values(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(502, {"message": "bad gateway"})
        service.attach(server)
        failure = await self._terminated(server)
        assert DETAIL_SQL not in failure.message
        assert "材料" not in failure.message
        assert QUERY_VALUE not in failure.message

    async def test_a_withdrawn_probe_terminates_before_any_submission(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]))
        service.attach(server)

        def withdrawn() -> None:
            raise PermissionError("grant withdrawn")

        engine = CountingPushdown(client=make_pushdown_client(server))
        executor = make_executor(server, make_context(server.endpoint, probe=withdrawn), backend_factory=lambda: engine)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason == "revoked"
        assert service.requests == []  # the probe gates before the SQL submission
        assert engine.closed == 1

    async def test_a_probe_withdrawn_after_the_submission_delivers_nothing(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        probe_calls: list[int] = []

        def withdraw_on_second_call() -> None:
            probe_calls.append(1)
            if len(probe_calls) >= 2:  # the pre-delivery probe, after the SQL submission
                raise PermissionError("grant withdrawn")

        service.respond_default(
            200,
            sql_envelope(
                ("materials_name", "copy_cnt", "material_necessity"),
                [{"materials_name": "材料-0001", "copy_cnt": 1, "material_necessity": True}],
            ),
        )
        service.attach(server)
        engine = CountingPushdown(client=make_pushdown_client(server))
        executor = make_executor(
            server, make_context(server.endpoint, probe=withdraw_on_second_call), backend_factory=lambda: engine
        )
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason == "revoked"
        assert len(service.requests) == 1  # the submission happened; its result was never delivered
        assert engine.closed == 1
        assert "材料" not in failed.value.message

    async def test_a_deadline_exhausted_by_the_service_terminates_the_request(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.on_submit = lambda: time.sleep(1.5)
        service.respond_default(200, sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]))
        service.attach(server)
        context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=0.4))
        executor = make_executor(server, context)
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason in ("timeout", "sql-service-unavailable")
        assert server.business_requests() == []
        assert len(service.requests) == 1  # one submission, bounded by the remaining deadline

    async def test_every_attempt_resolves_the_same_credential_reference(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(403, {"message": "denied"})
        service.attach(server)
        resolved: list[str] = []

        class RecordingProvider:
            kind = "bearer"

            def resolve(self) -> str:
                resolved.append(QUERY_REF)
                return QUERY_BEARER

        engine = SdmPushdownEngine(
            client=SdmSqlClient(server.endpoint, SQL_PATH, credential_provider=RecordingProvider())  # type: ignore[arg-type]
        )
        executor = make_executor(server, make_context(server.endpoint), backend_factory=lambda: engine)
        try:
            with pytest.raises(SdmExecutionFailed):
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert resolved and set(resolved) == {QUERY_REF}  # one reference, never an alternative identity

    async def test_an_unsupported_function_terminates_before_any_submission(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("digest",), [{"digest": "x"}]))
        service.attach(server)
        engine = CountingPushdown(client=make_pushdown_client(server))
        executor = make_executor(server, make_context(server.endpoint), backend_factory=lambda: engine)
        unsupported = f"SELECT MD5(materials_name) AS digest FROM {DATABASE}.{PRIMARY_TABLE} ORDER BY id"
        try:
            with pytest.raises(SdmExecutionRefused) as refused:
                await executor.execute(unsupported, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert refused.value.reason == "external-function"
        assert server.business_requests() == []  # the refusal is pre-freeze: zero page reads
        assert service.requests == []  # and zero SQL submissions
        assert engine.closed == 0  # the refusal precedes backend construction: no execution resources existed


def serve_config_payload(tmp_path: Any, **overrides: Any) -> dict[str, Any]:
    """The minimal serve configuration payload one load call needs (SQL path included)."""
    payload: dict[str, Any] = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelCode": CODE,
        "registryPath": str(tmp_path / "registry.json"),
        "versionManifestPath": str(tmp_path / "versions.json"),
        "bindingManifestPath": str(tmp_path / "bindings.json"),
        "readinessStorePath": str(tmp_path / "readiness.json"),
        "snapshotBasis": SNAPSHOT_BASIS,
        "sqlQueryPath": SQL_PATH,
    }
    payload.update(overrides)
    return payload


def load_payload(tmp_path: Any, payload: dict[str, Any]) -> Any:
    """One serve configuration file over the given payload, loaded for real."""
    path = tmp_path / "serve-config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return load_sql_serve_config(path)


class TestSdmOnlyExecution:
    """任务 3.2 — 下推是唯一执行路径：旧配置拒绝并指向迁移说明，无后端的策略不能执行。"""

    def test_the_config_requires_the_formal_sql_path(self, tmp_path: Any) -> None:
        payload = serve_config_payload(tmp_path, executionBackend="sdm")
        del payload["sqlQueryPath"]
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_payload(tmp_path, payload)
        config = load_payload(tmp_path, serve_config_payload(tmp_path, executionBackend="sdm"))
        assert config.sql_query_path == SQL_PATH
        assert "execution_backend" not in config.__dataclass_fields__  # the retired field is no longer a setting

    def test_a_retired_backend_name_is_refused_with_a_migration_pointer(self, tmp_path: Any) -> None:
        # VS-SDM-014 — the old deployment asks for datafusion while naming a valid SQL
        # path; the start refuses and points at the migration instead of silently
        # converting, pulling detail rows or opening a session.
        with pytest.raises(SqlServeConfigError) as refused:
            load_payload(tmp_path, serve_config_payload(tmp_path, executionBackend="datafusion"))
        message = str(refused.value)
        assert "executionBackend" in message
        assert "vs-sdm-014-sdm-only-execution" in message  # the migration pointer
        assert "sqlQueryPath" in message

    @pytest.mark.parametrize("raw", (None, "", "   ", 42, True, ["sdm"], {"backend": "sdm"}, "legacy-engine", "SDM"))
    def test_an_invalid_backend_value_is_refused_with_the_migration_pointer(self, tmp_path: Any, raw: Any) -> None:
        with pytest.raises(SqlServeConfigError, match="executionBackend"):
            load_payload(tmp_path, serve_config_payload(tmp_path, executionBackend=raw))

    @pytest.mark.parametrize(
        "sql_path",
        (
            "https://elsewhere/execute-sql",  # not a path on the approved origin
            "/v1/console/views/execute-sql",  # the console trial interface
            "/v1/console/views/S00017H/execute-sql",
            "/api/v1/semantic/item_material_requirement/query",  # the published rowset API
            QUERY_PATH,
            "/api/v1/sql//query",  # not a usable path
        ),
    )
    def test_a_console_trial_or_rowset_sql_path_is_refused(self, tmp_path: Any, sql_path: str) -> None:
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_payload(tmp_path, serve_config_payload(tmp_path, sqlQueryPath=sql_path))

    def test_an_omitted_backend_field_loads_the_formal_sql_path(self, tmp_path: Any) -> None:
        config = load_payload(tmp_path, serve_config_payload(tmp_path))
        assert config.sql_query_path == SQL_PATH

    def test_an_executor_without_a_backend_factory_cannot_execute(self) -> None:
        # VS-SDM-014 — there is no in-process engine or page reader to fall back to;
        # the missing factory refuses at construction, before any request can exist.
        server = QueryFixtureServer()
        try:
            entry = build_manifest_entry(server.endpoint)
            policy = SingleModelPolicy(
                binding=build_binding(server.endpoint),
                manifest_entry=entry,
                protocol_reader=lambda: {},
                binding_candidate=None,
                activation_reader=lambda: None,
            )
            with pytest.raises(ValueError, match="backend"):
                SdmQueryExecutor(context=make_context(server.endpoint), policy=policy, backend_factory=None)  # type: ignore[arg-type]
        finally:
            server.close()
        assert server.served_paths() == []  # zero upstream requests of any kind

    async def test_a_strategy_without_a_backend_factory_executes_nothing(self, tmp_path: Any) -> None:
        # The assembled strategy loses its backend factory (a deployment missing
        # the SQL backend): the replay delivers no result, submits no SQL and
        # reads no model rowset.
        server = fixture_server(rows=501)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(DETAIL_SQL))
        service = SqlFixtureService()
        service.attach(server)
        strategy = stack.app._deps.orchestrator._structured_query_tier._strategies[0]
        strategy._backend_factory = None
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert "result" not in body  # no partial or empty success
        assert body["error"]  # a controlled error, not a crash
        assert service.requests == []  # zero SQL submissions
        assert server.business_requests() == []  # zero model page reads
