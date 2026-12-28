# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-11 — 任务 3.1：单入口装配下的缺省、显式与无效配置。

VS-SDM-014 之后三种装配都走真实的 ``build_sql_serve_runtime``：配置不带
``executionBackend`` 或显式 ``sdm`` 都只装配 SDM 下推后端（EP13.1）并要求正式
``sqlQueryPath``；一条获准计划只向正式 SQL 服务提交一次、零模型行集读取，两种
装配重放出同一行集。旧 ``datafusion``、未知后端、控制台试算或模型取行路径在启动时
报迁移错误且零上游请求；``sqlQueryPath`` 缺失同样拒绝启动。原生启动与其他源不
依赖 SDM 装配，由原生回归套件证明。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

# isort: off

# The harnesses put deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    ARN,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    SRC,
    SqlFixtureService,
    sql_envelope,
)
from vs_sdm_05_harness import (
    DETAIL_TYPES,
    SERVE_ORIGIN,
    SERVE_PORT,
    TEST_TOKEN_VALUE,
    StubSqlWriter,
    canned_detail,
)
from vs_sdm_07_harness import (
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    QUERY_VALUE,
    SQL_PATH,
    ContractRecordingServer,
    admit_named_source_in_dynamo,
    build_named_entry,
    named_protocol_doc,
    stub_replay_admission,
    write_named_serve_config,
    write_named_trust_files,
)
from sdm_connector.readiness import (
    READY_FLAG_FIELD,
    ActivationCoordinator,
    BindingManifest,
    ConnectorRegistry,
    ReadinessRecordStore,
    VersionManifest,
)
from sdm_connector.sql_pushdown import SDM_BACKEND_NAME, SdmPushdownEngine
from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
SOURCES_TABLE = "test-sdm-11-compat"
REPLAY_ROWS = 2
# The paths the single-entry serve refuses at startup: the console trial and the
# published rowset addresses never take plan submissions.
REFUSED_SQL_PATHS = {
    "console-trial": "/v1/console/views/execute-sql",
    "rowset": NAMED_QUERY_PATH,
}


def prepare_replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process environment one factory replay needs."""
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", QUERY_VALUE)
    monkeypatch.setenv("SDM_SQL_LLM_FACTORY", "vs_sdm_07_stubs:sql_llm_client")
    monkeypatch.setenv("SDM_SQL_VECTOR_FACTORY", "vs_sdm_07_stubs:sql_vector_client")
    monkeypatch.setenv("SOURCES_TABLE", SOURCES_TABLE)
    monkeypatch.setenv("SCL_DISABLE_CEDAR", "true")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)


def activate_models(paths: dict[str, Path], codes: tuple[str, ...]) -> None:
    """Publish readiness records for ``codes`` over the file-backed trust stores."""
    source_row: dict[str, Any] = {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "datasourceId": SRC,
        "configuration": json.dumps({"connectorFunctionArn": ARN, "databaseName": DATABASE}),
        READY_FLAG_FIELD: False,
    }

    def run_federation_branch(namespace_id: str, source_id: str, datasource_id: str) -> dict[str, Any]:
        source_row[READY_FLAG_FIELD] = True
        return {READY_FLAG_FIELD: True}

    coordinator = ActivationCoordinator(
        registry=ConnectorRegistry.from_path(paths["registry"]),
        version_manifest=VersionManifest(paths["versions"]),
        binding_manifest=BindingManifest(paths["bindings"]),
        readiness_store=ReadinessRecordStore(paths["readiness"]),
        sources_reader=lambda namespace_id, source_id: source_row if (namespace_id, source_id) == (NS, SRC) else None,
        federation_runner=run_federation_branch,
    )
    for code in codes:
        coordinator.activate(NS, SRC, code)


async def invoke(app: Any, payload: dict[str, Any]) -> httpx.Response:
    """One /invoke request against the in-process factory app."""
    headers = {"host": f"127.0.0.1:{SERVE_PORT}", "authorization": f"Bearer {TEST_TOKEN_VALUE}"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=SERVE_ORIGIN) as client:
        return await client.post("/invoke", json=payload, headers=headers)


def serve_body(response: httpx.Response) -> dict[str, Any]:
    """The JSON body every /invoke answer carries (controlled errors ride HTTP 200)."""
    assert response.status_code == 200, response.text
    return response.json()


def sql_payload(namespace: str = NS) -> dict[str, Any]:
    """The payload shape the MCP execute_query forwards for a pinned SQL request."""
    return {
        "query": "按物料明细列出材料需求",
        "namespace": namespace,
        "options": {"strategy": "nl_to_sql", "tierOverride": 2, "mode": "standard"},
    }


def strategy_of(app: Any) -> Any:
    """The assembled SdmSqlStrategy behind the orchestrator's tier."""
    return app._deps.orchestrator._structured_query_tier._strategies[0]


@pytest.fixture
def replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_replay_env(monkeypatch)


def replay_args(tmp_path: Path, **config_kwargs: Any) -> Any:
    """The parser args over one replay's trust files and serve configuration."""
    server = ContractRecordingServer(row_count=REPLAY_ROWS, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
    entry = build_named_entry(server.endpoint)
    paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
    config_kwargs.setdefault("scope_columns", {NAMED_CODE: DETAIL_GRANT})
    config_path = write_named_serve_config(tmp_path, paths, **config_kwargs)
    args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
    return server, paths, args


def named_detail_service(rows: int = REPLAY_ROWS) -> SqlFixtureService:
    """A canned SQL service answering the named model's detail projection once.

    The envelope echoes the named model's own contract — the pushdown refuses a
    result computed over any other participant binding (VS-SDM-014 version drift).
    """
    service = SqlFixtureService()
    service.respond_default(
        200,
        sql_envelope(
            DETAIL_COLUMNS,
            canned_detail(rows),
            types=DETAIL_TYPES,
            participants=[{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}],
        ),
    )
    return service


def strip_config_field(config_path: Path, key: str) -> None:
    """Remove one key from the written serve configuration file."""
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.pop(key, None)
    config_path.write_text(json.dumps(config), encoding="utf-8")


class TestDefaultAssembly:
    """A configuration without ``executionBackend`` binds the pushdown default only."""

    async def test_the_default_assembly_submits_one_sql_and_reads_no_rowset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server, paths, args = replay_args(tmp_path)
        service = named_detail_service()
        service.attach(server)
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                factory = strategy_of(app)._backend_factory
                assert factory is not None  # the deployment default, resolved at startup
                assert isinstance(factory(), SdmPushdownEngine)
                strategy_of(app)._sql_generator = StubSqlWriter(DETAIL_SQL)
                rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
        finally:
            server.close()
        assert rows == canned_detail(REPLAY_ROWS)  # the SDM-computed detail, delivered unchanged
        assert len(service.requests) == 1  # exactly one whole-plan SQL submission
        submitted = service.requests[0]
        assert submitted is not None
        assert submitted["statement"].upper().startswith("SELECT")
        assert submitted["participants"] == [
            {"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}
        ]
        assert [request["path"] for request in server.sql_requests()] == [SQL_PATH]  # only the formal path was posted
        assert server.business_requests() == []  # no model rowset page was read

    def test_the_default_assembly_without_a_sql_path_never_starts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        server, paths, args = replay_args(tmp_path)
        strip_config_field(Path(args.config), "sqlQueryPath")
        try:
            # The pairing check rides the config load, before any admission read.
            with pytest.raises(SqlServeConfigError) as refused:
                build_sql_serve_runtime(args)
        finally:
            server.close()
        assert "sqlQueryPath" in str(refused.value)
        assert not server.served_paths()  # the failed assembly never went upstream

    @pytest.mark.parametrize("label", sorted(REFUSED_SQL_PATHS))
    def test_a_console_trial_or_rowset_sql_path_never_starts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None, label: str
    ) -> None:
        """VS-SDM-014 — 控制台试算与模型取行地址从不接收计划提交。"""
        server, paths, args = replay_args(tmp_path, sql_query_path=REFUSED_SQL_PATHS[label])
        try:
            with pytest.raises(SqlServeConfigError) as refused:
                build_sql_serve_runtime(args)
        finally:
            server.close()
        assert "sqlQueryPath" in str(refused.value)
        assert not server.served_paths()  # the failed assembly never went upstream


class TestExplicitBackendBinding:
    """An explicit ``sdm`` binds the same pushdown backend; ``datafusion`` is retired."""

    async def test_an_explicit_sdm_backend_replays_the_same_rows_as_the_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server, paths, args = replay_args(tmp_path, execution_backend=SDM_BACKEND_NAME)
        service = named_detail_service()
        service.attach(server)
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                factory = strategy_of(app)._backend_factory
                assert factory is not None  # the deployment's explicit binding
                assert isinstance(factory(), SdmPushdownEngine)
                strategy_of(app)._sql_generator = StubSqlWriter(DETAIL_SQL)
                rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
        finally:
            server.close()
        assert rows == canned_detail(REPLAY_ROWS)  # the same replay the default assembly served
        assert len(service.requests) == 1  # still one whole-plan submission
        assert server.business_requests() == []

    def test_the_retired_datafusion_backend_never_starts_and_never_reaches_upstream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        """VS-SDM-014 — 旧部署的 datafusion 即使配有有效 SQL 路径也拒绝启动并指明迁移。"""
        from moto import mock_aws

        server, paths, args = replay_args(tmp_path, execution_backend="datafusion")
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                with pytest.raises(SqlServeConfigError) as refused:
                    build_sql_serve_runtime(args)
        finally:
            server.close()
        assert "executionBackend" in str(refused.value)  # the config item
        assert "vs-sdm-014-sdm-only-execution" in str(refused.value)  # the migration pointer
        assert "sqlQueryPath" in str(refused.value)  # and the way out
        assert not server.served_paths()  # the failed assembly never went upstream


class TestMissingBackend:
    """An explicitly named but unregistered backend refuses before the serve starts."""

    def test_the_unknown_name_never_starts_and_never_reaches_upstream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server, paths, args = replay_args(tmp_path, execution_backend="missing-engine")
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                with pytest.raises(SqlServeConfigError) as refused:
                    build_sql_serve_runtime(args)
        finally:
            server.close()
        assert "executionBackend" in str(refused.value)  # the config item
        assert "vs-sdm-014-sdm-only-execution" in str(refused.value)  # the migration pointer
        assert not server.served_paths()  # the failed assembly never went upstream
