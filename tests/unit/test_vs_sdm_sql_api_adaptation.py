# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""vs-sdm-sql-api-adaptation — 整体下推对真实 SQL API 契约的适配验收。

真实 ``POST /v1/sql/query``（2026-12-28 契约实测）的七个适配面逐一钉住：提交体是
单键 ``sql``；寻址改写把获准逻辑表改写为发布编码且对编码同名模型零变化；数组行按
列序无损归一化为对象行，宽度不符拒绝；列类型只从审批冻结的发现清单引用（声明列带
类型、派生列不带、投影不一致拒绝）；DP-4 边界 fail-closed（硬上限、计划上限、语句
LIMIT 恰等行数拒绝，可判定计数完整交付，超上限截断标记）；联邦计划把每个参与者的
声明类型合并进同一份引用记录；回显门移除后的缩水保证——陈旧回显字段不再作证也不
拦截交付，漂移由提交前的实时协议核对拦截。最后是部署侧 ``sqlQueryPath`` 的校验语义。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    ACTIVE_RELEASE,
    AGGREGATE_SQL,
    CODE,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    NS,
    QUERY_VALUE,
    SRC,
    SQL_PATH,
    TABLE,
    QueryFixtureServer,
    SqlFixtureService,
    build_binding,
    build_binding_candidate,
    build_manifest_entry,
    make_context,
    make_executor,
    make_protocol_reader,
    make_sql_client,
    sql_envelope,
)
from vs_sdm_05_harness import (
    APPROVED_COLUMNS,
    TEST_SUBJECT,
    fixture_credential,
    fixture_grant,
    fixture_scope_resolver,
)
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CODE,
    COMPANION_TABLE,
    FederationTrust,
    companion_protocol,
)

from sdm_connector.execution_backend import CompiledTarget
from sdm_connector.federation import (
    FederatedParticipant,
    FederatedPlanPolicy,
    ParticipantResolver,
    approved_columns_of,
)
from sdm_connector.query_executor import (
    ModelReadSpec,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SingleModelPolicy,
    SdmQueryExecutor,
)
from sdm_connector.scope_resolution import ModelScopeEvidence
from sdm_connector.sql_pushdown import SERVICE_ROW_CAP, SdmPushdownEngine, SdmSqlCompiler
from sdm_connector.sql_serve import FederatedModel, SqlServeConfigError, load_sql_serve_config

pytestmark = pytest.mark.unit

_FIXTURE_DIR = Path(__file__).resolve().parents[2] / "deploy" / "shared" / "sdm-connector" / "fixtures" / "s00017h_v3"
NAMED_SQL = "SELECT materials_name, copy_cnt, material_necessity FROM S00017H ORDER BY id"
JOIN_COPY_SQL = (
    f"SELECT r.copy_cnt, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.copy_cnt"
)


def detail_rows(count: int) -> list[dict[str, Any]]:
    """``count`` canned detail rows the real envelope carries as arrays."""
    return [
        {"materials_name": f"材料-{index:04d}", "copy_cnt": index, "material_necessity": index % 2 == 0}
        for index in range(1, count + 1)
    ]


def attach_canned(server: QueryFixtureServer, payload: dict[str, Any]) -> SqlFixtureService:
    """The loopback SQL service answering every submission with ``payload``."""
    service = SqlFixtureService()
    service.attach(server)
    service.respond_default(200, payload)
    return service


def executor_with_protocol(server: QueryFixtureServer, protocol: dict[str, Any]) -> SdmQueryExecutor:
    """A real executor whose live protocol read answers ``protocol``."""
    entry = build_manifest_entry(server.endpoint)
    policy = SingleModelPolicy(
        binding=build_binding(server.endpoint),
        manifest_entry=entry,
        protocol_reader=lambda: protocol,
        binding_candidate=build_binding_candidate(entry),
        activation_reader=lambda: ACTIVE_RELEASE,
    )
    return SdmQueryExecutor(
        context=make_context(server.endpoint),
        policy=policy,
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server)),
        health_reader=lambda: protocol,
    )


def federated_policy(tmp_path: Path, server: QueryFixtureServer) -> FederatedPlanPolicy:
    """The real federated plan policy over the 06 fixture trust, wired as the serve does."""
    trust = FederationTrust(tmp_path, server.endpoint)
    trust.activate()
    primary_record = trust.coordinator.verify(NS, SRC, CODE)
    companion_record = trust.coordinator.verify(NS, SRC, COMPANION_CODE)
    grants = {
        (TEST_SUBJECT, NS, CODE): fixture_grant(APPROVED_COLUMNS),
        (TEST_SUBJECT, NS, COMPANION_CODE): fixture_grant(COMPANION_APPROVED),
    }
    scopes = {
        (NS, CODE): fixture_credential(APPROVED_COLUMNS),
        (NS, COMPANION_CODE): fixture_credential(COMPANION_APPROVED),
    }
    scope_resolver = fixture_scope_resolver(grants, scopes)

    def policy_of(
        entry: dict[str, Any],
        candidate_reader: Any,
        activation_reader: Any,
        protocol_reader: Any,
    ) -> SingleModelPolicy:
        return SingleModelPolicy(
            binding=build_binding(server.endpoint),
            manifest_entry=entry,
            protocol_reader=protocol_reader,
            binding_candidate=candidate_reader(),
            activation_reader=activation_reader,
        )

    primary = FederatedParticipant(
        code=CODE,
        manifest_entry=trust.entry,
        policy=policy_of(
            trust.entry,
            lambda: trust.bindings.candidate(NS, SRC, CODE),
            lambda: str(primary_record["fingerprint"]["release"]),
            make_protocol_reader(server),
        ),
    )
    companion_model = FederatedModel(
        code=COMPANION_CODE,
        manifest_entry=trust.companion_entry,
        protocol_reader=lambda: companion_protocol(),
        activation_reader=lambda: str(companion_record["fingerprint"]["release"]),
        candidate_reader=lambda: trust.bindings.candidate(NS, SRC, COMPANION_CODE),
    )

    def bind(model: FederatedModel, record: dict[str, Any]) -> tuple[FederatedParticipant, ModelScopeEvidence]:
        approvals = {model.code: approved_columns_of(record)}
        bound = scope_resolver.resolve(TEST_SUBJECT, NS, approvals)
        participant = FederatedParticipant(
            code=model.code,
            manifest_entry=dict(model.manifest_entry),
            policy=policy_of(
                model.manifest_entry,
                lambda: trust.bindings.candidate(NS, SRC, model.code),
                model.activation_reader,
                lambda: companion_protocol(),
            ),
        )
        return participant, bound[model.code]

    return FederatedPlanPolicy(
        primary=primary,
        resolver=ParticipantResolver(
            primary=primary,
            primary_record=primary_record,
            primary_scope=scope_resolver.resolve(TEST_SUBJECT, NS, {CODE: approved_columns_of(primary_record)})[CODE],
            companions=(companion_model,),
            record_of=lambda code: trust.coordinator.verify(NS, SRC, code),
            bind=bind,
            primary_candidate_reader=lambda: trust.bindings.candidate(NS, SRC, CODE),
        ),
        binding=build_binding(server.endpoint),
    )


class TestSubmissionBody:
    """提交体是真实契约的单键 ``sql``，寻址与凭据语义不变（任务 1.1）。"""

    async def test_the_body_is_the_single_sql_key(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(2)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert len(result.rows) == 2
        submissions = server.sql_requests()
        assert len(submissions) == 1
        body = submissions[0]["body"]
        assert set(body) == {"sql"}
        assert body["sql"] == NAMED_SQL
        server.close()

    async def test_an_api_key_submission_uses_the_key_header(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(2)))
        client = make_sql_client(server, kind="api_key")
        executor = make_executor(
            server,
            make_context(server.endpoint),
            backend_factory=lambda: SdmPushdownEngine(client=client),
        )
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert len(result.rows) == 2
        request = server.sql_requests()[0]
        assert request["x_api_key"] == QUERY_VALUE
        assert request["authorization"] == ""
        server.close()


class TestSubmissionFailures:
    """提交失败的分类不变：凭据被拒、服务不可用与非对象响应各有稳定原因。"""

    async def test_an_http_401_refuses_with_the_credential_reason(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.attach(server)
        service.respond(401, {"message": "unauthorized"})
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-service-refused"
        assert len(server.sql_requests()) == 1  # one submission, no retry, no fallback
        server.close()

    async def test_an_http_502_names_the_service_unavailable(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.attach(server)
        service.respond(502, {"message": "bad gateway"})
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-service-unavailable"
        assert len(server.sql_requests()) == 1
        server.close()

    async def test_a_non_object_response_refuses(self) -> None:
        server = QueryFixtureServer()
        service = SqlFixtureService()
        service.attach(server)
        service.respond(200, ["not", "an", "object"])
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-columns"
        server.close()


class TestAddressingRewrite:
    """寻址改写：获准逻辑表改写为发布编码，同名零变化，越界关系拒绝（任务 1.2）。"""

    async def test_the_submission_addresses_the_published_code(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(2)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert len(result.rows) == 2
        submitted = server.sql_requests()[0]["body"]
        assert submitted is not None
        assert submitted["sql"] == NAMED_SQL
        assert f"{DATABASE}.{TABLE}" not in submitted["sql"]
        server.close()

    def test_a_code_equal_to_the_table_renames_idempotently(self) -> None:
        target = CompiledTarget(statement="SELECT a FROM dim_item WHERE b > 1 ORDER BY a", dialect="postgres")
        specs = (ModelReadSpec(relation="dim_item", model_code="dim_item", published_version="v1", snapshot_basis="b"),)
        submission = SdmSqlCompiler().render_submission(target, specs)
        assert submission == target.statement

    def test_the_rewrite_maps_every_relation_to_its_code(self) -> None:
        target = CompiledTarget(statement="SELECT a FROM dim_item WHERE b > 1 ORDER BY a", dialect="postgres")
        specs = (ModelReadSpec(relation="dim_item", model_code="S00099X", published_version="v1", snapshot_basis="b"),)
        submission = SdmSqlCompiler().render_submission(target, specs)
        assert submission == "SELECT a FROM S00099X WHERE b > 1 ORDER BY a"

    def test_a_relation_outside_the_plan_refuses(self) -> None:
        target = CompiledTarget(statement="SELECT a FROM other_table ORDER BY a", dialect="postgres")
        specs = (ModelReadSpec(relation="dim_item", model_code="S00099X", published_version="v1", snapshot_basis="b"),)
        with pytest.raises(SdmExecutionRefused) as refused:
            SdmSqlCompiler().render_submission(target, specs)
        assert refused.value.reason == "backend-target-invalid"


class TestArrayRowNormalization:
    """数组行按列序无损归一化为对象行；宽度不符、非数组行与计数不一致拒绝（任务 2.1）。"""

    async def test_array_rows_normalize_positionally_into_records(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(3)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert result.rows == [
            {"materials_name": "材料-0001", "copy_cnt": 1, "material_necessity": False},
            {"materials_name": "材料-0002", "copy_cnt": 2, "material_necessity": True},
            {"materials_name": "材料-0003", "copy_cnt": 3, "material_necessity": False},
        ]
        server.close()

    async def test_null_values_survive_normalization(self) -> None:
        server = QueryFixtureServer()
        rows = [{"materials_name": None, "copy_cnt": 0, "material_necessity": False}]
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, rows))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert result.rows == [{"materials_name": None, "copy_cnt": 0, "material_necessity": False}]
        server.close()

    async def test_a_short_row_refuses(self) -> None:
        server = QueryFixtureServer()
        payload = sql_envelope(DETAIL_COLUMNS, [])
        payload["rows"] = [["材料-0001", 2]]
        payload["row_count"] = 1
        attach_canned(server, payload)
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-rows"
        server.close()

    async def test_a_wide_row_refuses(self) -> None:
        server = QueryFixtureServer()
        payload = sql_envelope(DETAIL_COLUMNS, [])
        payload["rows"] = [["材料-0001", 2, True, "extra"]]
        payload["row_count"] = 1
        attach_canned(server, payload)
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-rows"
        server.close()

    async def test_a_non_array_row_refuses(self) -> None:
        server = QueryFixtureServer()
        payload = sql_envelope(DETAIL_COLUMNS, [])
        payload["rows"] = ["not-a-row"]
        payload["row_count"] = 1
        attach_canned(server, payload)
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-rows"
        server.close()

    async def test_a_row_count_disagreement_refuses(self) -> None:
        server = QueryFixtureServer()
        payload = sql_envelope(DETAIL_COLUMNS, detail_rows(2))
        payload["row_count"] = 3
        attach_canned(server, payload)
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-rows"
        server.close()


class TestColumnTypeSources:
    """列类型只从审批冻结的发现清单引用：声明列带类型、派生列不带、投影不一致拒绝（任务 2.2）。"""

    async def test_declared_columns_cite_the_manifest_types(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(2)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert result.column_types == {
            "materials_name": "VARCHAR",
            "copy_cnt": "BIGINT",
            "material_necessity": "BOOLEAN",
        }
        server.close()

    async def test_a_derived_column_delivers_no_claimed_type(self) -> None:
        server = QueryFixtureServer()
        attach_canned(
            server,
            sql_envelope(("materials_type", "material_count"), [{"materials_type": "A", "material_count": 500}]),
        )
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC)
        assert result.column_types == {"materials_type": "VARCHAR"}
        assert len(result.rows) == 1
        server.close()

    async def test_columns_off_the_approved_projection_refuse(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(("materials_name", "copy_cnt"), detail_rows(2)))
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-columns"
        server.close()


class TestDp4BoundaryMatrix:
    """DP-4 fail-closed 边界：硬上限、计划上限与语句 LIMIT 恰等行数拒绝；可判定计数完整交付（任务 2.3）。"""

    async def test_a_row_count_on_the_service_cap_refuses(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(SERVICE_ROW_CAP)))
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-result-end"
        assert len(server.sql_requests()) == 1
        server.close()

    async def test_a_row_count_on_the_plan_ceiling_refuses(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(10)))
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=10)
        assert failed.value.reason == "sql-result-end"
        server.close()

    async def test_a_row_count_on_the_statement_limit_refuses(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(5)))
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(f"{DETAIL_SQL} LIMIT 5", namespace=NS, data_source_id=SRC)
        assert failed.value.reason == "sql-result-end"
        server.close()

    async def test_a_row_count_on_both_ceilings_refuses(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(SERVICE_ROW_CAP)))
        executor = make_executor(server, make_context(server.endpoint))
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=SERVICE_ROW_CAP)
        assert failed.value.reason == "sql-result-end"
        server.close()

    @pytest.mark.parametrize("count", [0, 1, 501, 999])
    async def test_a_decidable_row_count_delivers_complete(self, count: int) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(count)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert len(result.rows) == count
        assert result.truncated is False
        server.close()

    async def test_rows_above_the_ceiling_cap_and_mark_truncation(self) -> None:
        server = QueryFixtureServer()
        attach_canned(server, sql_envelope(DETAIL_COLUMNS, detail_rows(11)))
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=10)
        assert len(result.rows) == 10
        assert result.truncated is True
        server.close()


class TestFederatedParticipantTypes:
    """联邦计划把每个参与者的声明类型合并进一份引用记录，交付按合并记录引用（任务 2.2 联邦侧）。"""

    def test_the_plan_freezes_both_participants_declared_types(self, tmp_path: Path) -> None:
        server = QueryFixtureServer()
        policy = federated_policy(tmp_path, server)
        plan = policy.approve(JOIN_COPY_SQL, None, 1000, make_context(server.endpoint))
        merged = plan.approved_column_types
        assert merged["copy_cnt"] == "BIGINT"  # declared by the primary only
        assert merged["warehouse_code"] == "VARCHAR"  # declared by the companion only
        assert merged["materials_name"] == "VARCHAR"  # declared by both
        assert [spec.model_code for spec in plan.read_specs()] == [CODE, COMPANION_CODE]
        server.close()

    async def test_the_merged_types_cite_the_federated_delivery(self, tmp_path: Path) -> None:
        server = QueryFixtureServer()
        attach_canned(
            server,
            sql_envelope(
                ("copy_cnt", "materials_name"),
                [{"copy_cnt": 2, "materials_name": "螺栓"}, {"copy_cnt": 1, "materials_name": None}],
            ),
        )
        executor = SdmQueryExecutor(
            context=make_context(server.endpoint),
            policy=federated_policy(tmp_path, server),
            backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server)),
            health_reader=make_protocol_reader(server),
        )
        result = await executor.execute(JOIN_COPY_SQL, namespace=NS, data_source_id=SRC)
        assert result.column_types == {"copy_cnt": "BIGINT", "materials_name": "VARCHAR"}
        assert [row["materials_name"] for row in result.rows] == ["螺栓", None]
        assert len(server.sql_requests()) == 1  # the whole plan went to the service once
        submitted = server.sql_requests()[0]["body"]
        assert submitted is not None
        assert CODE in submitted["sql"] and COMPANION_CODE in submitted["sql"]
        server.close()


class TestReducedGuarantee:
    """回显门移除后的缩水保证（任务 2.4）：陈旧回显字段不拦截交付，漂移由提交前实时协议核对拦截。"""

    async def test_stale_echo_fields_are_inert_and_types_stay_cited(self) -> None:
        server = QueryFixtureServer()
        payload = sql_envelope(DETAIL_COLUMNS, detail_rows(2))
        payload["participants"] = [{"code": CODE, "publishedVersion": "v2"}]
        payload["hasMore"] = True
        payload["columnTypes"] = {"materials_name": "INT", "copy_cnt": "INT", "material_necessity": "INT"}
        attach_canned(server, payload)
        executor = make_executor(server, make_context(server.endpoint))
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert len(result.rows) == 2
        assert result.column_types["materials_name"] == "VARCHAR"  # cited from the manifest, not the echo
        server.close()

    async def test_a_stale_protocol_refuses_before_any_submission(self) -> None:
        server = QueryFixtureServer()
        protocol = json.loads((_FIXTURE_DIR / "api_protocol.json").read_text(encoding="utf-8"))
        protocol["checksum"] = "sha256:" + "0" * 64
        executor = executor_with_protocol(server, protocol)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == "protocol-version-mismatch"
        assert server.sql_requests() == [] and server.business_requests() == []
        server.close()


class TestDeploymentSqlPath:
    """部署侧 ``sqlQueryPath`` 校验语义：实测路径可用，坏路径拒绝启动（任务 4.1）。"""

    def _payload(self, tmp_path: Path) -> dict[str, Any]:
        return {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelCode": CODE,
            "registryPath": str(tmp_path / "registry.json"),
            "versionManifestPath": str(tmp_path / "versions.json"),
            "bindingManifestPath": str(tmp_path / "bindings.json"),
            "readinessStorePath": str(tmp_path / "readiness.json"),
            "snapshotBasis": "batch-2026-12-26",
            "sqlQueryPath": SQL_PATH,
        }

    def _load(self, tmp_path: Path, payload: dict[str, Any]) -> Any:
        path = tmp_path / "serve-config.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return load_sql_serve_config(path)

    def test_the_measured_sql_path_validates(self, tmp_path: Path) -> None:
        config = self._load(tmp_path, self._payload(tmp_path))
        assert config.sql_query_path == SQL_PATH

    def test_a_relative_path_refuses_the_start(self, tmp_path: Path) -> None:
        payload = self._payload(tmp_path) | {"sqlQueryPath": "v1/sql/query"}
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            self._load(tmp_path, payload)

    def test_a_double_slash_path_refuses_the_start(self, tmp_path: Path) -> None:
        payload = self._payload(tmp_path) | {"sqlQueryPath": "//v1/sql/query"}
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            self._load(tmp_path, payload)

    def test_a_path_with_a_query_refuses_the_start(self, tmp_path: Path) -> None:
        payload = self._payload(tmp_path) | {"sqlQueryPath": "/v1/sql/query?x=1"}
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            self._load(tmp_path, payload)
