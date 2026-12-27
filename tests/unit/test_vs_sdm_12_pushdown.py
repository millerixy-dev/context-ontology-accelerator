# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-12 — 任务 1-3：受信模型 SQL 整体下推（EP12）。

任务 1.1-1.2：SdmSqlClient 按批准引用提交整条计划，凭据每请求解析、重定向拒绝、
错误脱敏；SdmSqlCompiler 渲染实证的 PG 方言子集，提交前把批准关系重命名为逐模型
code 并以回改名比对证明等价，非只读 AST 与未批准关系拒绝。
任务 2.1-2.2：注入 SdmPushdownEngine —— 501 行授权快照上 COUNT、分组、嵌套聚合与
获准 INNER/LEFT JOIN 一次 SQL、零明细分页、零 DataFusion 会话；空集带类型、缺列、
错版回显、类型与行宽漂移、用户 LIMIT、N 与 N+1 边界及服务上限歧义。
任务 3.1-3.2：401/403/502/函数不支持/撤权/超时全部终止 —— 无换路、无换凭据、
资源释放一次、错误不含 SQL 或业务值；关闭下推后既有分页路径照旧。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    DATABASE,
    DETAIL_SQL,
    NS,
    QUERY_BEARER,
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    TABLE,
    QueryFixtureServer,
    RequestBudget,
    build_rowset,
    make_context,
    make_executor,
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
from vs_sdm_06_harness import COMPANION_CODE, COMPANION_TABLE, COMPANION_VERSION, FederationServeStack, FederationTrust
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.execution_backend import LogicalPlan
from sdm_connector.query_credentials import ApiKeyQueryCredentialProvider, BearerQueryCredentialProvider
from sdm_connector.query_executor import SdmExecutionFailed, SdmExecutionRefused
from sdm_connector.sql_engine import LocalSqlEngine
from sdm_connector.sql_pushdown import SdmPushdownEngine, SdmSqlClient, SdmSqlCompiler
from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

pytestmark = pytest.mark.unit

SQL_PATH = "/v1/console/views/execute-sql"
PRIMARY_TABLE = TABLE
CODE = "S00017H"
PRIMARY_VERSION = "v3"
COUNT_SQL = f"SELECT COUNT(materials_name) AS row_cnt FROM {DATABASE}.{TABLE}"
NESTED_SQL = (
    f"SELECT materials_type, COUNT(*) AS material_count, SUM(copy_cnt) AS copy_total FROM {DATABASE}.{TABLE} "
    "GROUP BY materials_type ORDER BY material_count DESC, materials_type"
)
LIMITED_SQL = f"SELECT materials_name FROM {DATABASE}.{TABLE} ORDER BY id LIMIT 10"

PRIMARY_SPEC = {
    "relation": PRIMARY_TABLE,
    "model_code": CODE,
    "published_version": PRIMARY_VERSION,
    "snapshot": SNAPSHOT_BASIS,
}
COMPANION_SPEC = {
    "relation": COMPANION_TABLE,
    "model_code": COMPANION_CODE,
    "published_version": COMPANION_VERSION,
    "snapshot": SNAPSHOT_BASIS,
}


class SqlFixtureService:
    """A record-type SDM SQL service: one canned response per call, request-checked."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any] | None] = []
        self.responses: list[tuple[int, dict[str, Any]]] = []
        self.default: tuple[int, dict[str, Any]] | None = None
        self.on_submit: Any = None

    def attach(self, server: QueryFixtureServer, path: str = SQL_PATH) -> None:
        server.httpd.sql_routes[path] = self.handle

    def handle(self, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        self.requests.append(body)
        if self.on_submit is not None:
            self.on_submit()
        if self.responses:
            return self.responses.pop(0)
        if self.default is None:
            return 500, {"message": "no canned SQL response"}
        return self.default

    def respond(self, status: int, payload: dict[str, Any]) -> None:
        self.responses.append((status, payload))

    def respond_default(self, status: int, payload: dict[str, Any]) -> None:
        self.default = (status, payload)


def sql_envelope(
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
    *,
    types: dict[str, str] | None = None,
    has_more: bool = False,
    participants: list[dict[str, Any]] | None = None,
    resolved_sql: str | None = None,
) -> dict[str, Any]:
    """The record-type result envelope the pushdown contract locks."""
    payload: dict[str, Any] = {
        "columns": list(columns),
        "columnTypes": types if types is not None else {column: "Utf8" for column in columns},
        "rows": rows,
        "hasMore": has_more,
        "participants": participants
        if participants is not None
        else [{"code": PRIMARY_SPEC["model_code"], "publishedVersion": PRIMARY_VERSION, "snapshot": SNAPSHOT_BASIS}],
    }
    if resolved_sql is not None:
        payload["resolvedSql"] = resolved_sql
    return payload


def make_pushdown_client(server: QueryFixtureServer, *, mode: str = "bearer") -> SdmSqlClient:
    """A real client over the loopback origin with the harness credential env."""
    resolver = SdmCredentialResolver(environ={"SDM_CREDENTIAL_SDM_QUERY": QUERY_VALUE})
    provider = (
        BearerQueryCredentialProvider(resolver=resolver, ref=QUERY_REF)
        if mode == "bearer"
        else ApiKeyQueryCredentialProvider(resolver=resolver, ref=QUERY_REF)
    )
    return SdmSqlClient(server.endpoint, SQL_PATH, credential_provider=provider)


class CountingPushdown(SdmPushdownEngine):
    """The real engine plus a release counter the lifecycle assertions read."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


class CountingEngine(LocalSqlEngine):
    """The legacy engine plus an instance counter the no-session assertions read."""

    built: list[CountingEngine] = []

    def __init__(self) -> None:
        super().__init__()
        CountingEngine.built.append(self)


class TestSqlClientSubmission:
    """任务 1.1 — SdmSqlClient 按批准引用提交、身份、重定向拒绝与错误脱敏。"""

    def test_a_submission_posts_the_whole_plan_with_bindings(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 501}], types={"row_cnt": "Int64"}))
        service.attach(server)
        client = make_pushdown_client(server)
        payload = client.submit(
            f"SELECT COUNT(*) FROM {CODE}",
            ({"code": CODE, "publishedVersion": PRIMARY_VERSION, "snapshot": SNAPSHOT_BASIS},),
            max_rows=501,
            timeout=5.0,
        )
        server.close()
        assert payload["rows"] == [{"row_cnt": 501}]
        assert len(service.requests) == 1  # exactly one whole-plan submission
        body = service.requests[0]
        assert body is not None
        assert body["statement"] == f"SELECT COUNT(*) FROM {CODE}"
        assert body["maxRows"] == 501
        assert body["participants"] == [{"code": CODE, "publishedVersion": PRIMARY_VERSION, "snapshot": SNAPSHOT_BASIS}]
        assert server.served_paths()[0]["authorization"] == QUERY_BEARER

    def test_an_api_key_submission_sends_the_key_header_only(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 1}]))
        service.attach(server)
        client = make_pushdown_client(server, mode="api_key")
        payload = client.submit("SELECT 1", (), max_rows=10, timeout=5.0)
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
            column_map={PRIMARY_TABLE: frozenset({"id", "materials_name"})},
            policy_digest="digest",
        )

    def test_the_target_renders_the_proven_pg_subset(self) -> None:
        compiler = SdmSqlCompiler()
        plan = self._plan(f"SELECT materials_name, copy_cnt, material_necessity FROM {PRIMARY_TABLE} ORDER BY id")
        target = compiler.prepare(plan)
        assert target.dialect == "postgres"
        assert PRIMARY_TABLE in target.statement  # the verified target still names approved relations
        assert DATABASE not in target.statement  # no physical catalog is ever addressed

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
    """任务 2.1 — 一次 SQL、零明细分页、零 DataFusion 会话。"""

    async def test_count_over_501_rows_arrives_in_one_sql_request(self, tmp_path: Any) -> None:
        server = fixture_server(rows=501)
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("row_cnt",), [{"row_cnt": 501}], types={"row_cnt": "Int64"}))
        service.attach(server)
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        CountingEngine.built.clear()
        stack = ServeStack(
            trust,
            server,
            writer=StubSqlWriter(COUNT_SQL),
            backend_factory=lambda: SdmPushdownEngine(client=make_pushdown_client(server)),
            session_factory=CountingEngine,
        )
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert body["result"]["resultRows"] == [{"row_cnt": 501}]
        assert server.business_requests() == []  # zero page reads: the service computed the whole input
        assert len(service.requests) == 1  # exactly one SQL submission
        assert CountingEngine.built == []  # zero DataFusion sessions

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
        stack = ServeStack(
            trust,
            server,
            writer=StubSqlWriter(NESTED_SQL),
            backend_factory=lambda: SdmPushdownEngine(client=make_pushdown_client(server)),
        )
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert [row["material_count"] for row in body["result"]["resultRows"]] == [500, 1]
        assert server.business_requests() == []
        assert len(service.requests) == 1

    async def test_an_approved_join_arrives_in_one_submission_with_both_bindings(self, tmp_path: Any) -> None:
        loopback = QueryFixtureServer()
        loopback.httpd.rows = build_rowset(2)
        trust = FederationTrust(tmp_path, loopback.endpoint)
        trust.activate()
        client = make_pushdown_client(loopback)
        stack = FederationServeStack(
            trust,
            loopback,
            writer=StubSqlWriter(
                f"SELECT r.id FROM {DATABASE}.{PRIMARY_TABLE} r "
                f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id"
            ),
            backend_factory=lambda: SdmPushdownEngine(client=client),
        )
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("id",),
                [{"id": 1}, {"id": 2}],
                participants=[
                    {"code": CODE, "publishedVersion": PRIMARY_VERSION, "snapshot": SNAPSHOT_BASIS},
                    {"code": COMPANION_CODE, "publishedVersion": COMPANION_VERSION, "snapshot": SNAPSHOT_BASIS},
                ],
            ),
        )
        service.attach(loopback)
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            loopback.close()
        assert len(body["result"]["resultRows"]) == 2
        assert stack.reader.requests == []  # zero participant page reads
        assert stack.session_factory.sessions == []  # zero DataFusion sessions
        assert len(service.requests) == 1
        submitted = service.requests[0]
        assert submitted is not None
        assert {entry["code"] for entry in submitted["participants"]} == {CODE, COMPANION_CODE}


class TestResultEnvelope:
    """任务 2.2 — 空集、缺列、错版、类型与行宽漂移、用户 LIMIT、N 与 N+1 边界。"""

    async def _execute(
        self,
        server: QueryFixtureServer,
        service: SqlFixtureService,
        *,
        max_rows: int = 1000,
        statement: str = DETAIL_SQL,
    ) -> Any:
        executor = make_executor(
            server,
            make_context(server.endpoint),
            backend_factory=lambda: SdmPushdownEngine(client=make_pushdown_client(server)),
        )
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
        result = await self._execute(server, service)
        assert result.row_count == 0
        assert result.column_types == {"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"}

    async def test_a_missing_column_type_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("materials_name", "copy_cnt"), [], types={"materials_name": "Utf8"}))
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server, service)
        assert failed.value.reason == "sql-result-types"

    async def test_a_row_width_drift_refuses_the_whole_result(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(200, sql_envelope(("materials_name", "copy_cnt"), [{"materials_name": "材料-0001"}]))
        service.attach(server)
        with pytest.raises(SdmExecutionFailed) as failed:
            await self._execute(server, service)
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
            await self._execute(server, service)
        assert failed.value.reason == "version-drift"

    async def test_a_user_limit_is_kept_and_never_counts_as_truncation(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(("materials_name",), [{"materials_name": f"材料-{n:04d}"} for n in range(1, 11)]),
        )
        service.attach(server)
        result = await self._execute(server, service, statement=LIMITED_SQL)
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
        result = await self._execute(server, service, max_rows=500)
        assert result.row_count == 500  # capped to the final ceiling
        assert result.truncated is True  # the N+1st row proved there was more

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
            await self._execute(server, service, max_rows=500)
        assert failed.value.reason == "sql-result-end"

    async def test_internal_fields_are_dropped_never_forwarded(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(
            200,
            sql_envelope(
                ("materials_name",),
                [{"materials_name": "材料-0001"}],
                resolved_sql="SELECT secret_physical_column FROM internal_physical_table",
            ),
        )
        service.attach(server)
        result = await self._execute(server, service)
        assert result.row_count == 1
        assert "secret_physical_column" not in str(result.rows)
        assert result.sql == result.sql and "internal_physical_table" not in result.sql


class TestTermination:
    """任务 3.1 — 401/403/502/撤权/超时全部终止，无换路、无换凭据、资源释放一次。"""

    async def _terminated(
        self,
        server: QueryFixtureServer,
        service: SqlFixtureService,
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
        failure = await self._terminated(server, service, engine=engine)
        assert failure.reason == ("sql-service-refused" if status in (401, 403) else "sql-service-unavailable")
        assert server.business_requests() == []  # never fell back to the paged detail path
        assert engine.closed == 1  # the execution's resources released exactly once

    async def test_a_failing_service_response_leaks_no_business_values(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.respond_default(502, {"message": "bad gateway"})
        service.attach(server)
        failure = await self._terminated(server, service)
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

    async def test_a_deadline_exhausted_by_the_service_terminates_the_request(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.on_submit = lambda: time.sleep(1.5)
        service.respond_default(200, sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]))
        service.attach(server)
        context = make_context(server.endpoint, budget=RequestBudget(wall_clock_seconds=0.4))
        executor = make_executor(
            server,
            context,
            backend_factory=lambda: SdmPushdownEngine(client=make_pushdown_client(server)),
        )
        try:
            with pytest.raises(SdmExecutionFailed) as failed:
                await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        finally:
            server.close()
        assert failed.value.reason in ("timeout", "sql-service-unavailable")
        assert server.business_requests() == []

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


class TestPushdownDisabled:
    """任务 3.2 — 关闭下推后原生与既有分页路径照旧，配置拒绝半装配。"""

    def test_the_config_requires_the_sql_path_for_the_pushdown_backend(self, tmp_path: Any) -> None:
        payload = {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelCode": CODE,
            "registryPath": str(tmp_path / "registry.json"),
            "versionManifestPath": str(tmp_path / "versions.json"),
            "bindingManifestPath": str(tmp_path / "bindings.json"),
            "readinessStorePath": str(tmp_path / "readiness.json"),
            "snapshotBasis": SNAPSHOT_BASIS,
            "executionBackend": "sdm-pushdown",
        }
        path = tmp_path / "serve-config.json"
        path.write_text(__import__("json").dumps(payload), encoding="utf-8")
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(path)
        payload["sqlQueryPath"] = SQL_PATH
        path.write_text(__import__("json").dumps(payload), encoding="utf-8")
        config = load_sql_serve_config(path)
        assert config.sql_query_path == SQL_PATH

    def test_a_malformed_sql_path_is_refused(self, tmp_path: Any) -> None:
        payload = {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelCode": CODE,
            "registryPath": str(tmp_path / "registry.json"),
            "versionManifestPath": str(tmp_path / "versions.json"),
            "bindingManifestPath": str(tmp_path / "bindings.json"),
            "readinessStorePath": str(tmp_path / "readiness.json"),
            "snapshotBasis": SNAPSHOT_BASIS,
            "sqlQueryPath": "https://elsewhere/execute-sql",
        }
        path = tmp_path / "serve-config.json"
        path.write_text(__import__("json").dumps(payload), encoding="utf-8")
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(path)

    async def test_without_the_backend_the_paged_path_still_serves(self, tmp_path: Any) -> None:
        server = fixture_server(rows=501)
        service = SqlFixtureService()
        service.attach(server)  # a configured SQL service stays untouched
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(DETAIL_SQL))
        try:
            body = serve_body(await post_invoke(stack, sql_payload()))
        finally:
            server.close()
        assert len(body["result"]["resultRows"]) == 501
        assert len(server.business_requests()) == 2  # the existing paging contract served the request
        assert service.requests == []  # the SQL service was never contacted
