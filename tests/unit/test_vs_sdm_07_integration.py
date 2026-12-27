# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 4.1 — integration replays through the real serve factory.

The runtime assembly here is ``build_sql_serve_runtime`` itself — the registry,
version manifest, binding manifest, readiness coordinator, credential
resolver, runtime-contract validation loop and the EP7 credential providers
are all the real startup path. Only three seams stay stubbed, all
deployment-provided by design: the trusted identity seam (``build_http_identity``),
the Cedar decision seam (``build_service``) and the SQL writer seam the
deployment's LLM factory normally fills. Everything between admission and the
engine — dispatch readiness (including the sources-table read, served by moto
while the replay runs), live protocol reads per viewId, credential selection,
paged reads, federation planning, the DataFusion session — runs real.

The replay proves the handoff facts 08 and 12 consume: the shared credential
references (``sdm-metadata`` / ``sdm-query``), the per-model published-version
boundary (v3 / v1), one credential kind per outbound request, and that a
deployment without the connector binding makes zero upstream requests.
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
    API_KEY_VALUE,
    METADATA_REF,
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_SORT,
    NAMED_VIEW_ID,
    QUERY_REF,
    QUERY_VALUE,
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
from sdm_connector.registry import RegistryConfigError
from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
SOURCES_TABLE = "test-sdm-07-integration"
CONSOLE_PROTOCOL_PATHS = (
    f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol",
    f"/v1/console/views/{COMPANION_CODE}/api-protocol",
)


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


def write_federated_files(server: ContractRecordingServer, tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    """The two-model trust files and their serve configuration file."""
    entry = build_named_entry(server.endpoint)
    companion_entry = build_companion_entry()
    paths = write_named_trust_files(
        tmp_path, server.endpoint, entry, approved=DETAIL_GRANT, companion_entry=companion_entry
    )
    return (
        write_named_serve_config(
            tmp_path,
            paths,
            execution_backend="datafusion",
            federation_models=(COMPANION_CODE,),
            scope_columns={NAMED_CODE: DETAIL_GRANT, COMPANION_CODE: COMPANION_APPROVED},
        ),
        paths,
    )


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


@pytest.fixture
def replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_replay_env(monkeypatch)


class TestFederatedReplayThroughRealFactory:
    """4.1 — the single-table and companion models replay through the factory."""

    async def test_the_join_replays_over_both_models_with_shared_references(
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
        config_path, paths = write_federated_files(server, tmp_path)
        args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE, COMPANION_CODE))
                app = build_sql_serve_runtime(args)
                strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
                strategy._sql_generator = StubSqlWriter(JOIN_INNER_SQL)
                body = serve_body(await invoke(app, sql_payload()))
                rows = body["result"]["resultRows"]
                assert len(rows) == 2  # M-0001 carries two companion rows; M-0002 has none
                assert [row["id"] for row in rows] == [1, 1]  # multiplicity preserved
                assert {row["materials_name"] for row in rows} == {"螺栓"}
                # console metadata reads address each model's own trusted viewId
                assert sorted(request["path"] for request in server.console_requests()) == sorted(
                    CONSOLE_PROTOCOL_PATHS
                )
                # business reads address each approved query path with the approved facts
                primary_reads = server.business_requests(NAMED_QUERY_PATH)
                companion_reads = server.business_requests(COMPANION_QUERY_PATH)
                assert len(primary_reads) == 1 and len(companion_reads) == 1
                for request in [*primary_reads, *companion_reads]:
                    assert request["authorization"] == f"Bearer {QUERY_VALUE}"
                    assert request["api_key"] == ""
                    assert request["params"]["batch"] == SNAPSHOT_BASIS
                assert primary_reads[0]["params"]["sort"] == NAMED_SORT
                assert companion_reads[0]["params"]["sort"] == "id:asc"
                # the credential references and version boundaries 08 and 12 consume
                assert strategy._binding.query_credential_ref == QUERY_REF
                assert strategy._binding.metadata_credential_ref == METADATA_REF
                assert strategy._manifest["publishedVersion"] == "v3"
                assert strategy._manifest["code"] == NAMED_CODE
        finally:
            server.close()


class TestSingleTableApiKeyReplay:
    """The api-key deployment replays one model through the same factory."""

    async def test_the_replay_reads_with_the_api_key_header_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", API_KEY_VALUE)
        server = ContractRecordingServer(row_count=2)
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(
            tmp_path,
            paths,
            query_auth_mode="api_key",
            scope_columns={NAMED_CODE: DETAIL_GRANT},
            execution_backend="datafusion",
        )
        args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
                strategy._sql_generator = StubSqlWriter(DETAIL_SQL)
                body = serve_body(await invoke(app, sql_payload()))
                rows = body["result"]["resultRows"]
                assert len(rows) == 2
                requests = server.business_requests()
                assert len(requests) == 1
                request = requests[0]
                assert request["path"] == NAMED_QUERY_PATH
                assert request["api_key"] == API_KEY_VALUE
                assert request["authorization"] == ""  # the API key never travels via Authorization
                assert [entry_["path"] for entry_ in server.console_requests()] == [
                    f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"
                ]
        finally:
            server.close()


class TestDisabledExtension:
    """With the connector binding gone, startup refuses and nothing goes upstream."""

    def test_the_refusal_happens_before_any_upstream_request(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = ContractRecordingServer(row_count=2)
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        paths["registry"].write_text(json.dumps({"connectors": {}}), encoding="utf-8")
        config_path = write_named_serve_config(tmp_path, paths, execution_backend="datafusion")
        args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
        stub_replay_admission(monkeypatch)
        try:
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                with pytest.raises(RegistryConfigError) as refused:
                    build_sql_serve_runtime(args)
            assert "non-empty 'connectors'" in str(refused.value)
            assert server.served_paths() == []  # the disabled extension never reaches upstream
        finally:
            server.close()
