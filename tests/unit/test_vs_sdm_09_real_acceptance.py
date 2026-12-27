# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-09 — 任务 1.1-1.2：同装配前置回放、受控验收入口与真实放行证据。

任务 1.1 在同一装配上重放前置边界：同一批信任文件接受两种查询凭据模式，
异名 ID、越表查询与撤权主体在业务读取前拒绝，审计留下逐请求归属。任务
1.2 交付 EP9.2 的受控验收入口与 ReleaseEvidenceGate：无证据关闭、仅夹具
证据不可替代，过期、换版、换摘要、换部署与超范围证据全部拒绝，撤回立即
生效；验收入口绑定主体与候选版本，工具参数无法切换模式。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

# isort: off

# The harnesses put deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_04_harness import (
    ARN,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    METADATA_VALUE,
    NS,
    QUERY_VALUE,
    SRC,
)
from vs_sdm_05_harness import SERVE_ORIGIN, SERVE_PORT, TEST_TOKEN_VALUE, StubSqlWriter
from vs_sdm_07_harness import (
    API_KEY_VALUE,
    NAMED_CODE,
    REPLAY_SUBJECT,
    ContractRecordingServer,
    admit_named_source_in_dynamo,
    build_named_entry,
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
from sdm_connector.release_evidence import (
    REAL_EVIDENCE_SOURCE,
    ReleaseEvidenceGate,
    ReleaseEvidenceStore,
    ReleaseEvidenceUnavailable,
)
from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime

pytestmark = pytest.mark.unit

SOURCES_TABLE = "test-sdm-09-acceptance"
DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
FOREIGN_TABLE_SQL = "SELECT materials_name FROM sdm_gz.unrelated_table ORDER BY id"
EVIDENCE_KEY = f"{NS}/{SRC}/{NAMED_CODE}"


def prepare_env(monkeypatch: pytest.MonkeyPatch, query_credential: str = QUERY_VALUE) -> None:
    """The process environment one factory replay needs."""
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
    monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", query_credential)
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


def sql_payload(namespace: str = NS, **extra_options: Any) -> dict[str, Any]:
    """The payload shape the MCP execute_query forwards for a pinned SQL request."""
    options: dict[str, Any] = {"strategy": "nl_to_sql", "tierOverride": 2, "mode": "standard"}
    options.update(extra_options)
    return {"query": "按物料明细列出材料需求", "namespace": namespace, "options": options}


def write_release_evidence(tmp_path: Path, paths: dict[str, Path], *, code: str = NAMED_CODE, **overrides: Any) -> None:
    """The evidence entry copied from the activated readiness record, then mutated."""
    record = json.loads((paths["readiness"]).read_text(encoding="utf-8"))["entries"][f"{NS}/{SRC}/{code}"]
    fingerprint = record["fingerprint"]
    entry: dict[str, Any] = {
        "publishedVersion": record["publishedVersion"],
        "contractDigest": fingerprint["contractDigest"],
        "release": fingerprint["release"],
        "approvedColumns": list(fingerprint["approvedColumns"]),
        "evidenceSource": REAL_EVIDENCE_SOURCE,
        "recordedAt": record["recordedAt"],
        "expiresAt": "2099-12-31",
    }
    entry.update(overrides)
    (tmp_path / "release-evidence.json").write_text(json.dumps({f"{NS}/{SRC}/{code}": entry}), encoding="utf-8")


def audit_records(audit_jsonl: Path) -> list[dict[str, Any]]:
    """The audit trail one replay wrote so far."""
    return [json.loads(line) for line in audit_jsonl.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def audit_jsonl(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


class TestPremiseReplay:
    """任务 1.1 — the premise boundaries replay through one assembly."""

    @staticmethod
    @contextmanager
    def assembly(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        audit_jsonl: Path,
        *,
        home: Path | None = None,
        config_kwargs: dict[str, Any] | None = None,
        sql: str = DETAIL_SQL,
        query_credential: str = QUERY_VALUE,
    ) -> Iterator[tuple[Any, ContractRecordingServer, dict[str, Path]]]:
        """The admitted serve runtime over one named-code trust chain.

        The dispatch re-reads admission state per request, so the whole
        request lifetime stays inside the moto block.
        """
        from moto import mock_aws

        prepare_env(monkeypatch, query_credential=query_credential)
        home = home or tmp_path
        server = ContractRecordingServer(row_count=2)
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(home, server.endpoint, entry, approved=DETAIL_GRANT)
            config_path = write_named_serve_config(
                home,
                paths,
                execution_backend="datafusion",
                scope_columns={NAMED_CODE: DETAIL_GRANT},
                **(config_kwargs or {}),
            )
            args = build_parser().parse_args(
                ["--config", str(config_path), "--port", str(SERVE_PORT), "--audit-jsonl", str(audit_jsonl)]
            )
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                app = build_sql_serve_runtime(args)
                app._deps.orchestrator._structured_query_tier._strategies[0]._sql_generator = StubSqlWriter(sql)
                yield app, server, paths
        finally:
            server.close()

    async def test_both_query_credential_modes_deliver_through_the_same_assembly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl) as (app, server, _paths):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2
            bearer_request = server.business_requests()[0]
            assert bearer_request["authorization"] == f"Bearer {QUERY_VALUE}"
            assert bearer_request["api_key"] == ""
        # The second mode rebuilds over the same trust chain shape with an
        # api-key deployment: same assembly, different credential transport.
        home = tmp_path / "api-key"
        home.mkdir()
        with self.assembly(
            home,
            monkeypatch,
            audit_jsonl,
            home=home,
            config_kwargs={"query_auth_mode": "api_key"},
            query_credential=API_KEY_VALUE,
        ) as (
            app,
            server,
            _paths,
        ):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2
            key_request = server.business_requests()[0]
            assert key_request["api_key"] == API_KEY_VALUE
            assert key_request["authorization"] == ""  # the API key never travels via Authorization

    async def test_an_alias_data_source_refuses_before_any_business_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload(dataSourceId="src-alias")))
            assert body["error"] == "ValidationError"
            assert server.business_requests() == []  # the alias never reached the approved origin
        records = audit_records(audit_jsonl)
        assert [record["outcome"] for record in records] == ["error"]
        assert records[0]["stage"] == "payload"
        assert records[0]["requestId"]

    async def test_a_query_beyond_the_approved_model_refuses_before_any_business_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        # The writer emits SQL over a table the deployment never approved:
        # the firewall refuses before the plan executes.
        with self.assembly(tmp_path, monkeypatch, audit_jsonl, sql=FOREIGN_TABLE_SQL) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert server.business_requests() == []

    async def test_a_withdrawn_subject_refuses_with_zero_new_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl) as (app, server, _paths):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2
            # Serve-level withdrawal: the scope store re-reads per lookup.
            (tmp_path / "subject-scope-store.json").write_text(json.dumps({NS: {}}), encoding="utf-8")
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert len(server.business_requests()) == 1  # the withdrawal produced zero new reads


class TestReleaseEvidenceGate:
    """任务 1.2 — the gate unit matrix over one readiness record."""

    @staticmethod
    def record() -> dict[str, Any]:
        return {
            "publishedVersion": "v3",
            "fingerprint": {
                "contractDigest": "digest-1",
                "release": "release-1",
                "approvedColumns": ["id", "materials_name"],
            },
        }

    @staticmethod
    def store(tmp_path: Path, overrides: dict[str, Any] | None = None, raw: Any = None) -> ReleaseEvidenceStore:
        if raw is None:
            entry: dict[str, Any] = {
                "publishedVersion": "v3",
                "contractDigest": "digest-1",
                "release": "release-1",
                "approvedColumns": ["id", "materials_name", "requirement_qty"],
                "evidenceSource": REAL_EVIDENCE_SOURCE,
                "recordedAt": "2026-12-27T00:00:00+00:00",
                "expiresAt": "2099-12-31",
            }
            entry.update(overrides or {})
            raw = {EVIDENCE_KEY: entry}
        path = tmp_path / "release-evidence.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return ReleaseEvidenceStore(path)

    def test_valid_evidence_covers_the_verified_record(self, tmp_path: Path) -> None:
        ReleaseEvidenceGate(self.store(tmp_path)).verify(NS, SRC, NAMED_CODE, self.record())

    def test_missing_or_malformed_evidence_closes_the_binding(self, tmp_path: Path) -> None:
        gate = ReleaseEvidenceGate(self.store(tmp_path, raw={}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-missing"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-missing"):
            absent = ReleaseEvidenceGate(ReleaseEvidenceStore(tmp_path / "absent.json"))
            absent.verify(NS, SRC, NAMED_CODE, self.record())

    def test_fixture_only_evidence_never_replaces_a_real_comparison(self, tmp_path: Path) -> None:
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"evidenceSource": "fixture-replay"}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-source"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())

    def test_expired_evidence_closes_the_binding(self, tmp_path: Path) -> None:
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"expiresAt": "2020-01-01"}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-expired"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())

    def test_superseded_evidence_closes_the_binding(self, tmp_path: Path) -> None:
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"publishedVersion": "v2"}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-version"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"contractDigest": "drifted"}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-digest"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"release": "release-0"}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-release"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())

    def test_a_scope_beyond_the_verified_columns_closes_the_binding(self, tmp_path: Path) -> None:
        gate = ReleaseEvidenceGate(self.store(tmp_path, {"approvedColumns": ["id"]}))
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-scope"):
            gate.verify(NS, SRC, NAMED_CODE, self.record())

    def test_the_store_parses_a_column_csv_and_refuses_degenerate_columns(self, tmp_path: Path) -> None:
        csv_store = self.store(tmp_path, {"approvedColumns": "id, materials_name"})
        ReleaseEvidenceGate(csv_store).verify(NS, SRC, NAMED_CODE, self.record())
        empty = self.store(tmp_path, raw={EVIDENCE_KEY: {"approvedColumns": []}})
        with pytest.raises(ReleaseEvidenceUnavailable, match="release-evidence-missing"):
            ReleaseEvidenceGate(empty).verify(NS, SRC, NAMED_CODE, self.record())


class TestControlledAcceptanceEntry:
    """任务 1.2 — the release gate and acceptance binding on the serve path."""

    @staticmethod
    @contextmanager
    def assembly(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        audit_jsonl: Path,
        *,
        home: Path | None = None,
        evidence: Callable[[dict[str, Path]], None] | None = None,
        config_kwargs: dict[str, Any] | None = None,
        sql: str = DETAIL_SQL,
    ) -> Iterator[tuple[Any, ContractRecordingServer, dict[str, Path]]]:
        """The admitted serve runtime; ``evidence`` writes after activation."""
        from moto import mock_aws

        prepare_env(monkeypatch)
        home = home or tmp_path
        server = ContractRecordingServer(row_count=2)
        try:
            entry = build_named_entry(server.endpoint)
            paths = write_named_trust_files(home, server.endpoint, entry, approved=DETAIL_GRANT)
            evidence_kwargs: dict[str, Any] = {}
            if evidence is not None:
                evidence_kwargs["release_evidence_path"] = str(home / "release-evidence.json")
                (home / "release-evidence.json").write_text("{}", encoding="utf-8")
            config_path = write_named_serve_config(
                home,
                paths,
                execution_backend="datafusion",
                scope_columns={NAMED_CODE: DETAIL_GRANT},
                **{**(config_kwargs or {}), **evidence_kwargs},
            )
            args = build_parser().parse_args(
                ["--config", str(config_path), "--port", str(SERVE_PORT), "--audit-jsonl", str(audit_jsonl)]
            )
            stub_replay_admission(monkeypatch)
            with mock_aws():
                admit_named_source_in_dynamo(SOURCES_TABLE)
                activate_models(paths, (NAMED_CODE,))
                if evidence is not None:
                    evidence(paths)
                app = build_sql_serve_runtime(args)
                app._deps.orchestrator._structured_query_tier._strategies[0]._sql_generator = StubSqlWriter(sql)
                yield app, server, paths
        finally:
            server.close()

    async def test_a_loopback_instance_without_release_evidence_keeps_querying(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl) as (app, server, _paths):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2  # loopback stacks keep the existing semantics (OCP)

    async def test_an_evidence_less_binding_closes_queries_with_zero_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl, evidence=lambda paths: None) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert server.business_requests() == []
        records = audit_records(audit_jsonl)
        assert [record["outcome"] for record in records] == ["error"]
        assert records[0]["stage"] == "dispatch"

    @pytest.mark.parametrize(
        ("overrides",),
        [
            ({"evidenceSource": "fixture-replay"},),
            ({"expiresAt": "2020-01-01"},),
            ({"publishedVersion": "v2"},),
            ({"contractDigest": "drifted"},),
            ({"release": "release-0"},),
            ({"approvedColumns": ["id"]},),
        ],
    )
    async def test_unusable_evidence_closes_queries_with_zero_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path, overrides: dict[str, Any]
    ) -> None:
        evidence = partial(write_release_evidence, tmp_path, **overrides)
        with self.assembly(tmp_path, monkeypatch, audit_jsonl, evidence=evidence) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert server.business_requests() == []

    async def test_valid_evidence_delivers_and_withdrawal_lands_immediately(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl, evidence=partial(write_release_evidence, tmp_path)) as (
            app,
            server,
            _paths,
        ):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2
            (tmp_path / "release-evidence.json").write_text("{}", encoding="utf-8")
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert len(server.business_requests()) == 1  # the withdrawal produced zero new reads

    async def test_the_acceptance_entry_serves_only_the_bound_subject_and_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(
            tmp_path,
            monkeypatch,
            audit_jsonl,
            config_kwargs={"acceptance_subject": REPLAY_SUBJECT, "acceptance_candidate_version": "v3"},
        ) as (app, server, _paths):
            rows = serve_body(await invoke(app, sql_payload()))["result"]["resultRows"]
            assert len(rows) == 2  # the bound subject on the bound candidate version
        other = tmp_path / "other-subject"
        other.mkdir()
        with self.assembly(
            other,
            monkeypatch,
            audit_jsonl,
            home=other,
            config_kwargs={"acceptance_subject": "user-other", "acceptance_candidate_version": "v3"},
        ) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert server.business_requests() == []
        drifted = tmp_path / "other-version"
        drifted.mkdir()
        with self.assembly(
            drifted,
            monkeypatch,
            audit_jsonl,
            home=drifted,
            config_kwargs={"acceptance_subject": REPLAY_SUBJECT, "acceptance_candidate_version": "v2"},
        ) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload()))
            assert body["error"] == "AccessDeniedError"
            assert server.business_requests() == []

    async def test_tool_parameters_cannot_select_an_acceptance_identity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_jsonl: Path
    ) -> None:
        with self.assembly(tmp_path, monkeypatch, audit_jsonl) as (app, server, _paths):
            body = serve_body(await invoke(app, sql_payload(acceptanceSubject=REPLAY_SUBJECT)))
            assert body["error"] == "ValidationError"
            assert server.business_requests() == []


def test_acceptance_fields_are_inseparable(tmp_path: Path) -> None:
    entry = build_named_entry("http://127.0.0.1:9")
    paths = write_named_trust_files(tmp_path, "http://127.0.0.1:9", entry, approved=DETAIL_GRANT)
    config_path = write_named_serve_config(
        tmp_path, paths, execution_backend="datafusion", acceptance_subject=REPLAY_SUBJECT
    )
    args = build_parser().parse_args(["--config", str(config_path), "--port", str(SERVE_PORT)])
    with pytest.raises(SqlServeConfigError, match="configured together"):
        build_sql_serve_runtime(args)
