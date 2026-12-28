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
the whole-plan SQL submission, federation planning — runs real.

VS-SDM-014 — every approved plan is ONE whole-plan SQL submission to the
formal SQL path on the approved origin: the single-model replay submits once
with its own participant binding, the federated JOIN submits once with both
participant bindings echoed back, and the model rowset GET path is never read
on any path. There is no session and no in-process compute.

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
from vs_sdm_04_harness import (
    ARN,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    QUERY_VALUE,
    SRC,
    SQL_PATH,
    SqlFixtureService,
    sql_envelope,
)
from vs_sdm_05_harness import SERVE_ORIGIN, SERVE_PORT, SNAPSHOT_BASIS, TEST_TOKEN_VALUE, StubSqlWriter
from vs_sdm_06_harness import (
    COMPANION_APPROVED,
    COMPANION_CODE,
    COMPANION_TABLE,
    COMPANION_VERSION,
    JOIN_INNER_SQL,
    build_companion_entry,
    companion_protocol,
)
from vs_sdm_07_harness import (
    API_KEY_VALUE,
    METADATA_REF,
    METADATA_VALUE,
    NAMED_CODE,
    NAMED_VIEW_ID,
    QUERY_REF,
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
COMPANION_QUERY_PATH = companion_protocol()["apiProtocol"]["queryPath"]
NAMED_PARTICIPANTS = [{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS}]
# The 06 harness's join_participants() echoes the 04 same-name code (S00017H); the
# named-code primary here is published as item_material_requirement.
FEDERATED_PARTICIPANTS = [
    *NAMED_PARTICIPANTS,
    {"code": COMPANION_CODE, "publishedVersion": COMPANION_VERSION, "snapshot": SNAPSHOT_BASIS},
]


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


def attach_sql_service(server: ContractRecordingServer) -> SqlFixtureService:
    """A canned SQL service on the formal path; the rowset GET path is never read."""
    service = SqlFixtureService()
    server.attach_sql_service(service.handle)
    return service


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

    async def test_the_join_replays_over_both_models_with_one_submission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = ContractRecordingServer(
            route_console_for={NAMED_VIEW_ID: named_protocol_doc(), COMPANION_CODE: companion_protocol()},
        )
        service = attach_sql_service(server)
        service.respond_default(
            200,
            sql_envelope(
                ("id", "materials_id", "materials_name"),
                [
                    {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
                    {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
                ],
                participants=FEDERATED_PARTICIPANTS,
            ),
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
                # VS-SDM-014 — the whole federated plan is ONE SQL submission
                # addressing both models by their published codes; the rowset
                # path of neither model is ever read
                submissions = server.sql_requests()
                assert len(submissions) == 1
                submission = submissions[0]
                assert submission["path"] == SQL_PATH
                assert submission["authorization"] == f"Bearer {QUERY_VALUE}"
                assert submission["api_key"] == ""
                assert submission["body"]["participants"] == [
                    {"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": SNAPSHOT_BASIS},
                    {"code": COMPANION_CODE, "publishedVersion": COMPANION_VERSION, "snapshot": SNAPSHOT_BASIS},
                ]
                assert submission["body"]["maxRows"] == 10_001  # the serve's default maxResults (10000) + 1
                statement = submission["body"]["statement"]
                assert COMPANION_TABLE in statement and NAMED_CODE in statement and DATABASE not in statement
                assert server.business_requests() == []
                assert server.business_requests(COMPANION_QUERY_PATH) == []
                assert len(service.requests) == 1
                # the credential references and version boundaries 08 and 12 consume
                assert strategy._binding.query_credential_ref == QUERY_REF
                assert strategy._binding.metadata_credential_ref == METADATA_REF
                assert strategy._manifest["publishedVersion"] == "v3"
                assert strategy._manifest["code"] == NAMED_CODE
        finally:
            server.close()

    async def test_a_service_fault_on_the_federated_plan_delivers_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        """502 on the one federated submission: controlled 502, no empty result, no rowset fallback."""
        from vs_sdm_05_harness import refusal_body

        from moto import mock_aws

        server = ContractRecordingServer(
            route_console_for={NAMED_VIEW_ID: named_protocol_doc(), COMPANION_CODE: companion_protocol()},
        )
        service = attach_sql_service(server)
        service.respond_default(502, {"message": "injected fault"})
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
                body = refusal_body(await invoke(app, sql_payload()))
                assert body["statusCode"] == 502
                assert body["error"] == "DataSourceUnavailableError"
                assert "result" not in body
                # the plan reached the approved service and the failure never fell
                # back to a rowset read or another path. The native NL→SQL shot
                # loop retries a failing plan once (max_shots=2): two submissions,
                # both to the formal SQL path, zero delivered.
                submissions = server.sql_requests()
                assert len(submissions) == 2
                assert all(submission["path"] == SQL_PATH for submission in submissions)
                assert all(submission["body"]["participants"] == FEDERATED_PARTICIPANTS for submission in submissions)
                assert server.business_requests() == []
                assert server.business_requests(COMPANION_QUERY_PATH) == []
                assert QUERY_VALUE not in json.dumps(body)
        finally:
            server.close()


class TestSingleTableApiKeyReplay:
    """The api-key deployment replays one model through the same factory."""

    async def test_the_replay_submits_once_with_the_api_key_header_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", API_KEY_VALUE)
        server = ContractRecordingServer()
        service = attach_sql_service(server)
        service.respond_default(
            200,
            sql_envelope(
                DETAIL_COLUMNS,
                [
                    {"materials_name": "材料-0001", "copy_cnt": 2, "material_necessity": True},
                    {"materials_name": "材料-0002", "copy_cnt": 2, "material_necessity": True},
                ],
                participants=NAMED_PARTICIPANTS,
            ),
        )
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(
            tmp_path,
            paths,
            query_auth_mode="api_key",
            scope_columns={NAMED_CODE: DETAIL_GRANT},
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
                # VS-SDM-014 — one SQL submission on the formal path; the API key
                # never travels via Authorization and the rowset path is never read
                submissions = server.sql_requests()
                assert len(submissions) == 1
                submission = submissions[0]
                assert submission["path"] == SQL_PATH
                assert submission["api_key"] == API_KEY_VALUE
                assert submission["authorization"] == ""
                assert submission["body"]["participants"] == NAMED_PARTICIPANTS
                assert server.business_requests() == []
                assert [entry_["path"] for entry_ in server.console_requests()] == [
                    f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"
                ]
                for request in server.console_requests():
                    assert request["authorization"] == f"Bearer {METADATA_VALUE}"
                    assert request["api_key"] == ""
                assert len(service.requests) == 1
        finally:
            server.close()


class TestDisabledExtension:
    """With the connector binding gone, startup refuses and nothing goes upstream."""

    def test_the_refusal_happens_before_any_upstream_request(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay_env: None
    ) -> None:
        from moto import mock_aws

        server = ContractRecordingServer()
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        paths["registry"].write_text(json.dumps({"connectors": {}}), encoding="utf-8")
        config_path = write_named_serve_config(tmp_path, paths)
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
