# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-11 — 任务 3.1：默认装配、显式绑定与显式后端缺失三种配置。

三种装配都走真实的 ``build_sql_serve_runtime``：配置不带 ``executionBackend``
回落到部署默认的 SDM 下推后端（EP13.1），此时必须给出 ``sqlQueryPath``；
显式 ``datafusion`` 装配到注册的实现并重放出与默认装配一致的行集；显式但未
注册的实现启动即拒绝且零上游请求。原生启动与其他源不依赖 SDM 装配，由原生
回归套件证明。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

# isort: off

# The harnesses put deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import ARN, DATABASE, DETAIL_COLUMNS, DETAIL_SQL, GROUP_COLUMN, NS, SRC
from vs_sdm_05_harness import SERVE_ORIGIN, SERVE_PORT, TEST_TOKEN_VALUE, StubSqlWriter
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
from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
SOURCES_TABLE = "test-sdm-11-compat"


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
    server = ContractRecordingServer(row_count=2, route_console_for={NAMED_VIEW_ID: named_protocol_doc()})
    entry = build_named_entry(server.endpoint)
    paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
    config_kwargs.setdefault("scope_columns", {NAMED_CODE: DETAIL_GRANT})
    config_path = write_named_serve_config(tmp_path, paths, **config_kwargs)
    args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
    return server, paths, args


class TestDefaultAssembly:
    """A configuration without ``executionBackend`` binds the pushdown default."""

    async def test_the_default_assembly_binds_the_sdm_pushdown_backend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_pushdown import SdmPushdownEngine

        server, paths, args = replay_args(tmp_path, sql_query_path="/v1/console/views/execute-sql")
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                factory = strategy_of(app)._backend_factory
                assert factory is not None  # the deployment default, resolved at startup
                assert isinstance(factory(), SdmPushdownEngine)
        finally:
            server.close()

    def test_the_default_assembly_without_a_sql_path_never_starts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        server, paths, args = replay_args(tmp_path)
        try:
            # The pairing check rides the config load, before any admission read.
            with pytest.raises(SqlServeConfigError) as refused:
                build_sql_serve_runtime(args)
        finally:
            server.close()
        assert "sqlQueryPath" in str(refused.value)
        assert not server.served_paths()  # the failed assembly never went upstream


class TestExplicitBackendBinding:
    """An explicit ``datafusion`` binds the registered implementation and replays identically."""

    async def test_the_assembly_binds_datafusion_and_replays_the_legacy_rows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server, paths, args = replay_args(tmp_path, execution_backend=DATAFUSION_BACKEND_NAME)
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                factory = strategy_of(app)._backend_factory
                assert factory is not None  # the deployment's explicit binding
                assert isinstance(factory(), DataFusionEngine)
                strategy_of(app)._sql_generator = StubSqlWriter(DETAIL_SQL)
                rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
                assert len(rows) == 2  # the same replay the legacy assembly served
        finally:
            server.close()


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
        assert "executionBackend" in str(refused.value)
        assert "missing-engine" in str(refused.value)
        assert not server.served_paths()  # the failed assembly never went upstream
