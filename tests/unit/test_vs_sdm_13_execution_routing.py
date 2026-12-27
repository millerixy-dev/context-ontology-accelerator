# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-13 — 任务 1.1/1.2/2.1/2.2：部署级固定执行后端。

配置矩阵在 ``load_sql_serve_config`` 收口（省略、sdm、datafusion、null、
空串、非字符串、未知值），装配在 ``build_sql_serve_runtime`` 恰好绑定一个
后端构造函数，未选后端不要求其专用配置。同一批单表与获准 JOIN 通过真实工厂
在两种配置下各走唯一后端：默认部署只提交 SDM SQL，显式 DataFusion 部署只调
用发布行集；不支持、401、403、502、漂移、撤权与客户端改写都不调用另一实现、
不交付部分结果。配置切换仅在重启后生效。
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
    QUERY_PATH,
    SRC,
    QueryFixtureServer,
    build_rowset,
)
from vs_sdm_05_harness import SERVE_ORIGIN, SERVE_PORT, SNAPSHOT_BASIS, TEST_TOKEN_VALUE, StubSqlWriter
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CHECKSUM,
    COMPANION_CODE,
    COMPANION_QUERY_PATH,
    COMPANION_VERSION,
    JOIN_INNER_SQL,
    build_companion_entry,
    build_companion_rowset,
    companion_protocol,
)
from vs_sdm_07_harness import (
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_VIEW_ID,
    QUERY_VALUE,
    ContractRecordingServer,
    admit_named_source_in_dynamo,
    build_named_entry,
    named_protocol_doc,
    stub_replay_admission,
    write_named_serve_config,
    write_named_trust_files,
)
from sdm_connector.execution_backend import DATAFUSION_BACKEND_NAME, DataFusionEngine
from sdm_connector.readiness import (
    READY_FLAG_FIELD,
    ActivationCoordinator,
    BindingManifest,
    ConnectorRegistry,
    ReadinessRecordStore,
    VersionManifest,
)
from sdm_connector.sql_pushdown import SDM_BACKEND_NAME, SdmPushdownEngine
from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime, load_sql_serve_config

pytestmark = pytest.mark.unit

SQL_PATH = "/v1/console/views/execute-sql"
NAMED_VERSION = "v3"
DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
SOURCES_TABLE = "test-sdm-13-routing"
NAMED_COLUMNS = DETAIL_COLUMNS
JOIN_COLUMNS = ("id", "materials_id", "materials_name")
CONSOLE_PROTOCOL_PATHS = (
    f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol",
    f"/v1/console/views/{COMPANION_CODE}/api-protocol",
)


def config_payload(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    """The minimal serve configuration payload one load call needs."""
    payload: dict[str, Any] = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelCode": NAMED_CODE,
        "registryPath": str(tmp_path / "registry.json"),
        "versionManifestPath": str(tmp_path / "versions.json"),
        "bindingManifestPath": str(tmp_path / "bindings.json"),
        "readinessStorePath": str(tmp_path / "readiness.json"),
        "snapshotBasis": SNAPSHOT_BASIS,
    }
    payload.update(overrides)
    return payload


def write_config(tmp_path: Path, payload: dict[str, Any]) -> Path:
    """One serve configuration file over the given payload."""
    path = tmp_path / "serve-config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def prepare_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process environment one factory assembly needs."""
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
        "configuration": json.dumps({"connectorFunctionArn": ARN, "databaseName": DATABASE, "tableFilter": ""}),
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


def prepare_assembly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server_endpoint: str,
    *,
    entry: dict[str, Any],
    companion_entry: dict[str, Any] | None = None,
    federation_models: tuple[str, ...] = (),
    scope_columns: dict[str, tuple[str, ...]] | None = None,
    **config_kwargs: Any,
) -> tuple[dict[str, Path], Any]:
    """The trust files, serve config and parser args one assembly replays over."""
    paths = write_named_trust_files(
        tmp_path, server_endpoint, entry, approved=DETAIL_GRANT, companion_entry=companion_entry
    )
    if scope_columns is None:
        scope_columns = {NAMED_CODE: DETAIL_GRANT, **{code: COMPANION_APPROVED for code in federation_models}}
    config_path = write_named_serve_config(
        tmp_path, paths, federation_models=federation_models, scope_columns=scope_columns, **config_kwargs
    )
    stub_replay_admission(monkeypatch)
    return paths, build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])


def admitted_assembly(paths: dict[str, Path], args: Any, codes: tuple[str, ...]) -> Any:
    """The real factory build inside the moto-backed admission context."""
    from moto import mock_aws

    with mock_aws():
        admit_named_source_in_dynamo(SOURCES_TABLE)
        activate_models(paths, codes)
        return build_sql_serve_runtime(args)


def strategy_of(app: Any) -> Any:
    """The assembled SdmSqlStrategy behind the orchestrator's tier."""
    return app._deps.orchestrator._structured_query_tier._strategies[0]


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


def sql_payload(**option_overrides: Any) -> dict[str, Any]:
    """The payload shape the MCP execute_query forwards for a pinned SQL request."""
    options: dict[str, Any] = {"strategy": "nl_to_sql", "tierOverride": 2, "mode": "standard"}
    options.update(option_overrides)
    return {"query": "按物料明细列出材料需求", "namespace": NS, "options": options}


def paged_reads(server: Any, path: str) -> list[dict[str, Any]]:
    """The recorded GET requests that hit one model's paged query path."""
    return [request for request in server.served_paths() if request.get("path") == path and "method" not in request]


def sql_submissions(server: QueryFixtureServer) -> list[dict[str, Any]]:
    """The recorded POST requests the fixture server received."""
    return [request for request in server.served_paths() if request.get("method") == "POST"]


def start_fixture_server(*, companion: bool = False) -> QueryFixtureServer:
    """A loopback fixture server whose live protocol reads match the trust files.

    The 04 fixture document predates the published-code contract, so the
    protocol route is replaced by the manifest-consistent document; the paged
    query route stays the harness's own.
    """
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(2)
    server.httpd.routes[f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"] = ("api-protocol", named_protocol_doc())
    if companion:
        server.httpd.routes[f"/v1/console/views/{COMPANION_CODE}/api-protocol"] = (
            "api-protocol",
            companion_protocol(),
        )
    return server


def project_rows(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> list[dict[str, Any]]:
    """Envelope rows carrying exactly the declared columns."""
    return [{column: row[column] for column in columns} for row in rows]


class SqlService:
    """A record-type SDM SQL service: one canned answer per call, request-recorded."""

    def __init__(self, payload: dict[str, Any], *, status: int = 200) -> None:
        self.requests: list[dict[str, Any] | None] = []
        self._payload = payload
        self._status = status

    def attach(self, server: QueryFixtureServer, path: str = SQL_PATH) -> None:
        server.httpd.sql_routes[path] = self.handle

    def handle(self, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        self.requests.append(body)
        return self._status, self._payload


class EchoingSqlService(SqlService):
    """The service echoes the submission's own participant bindings back."""

    def __init__(self, payload: dict[str, Any], *, drift_version: str | None = None, status: int = 200) -> None:
        super().__init__(payload, status=status)
        self._drift_version = drift_version

    def handle(self, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        self.requests.append(body)
        bindings = (body or {}).get("participants", [])
        if self._drift_version is not None:
            bindings = [dict(participant, publishedVersion=self._drift_version) for participant in bindings]
        payload = dict(self._payload)
        payload["participants"] = bindings
        return self._status, payload


def sql_envelope(columns: tuple[str, ...], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The record-type result envelope minus the echo, which the service supplies."""
    return {
        "columns": list(columns),
        "columnTypes": {column: "Utf8" for column in columns},
        "rows": rows,
        "hasMore": False,
    }


@pytest.fixture
def replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_env(monkeypatch)


class TestExecutionBackendConfig:
    """任务 1.1 — executionBackend 的取值矩阵在配置加载处收口。"""

    def test_an_omitted_field_defaults_to_sdm(self, tmp_path: Path) -> None:
        config = load_sql_serve_config(write_config(tmp_path, config_payload(tmp_path, sqlQueryPath=SQL_PATH)))
        assert config.execution_backend == SDM_BACKEND_NAME
        assert config.sql_query_path == SQL_PATH

    def test_the_explicit_sdm_name_matches_the_default(self, tmp_path: Path) -> None:
        payload = config_payload(tmp_path, executionBackend=SDM_BACKEND_NAME, sqlQueryPath=SQL_PATH)
        config = load_sql_serve_config(write_config(tmp_path, payload))
        assert config.execution_backend == SDM_BACKEND_NAME

    def test_a_whitespace_padded_name_is_accepted_and_stripped(self, tmp_path: Path) -> None:
        payload = config_payload(tmp_path, executionBackend=" sdm ", sqlQueryPath=SQL_PATH)
        config = load_sql_serve_config(write_config(tmp_path, payload))
        assert config.execution_backend == SDM_BACKEND_NAME

    def test_datafusion_needs_no_sql_path(self, tmp_path: Path) -> None:
        config = load_sql_serve_config(
            write_config(tmp_path, config_payload(tmp_path, executionBackend=DATAFUSION_BACKEND_NAME))
        )
        assert config.execution_backend == DATAFUSION_BACKEND_NAME
        assert config.sql_query_path == ""

    def test_sdm_without_the_sql_path_refuses_the_load(self, tmp_path: Path) -> None:
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(write_config(tmp_path, config_payload(tmp_path)))

    def test_datafusion_with_a_malformed_sql_path_still_refuses(self, tmp_path: Path) -> None:
        payload = config_payload(
            tmp_path, executionBackend=DATAFUSION_BACKEND_NAME, sqlQueryPath="https://elsewhere/execute-sql"
        )
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(write_config(tmp_path, payload))

    @pytest.mark.parametrize(
        "raw",
        [None, "", "   ", 42, True, ["sdm"], {"backend": SDM_BACKEND_NAME}, "legacy-engine", "SDM", "DataFusion"],
    )
    def test_an_invalid_value_refuses_the_load(self, tmp_path: Path, raw: Any) -> None:
        payload = config_payload(tmp_path, executionBackend=raw, sqlQueryPath=SQL_PATH)
        with pytest.raises(SqlServeConfigError, match="executionBackend"):
            load_sql_serve_config(write_config(tmp_path, payload))


class TestStartupBackendBinding:
    """任务 1.2 — 启动恰好绑定一个后端构造函数，未选后端不要求其专用配置。"""

    def test_the_explicit_sdm_assembly_binds_one_pushdown_factory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        server = ContractRecordingServer(row_count=2, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                execution_backend=SDM_BACKEND_NAME,
                sql_query_path=SQL_PATH,
            )
            app = admitted_assembly(paths, args, (NAMED_CODE,))
        finally:
            server.close()
        factory = strategy_of(app)._backend_factory
        assert factory is not None
        assert isinstance(factory(), SdmPushdownEngine)

    def test_the_datafusion_assembly_needs_no_sql_service_configuration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        server = ContractRecordingServer(row_count=2, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                execution_backend=DATAFUSION_BACKEND_NAME,
            )
            app = admitted_assembly(paths, args, (NAMED_CODE,))
        finally:
            server.close()
        factory = strategy_of(app)._backend_factory
        assert factory is not None
        assert isinstance(factory(), DataFusionEngine)


class TestDefaultRouting:
    """任务 2.1 — 默认部署（省略 executionBackend）只提交 SDM SQL。"""

    async def _named_replay(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        service: SqlService,
        *,
        writer: str = DETAIL_SQL,
        **config_kwargs: Any,
    ) -> tuple[QueryFixtureServer, dict[str, Any]]:
        """One full replay over the named model: build, invoke, return the body."""
        from moto import mock_aws

        server = start_fixture_server()
        service.attach(server)
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                sql_query_path=SQL_PATH,
                **config_kwargs,
            )
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy_of(app)._sql_generator = StubSqlWriter(writer)
                body = serve_body(await invoke(app, sql_payload()))
        finally:
            server.close()
        return server, body

    async def _federated_replay(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service: SqlService
    ) -> tuple[QueryFixtureServer, dict[str, Any]]:
        """One full replay over the approved join: build, invoke, return the body."""
        from moto import mock_aws

        server = start_fixture_server(companion=True)
        service.attach(server)
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                companion_entry=build_companion_entry(),
                federation_models=(COMPANION_CODE,),
                sql_query_path=SQL_PATH,
            )
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE, COMPANION_CODE))
                app = build_sql_serve_runtime(args)
                strategy_of(app)._sql_generator = StubSqlWriter(JOIN_INNER_SQL)
                body = serve_body(await invoke(app, sql_payload()))
        finally:
            server.close()
        return server, body

    async def test_the_default_deployment_submits_the_single_table_sql_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        service = EchoingSqlService(sql_envelope(NAMED_COLUMNS, project_rows(build_rowset(2), NAMED_COLUMNS)))
        server, body = await self._named_replay(tmp_path, monkeypatch, service)
        assert len(body["result"]["resultRows"]) == 2
        assert len(service.requests) == 1  # exactly one whole-plan SQL submission
        submitted = service.requests[0]
        assert submitted is not None
        assert submitted["statement"].upper().startswith("SELECT")
        assert submitted["participants"] == [
            {"code": NAMED_CODE, "publishedVersion": NAMED_VERSION, "snapshot": SNAPSHOT_BASIS}
        ]
        assert paged_reads(server, QUERY_PATH) == []  # no model rowset was ever read

    async def test_the_default_deployment_submits_the_approved_join_sql_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        join_rows = [
            {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
            {"id": 2, "materials_id": "M-0001", "materials_name": "螺栓"},
        ]
        service = EchoingSqlService(sql_envelope(JOIN_COLUMNS, join_rows))
        server, body = await self._federated_replay(tmp_path, monkeypatch, service)
        assert len(body["result"]["resultRows"]) == 2
        assert len(service.requests) == 1  # one whole-plan submission over both models
        submitted = service.requests[0]
        assert submitted is not None
        assert "S00018M" in submitted["statement"]  # the companion relation rides its published code
        assert {binding["code"] for binding in submitted["participants"]} == {NAMED_CODE, COMPANION_CODE}
        assert submitted["participants"][1]["publishedVersion"] == COMPANION_VERSION
        assert paged_reads(server, QUERY_PATH) == []  # no primary rowset read
        assert paged_reads(server, COMPANION_QUERY_PATH) == []  # no companion rowset read

    @pytest.mark.parametrize(
        ("service_kwargs", "expected_error"),
        [
            ({"status": 401}, "DataSourceUnavailableError"),
            ({"status": 403}, "DataSourceUnavailableError"),
            ({"status": 502}, "DataSourceUnavailableError"),
            ({"drift_version": "v2"}, "DataSourceUnavailableError"),
        ],
    )
    async def test_a_failed_submission_never_falls_back_to_the_rowset_api(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        replay_env: None,
        service_kwargs: dict[str, Any],
        expected_error: str,
    ) -> None:
        service = EchoingSqlService(
            sql_envelope(NAMED_COLUMNS, project_rows(build_rowset(2), NAMED_COLUMNS)), **service_kwargs
        )
        server, body = await self._named_replay(tmp_path, monkeypatch, service)
        assert body["error"] == expected_error
        assert "result" not in body  # no partial result is delivered
        assert service.requests  # the submission was made and its failure is final
        statements = {(request or {}).get("statement", "") for request in service.requests}
        assert len(statements) == 1  # every attempt resubmits the same whole plan
        assert paged_reads(server, QUERY_PATH) == []  # the rowset API was never tried

    async def test_an_unsupported_statement_refuses_before_any_submission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        service = EchoingSqlService(sql_envelope(("digest",), [{"digest": "x"}]))
        unsupported = f"SELECT MD5(materials_name) AS digest FROM {DATABASE}.item_material_requirement ORDER BY id"
        server, body = await self._named_replay(tmp_path, monkeypatch, service, writer=unsupported)
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert service.requests == []  # the refusal is pre-freeze: zero submissions
        assert paged_reads(server, QUERY_PATH) == []  # and zero rowset reads

    async def test_a_client_cannot_rewrite_the_backend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        service = EchoingSqlService(sql_envelope(NAMED_COLUMNS, project_rows(build_rowset(2), NAMED_COLUMNS)))
        from moto import mock_aws

        server = start_fixture_server()
        service.attach(server)
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                sql_query_path=SQL_PATH,
            )
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy_of(app)._sql_generator = StubSqlWriter(DETAIL_SQL)
                body = serve_body(await invoke(app, sql_payload(executionBackend=DATAFUSION_BACKEND_NAME)))
        finally:
            server.close()
        assert body["error"] == "ValidationError"
        assert service.requests == []  # the refused request never reached the SQL service
        assert paged_reads(server, QUERY_PATH) == []

    async def test_a_withdrawn_grant_refuses_before_any_submission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        service = EchoingSqlService(sql_envelope(NAMED_COLUMNS, project_rows(build_rowset(2), NAMED_COLUMNS)))
        from moto import mock_aws

        server = start_fixture_server()
        service.attach(server)
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
            config_path = write_named_serve_config(
                tmp_path, paths, sql_query_path=SQL_PATH, scope_columns={NAMED_CODE: DETAIL_GRANT}
            )
            args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                (tmp_path / "subject-scope-store.json").write_text(json.dumps({NS: {}}), encoding="utf-8")
                body = serve_body(await invoke(app, sql_payload()))
        finally:
            server.close()
        assert body["error"] == "AccessDeniedError"
        assert "result" not in body
        assert service.requests == []  # the withdrawal precedes any submission
        assert paged_reads(server, QUERY_PATH) == []


class TestExplicitDataFusionRouting:
    """任务 2.1 — 显式 DataFusion 部署只调用发布行集 API。"""

    async def test_the_explicit_deployment_serves_the_single_table_from_the_rowset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = start_fixture_server()  # no SQL service is attached at all
        try:
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                execution_backend=DATAFUSION_BACKEND_NAME,
            )
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy_of(app)._sql_generator = StubSqlWriter(DETAIL_SQL)
                body = serve_body(await invoke(app, sql_payload()))
        finally:
            server.close()
        assert len(body["result"]["resultRows"]) == 2  # the page rowset served the request
        assert paged_reads(server, QUERY_PATH)  # the rowset API was read
        assert not sql_submissions(server)  # and no SQL submission was attempted

    async def test_the_explicit_deployment_serves_the_join_from_the_rowsets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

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
            paths, args = prepare_assembly(
                tmp_path,
                monkeypatch,
                server.endpoint,
                entry=build_named_entry(server.endpoint),
                companion_entry=build_companion_entry(),
                federation_models=(COMPANION_CODE,),
                execution_backend=DATAFUSION_BACKEND_NAME,
            )
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE, COMPANION_CODE))
                app = build_sql_serve_runtime(args)
                strategy_of(app)._sql_generator = StubSqlWriter(JOIN_INNER_SQL)
                body = serve_body(await invoke(app, sql_payload()))
        finally:
            server.close()
        rows = body["result"]["resultRows"]
        assert len(rows) == 2  # M-0001 carries two companion rows; M-0002 has none
        assert {row["materials_name"] for row in rows} == {"螺栓"}
        assert paged_reads(server, QUERY_PATH)  # both rowset APIs served the join
        assert paged_reads(server, COMPANION_QUERY_PATH)
        assert not sql_submissions(server)


class TestSwitchAndRestart:
    """任务 2.2 — 配置切换仅在重启后生效，新后端仍须满足其必需配置。"""

    def test_a_restarted_assembly_picks_up_the_new_backend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = ContractRecordingServer(row_count=2, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_a = write_named_serve_config(
            tmp_path, paths, execution_backend=DATAFUSION_BACKEND_NAME, scope_columns={NAMED_CODE: DETAIL_GRANT}
        )
        args_a = build_parser().parse_args(["--config", str(config_a), "--port", str(SERVE_PORT)])
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app_a = build_sql_serve_runtime(args_a)
                assert isinstance(strategy_of(app_a)._backend_factory(), DataFusionEngine)
                config_b = write_named_serve_config(
                    tmp_path, paths, sql_query_path=SQL_PATH, scope_columns={NAMED_CODE: DETAIL_GRANT}
                )
                args_b = build_parser().parse_args(["--config", str(config_b), "--port", str(SERVE_PORT)])
                app_b = build_sql_serve_runtime(args_b)
        finally:
            server.close()
        assert isinstance(strategy_of(app_b)._backend_factory(), SdmPushdownEngine)
        assert isinstance(strategy_of(app_a)._backend_factory(), DataFusionEngine)  # the running instance is untouched

    def test_a_restart_to_sdm_without_its_sql_path_refuses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = ContractRecordingServer(row_count=2, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_a = write_named_serve_config(
            tmp_path, paths, sql_query_path=SQL_PATH, scope_columns={NAMED_CODE: DETAIL_GRANT}
        )
        args_a = build_parser().parse_args(["--config", str(config_a), "--port", str(SERVE_PORT)])
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app_a = build_sql_serve_runtime(args_a)
                config_b = write_named_serve_config(tmp_path, paths, scope_columns={NAMED_CODE: DETAIL_GRANT})
                args_b = build_parser().parse_args(["--config", str(config_b), "--port", str(SERVE_PORT)])
                with pytest.raises(SqlServeConfigError) as refused:
                    build_sql_serve_runtime(args_b)
        finally:
            server.close()
        assert "sqlQueryPath" in str(refused.value)
        assert isinstance(strategy_of(app_a)._backend_factory(), SdmPushdownEngine)  # the running instance is untouched
        assert not server.served_paths()  # the refused restart never went upstream


class TestNoPathAssembly:
    """A deployment without the connector binding makes zero upstream requests."""

    def test_a_missing_binding_never_starts_and_never_reaches_upstream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        from sdm_connector.registry import RegistryConfigError

        server = start_fixture_server()
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
            config_path = write_named_serve_config(tmp_path, paths, sql_query_path=SQL_PATH)
            args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                paths["registry"].unlink()  # the connector registry is gone before startup
                with pytest.raises(RegistryConfigError):
                    build_sql_serve_runtime(args)
        finally:
            server.close()
        assert not server.served_paths()  # the failed assembly never went upstream
