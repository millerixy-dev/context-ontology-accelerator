# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 2.1 — the selected query credential and its conflicts.

The deployment declares one query auth mode. VS-SDM-014 — the credential now
rides the ONE whole-plan SQL submission the executor makes on the formal SQL
path: the SQL client the pushdown backend wraps carries the EP7.3 provider
selected at assembly, resolves the credential per submission and sends exactly
one credential kind (``Authorization`` bearer or ``X-API-Key``). There is no
page reader and no admission-time query bearer in the trusted context any
more, so the old read-time cross-check against the context is gone with it.

Exactly one credential kind reaches each business submission, the metadata
reads keep their independent identity, an unresolvable credential refuses
before any submission (zero SQL POSTs, zero rowset reads), a 401/403 from the
SQL service never downgrades the connector to another identity or a retry with
different headers, and a deployment whose credential fails surfaces as data
source unavailability — never as access denial, never with a secret in the
message.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/shared/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    METADATA_VALUE,
    NS,
    QUERY_BEARER,
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    SQL_PATH,
    SqlFixtureService,
    make_context,
    sql_envelope,
)
from vs_sdm_05_harness import canned_detail
from vs_sdm_07_harness import (
    API_KEY_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    ContractRecordingServer,
    build_named_entry,
    make_named_executor,
)
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.query_credentials import (
    API_KEY_AUTH_MODE,
    BEARER_AUTH_MODE,
    select_query_credential_provider,
)
from sdm_connector.query_executor import (
    RequestBudget,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    TrustedQueryContext,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine
from sdm_connector.version_manifest import VersionManifest

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
CONSOLE_PROTOCOL_PATH = f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"
BEARER_ENV = {"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE, "SDM_CREDENTIAL_SDM_QUERY": QUERY_VALUE}
API_KEY_ENV = {"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE, "SDM_CREDENTIAL_SDM_QUERY": API_KEY_VALUE}
MIGRATION_POINTER = "vs-sdm-014-sdm-only-execution"


def make_versions(tmp_path: Path, endpoint: str) -> VersionManifest:
    """A version manifest recording the named-code entry."""
    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(build_named_entry(endpoint))
    return versions


def attach_detail_service(server: ContractRecordingServer) -> SqlFixtureService:
    """A canned SQL service answering the detail projection on the formal path."""
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, canned_detail(501)))
    server.attach_sql_service(service.handle)
    return service


def make_credential_executor(
    server: ContractRecordingServer,
    tmp_path: Path,
    *,
    auth_mode: str,
    environ: dict[str, str],
) -> SdmQueryExecutor:
    """The real executor whose pushdown client carries only the selected credential provider."""
    context: TrustedQueryContext = make_context(
        server.endpoint,
        authorized=DETAIL_GRANT,
        scope=DETAIL_GRANT,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    resolver = SdmCredentialResolver(environ=environ)
    provider = select_query_credential_provider(auth_mode, resolver=resolver, ref=QUERY_REF)
    return make_named_executor(
        server,
        context,
        versions=make_versions(tmp_path, server.endpoint),
        credential_provider=provider,
    )


def backend_client(executor: SdmQueryExecutor) -> Any:
    """The SQL client inside the pushdown backend the executor builds per execution."""
    backend = executor._backend_factory()
    assert isinstance(backend, SdmPushdownEngine)
    return backend._client


class TestBearerCompatMode:
    """The default mode keeps one Authorization bearer on the SQL submission."""

    async def test_only_the_bearer_travels_on_the_sql_submission(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        service = attach_detail_service(server)
        executor = make_credential_executor(server, tmp_path, auth_mode=BEARER_AUTH_MODE, environ=BEARER_ENV)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        submissions = server.sql_requests()
        assert len(submissions) == 1
        assert submissions[0]["path"] == SQL_PATH
        assert submissions[0]["authorization"] == QUERY_BEARER
        assert submissions[0]["api_key"] == ""
        assert server.business_requests() == []  # the rowset path is never read, by any credential
        console = server.console_requests()
        assert len(console) >= 1
        for request in console:
            assert request["path"] == CONSOLE_PROTOCOL_PATH
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
            assert request["api_key"] == ""
        assert len(service.requests) == 1
        server.close()

    def test_the_backend_client_carries_the_bearer_provider_kind(self, tmp_path: Path) -> None:
        from sdm_connector.query_credentials import BearerQueryCredentialProvider

        server = ContractRecordingServer()
        executor = make_credential_executor(server, tmp_path, auth_mode=BEARER_AUTH_MODE, environ=BEARER_ENV)
        client = backend_client(executor)
        assert isinstance(client._credential_provider, BearerQueryCredentialProvider)
        assert client._credential_provider.kind == BEARER_AUTH_MODE
        assert client._sql_path == SQL_PATH
        assert client._endpoint == server.endpoint
        server.close()

    async def test_unresolvable_credential_refuses_before_any_submission(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        service = attach_detail_service(server)
        executor = make_credential_executor(
            server,
            tmp_path,
            auth_mode=BEARER_AUTH_MODE,
            environ={"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE},
        )
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-credential-unavailable"
        assert QUERY_REF in str(failed.value) or "credential" in str(failed.value)
        assert QUERY_VALUE not in str(failed.value)
        assert server.sql_requests() == []  # zero SQL submissions
        assert server.business_requests() == []  # zero rowset reads
        assert service.requests == []
        server.close()

    def test_the_resolver_still_reports_the_unresolvable_reference(self) -> None:
        with pytest.raises(CredentialResolutionError) as error:
            SdmCredentialResolver(environ={}).resolve(QUERY_REF)
        assert QUERY_REF in str(error.value)
        assert QUERY_VALUE not in str(error.value)


class TestApiKeyMode:
    """An API-key deployment sends X-API-Key on the SQL submission only, never via the bearer field."""

    async def test_file_key_rotation_and_removal(self, server: ContractRecordingServer, tmp_path: Path) -> None:
        attach_detail_service(server)
        path = tmp_path / "keys.json"
        environment = {**API_KEY_ENV, "SDM_API_KEYS_FILE": str(path)}
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=environment)
        for suffix in ("first", "second"):
            key = {"ak": "apk_" + suffix, "sk": "sk_" + suffix}
            path.write_text(json.dumps({"other": {"ak": "apk_other", "sk": "sk_other"}, QUERY_REF: key}))
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
            request = server.sql_requests()[-1]
            assert request["api_key"] == key["sk"]
            assert request["authorization"] == ""
            assert key["ak"] not in str(request)
        path.unlink()
        with pytest.raises(SdmExecutionFailed, match="credential"):
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert len(server.sql_requests()) == 2
        assert all(not request["api_key"] for request in server.console_requests())
        server.close()

    @pytest.mark.parametrize(
        "entry", [None, {"ak": "apk_private"}, {"sk": "sk_private"}, {"ak": "x", "sk": "sk_private"}]
    )
    def test_invalid_file_key_never_leaks_or_falls_back(self, tmp_path: Path, entry: Any) -> None:
        path = tmp_path / "keys.json"
        path.write_text(json.dumps({QUERY_REF: entry}))
        resolver = SdmCredentialResolver(environ={**BEARER_ENV, "SDM_API_KEYS_FILE": str(path)})
        with pytest.raises(CredentialResolutionError) as error:
            resolver.api_key_for(QUERY_REF)
        assert "private" not in str(error.value)
        assert resolver.bearer_for(QUERY_REF) == f"Bearer {QUERY_VALUE}"

    async def test_only_the_api_key_travels_on_the_sql_submission(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        service = attach_detail_service(server)
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        submissions = server.sql_requests()
        assert len(submissions) == 1
        assert submissions[0]["api_key"] == API_KEY_VALUE
        assert submissions[0]["authorization"] == ""
        assert server.business_requests() == []
        for request in server.console_requests():
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
            assert request["api_key"] == ""
        assert len(service.requests) == 1
        server.close()

    def test_the_backend_client_carries_the_api_key_provider_kind(self, tmp_path: Path) -> None:
        from sdm_connector.query_credentials import ApiKeyQueryCredentialProvider

        server = ContractRecordingServer()
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV)
        client = backend_client(executor)
        assert isinstance(client._credential_provider, ApiKeyQueryCredentialProvider)
        assert client._credential_provider.kind == API_KEY_AUTH_MODE
        assert client._sql_path == SQL_PATH
        server.close()

    async def test_the_metadata_identity_is_never_used_for_the_sql_submission(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        """The metadata bearer reaches only the console protocol path, never the SQL path."""
        attach_detail_service(server)
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV)
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        sql = server.sql_requests()
        console = server.console_requests()
        assert sql and console
        assert all(METADATA_VALUE not in request["authorization"] for request in sql)
        assert all(request["api_key"] == "" for request in console)
        assert all(request["authorization"] == f"Bearer {METADATA_VALUE}" for request in console)
        server.close()

    async def test_a_401_never_downgrades_to_another_identity(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        """401 on the SQL submission: controlled refusal, no retry, no other header tried."""
        service = attach_detail_service(server)
        service.respond(401, {"message": "injected fault"})
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV)
        with pytest.raises(SdmExecutionFailed) as rejected:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert rejected.value.reason == "sql-service-refused"
        assert API_KEY_VALUE not in str(rejected.value)
        assert QUERY_VALUE not in str(rejected.value)
        assert METADATA_VALUE not in str(rejected.value)
        submissions = server.sql_requests()
        assert len(submissions) == 1  # the same identity is never re-tried
        assert submissions[0]["api_key"] == API_KEY_VALUE and submissions[0]["authorization"] == ""
        assert server.business_requests() == []
        # a later execution on the same deployment still uses only its API key
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        submissions = server.sql_requests()
        assert len(submissions) == 2  # one new submission per approved plan, never a replay
        for request in submissions:
            assert request["api_key"] == API_KEY_VALUE
            assert request["authorization"] == ""
        for request in server.console_requests():
            assert request["api_key"] == ""
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
        server.close()

    @pytest.mark.parametrize("status", (401, 403))
    async def test_a_rejected_sql_credential_fails_with_zero_delivery(
        self, server: ContractRecordingServer, tmp_path: Path, status: int
    ) -> None:
        service = attach_detail_service(server)
        service.respond_default(status, {"message": "injected fault"})
        executor = make_credential_executor(server, tmp_path, auth_mode=BEARER_AUTH_MODE, environ=BEARER_ENV)
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "sql-service-refused"
        assert QUERY_VALUE not in str(failed.value)
        assert server.business_requests() == []
        assert len(server.sql_requests()) == 1  # exactly one submission, then nothing
        server.close()

    async def test_a_403_on_the_metadata_read_refuses_before_any_business_read(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        attach_detail_service(server)
        server.httpd.fault_statuses[CONSOLE_PROTOCOL_PATH] = 403
        executor = make_credential_executor(server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert refused.value.reason == "protocol-unreadable"
        assert server.business_requests() == []
        assert server.sql_requests() == []  # the query credential is never sent after a metadata refusal
        for request in server.console_requests():
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
            assert request["api_key"] == ""
        server.close()


class TestProviderSelection:
    """The config names the mode; the selector hands back the matching provider."""

    def test_the_selector_returns_the_declared_kind(self) -> None:
        bearer = select_query_credential_provider(
            BEARER_AUTH_MODE, resolver=SdmCredentialResolver(environ=BEARER_ENV), ref=QUERY_REF
        )
        api_key = select_query_credential_provider(
            API_KEY_AUTH_MODE, resolver=SdmCredentialResolver(environ=API_KEY_ENV), ref=QUERY_REF
        )
        assert bearer.kind == BEARER_AUTH_MODE
        assert bearer.resolve() == QUERY_BEARER
        assert api_key.kind == API_KEY_AUTH_MODE
        assert api_key.resolve() == API_KEY_VALUE

    def test_an_unknown_mode_is_a_programming_error(self) -> None:
        with pytest.raises(ValueError, match="query auth mode"):
            select_query_credential_provider("basic", resolver=SdmCredentialResolver(environ={}), ref=QUERY_REF)


class TestServeConfig:
    """The serve configuration validates the declared query auth mode and the SQL-only route."""

    def _write_config(self, tmp_path: Path, payload: dict[str, Any]) -> Path:
        path = tmp_path / "serve-config.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def _config_payload(self, tmp_path: Path) -> dict[str, Any]:
        return {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelCode": NAMED_CODE,
            "registryPath": str(tmp_path / "registry.json"),
            "versionManifestPath": str(tmp_path / "versions.json"),
            "bindingManifestPath": str(tmp_path / "bindings.json"),
            "readinessStorePath": str(tmp_path / "readiness.json"),
            "snapshotBasis": "batch-2026-12-26",
            # VS-SDM-014 — the approved formal SQL path; console trial and rowset
            # addresses never take plan submissions and refuse the start.
            "sqlQueryPath": SQL_PATH,
        }

    def test_the_mode_defaults_to_bearer(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import BEARER_AUTH_MODE, load_sql_serve_config

        config = load_sql_serve_config(self._write_config(tmp_path, self._config_payload(tmp_path)))
        assert config.query_auth_mode == BEARER_AUTH_MODE
        assert config.sql_query_path == SQL_PATH

    def test_the_mode_accepts_api_key(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"queryAuthMode": "api_key"}
        config = load_sql_serve_config(self._write_config(tmp_path, payload))
        assert config.query_auth_mode == "api_key"

    def test_an_unknown_mode_refuses_the_serve_start(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"queryAuthMode": "basic"}
        with pytest.raises(SqlServeConfigError, match="queryAuthMode"):
            load_sql_serve_config(self._write_config(tmp_path, payload))

    def test_a_console_trial_sql_path_refuses_the_serve_start(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"sqlQueryPath": "/v1/console/views/execute-sql"}
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(self._write_config(tmp_path, payload))

    def test_a_rowset_sql_path_refuses_the_serve_start(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"sqlQueryPath": NAMED_QUERY_PATH}
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(self._write_config(tmp_path, payload))

    def test_a_missing_sql_path_refuses_the_serve_start(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path)
        payload.pop("sqlQueryPath")
        with pytest.raises(SqlServeConfigError, match="sqlQueryPath"):
            load_sql_serve_config(self._write_config(tmp_path, payload))

    def test_the_removed_datafusion_backend_refuses_with_a_migration_pointer(self, tmp_path: Path) -> None:
        """VS-SDM-014 — the retired executionBackend never starts, even beside a valid SQL path."""
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"executionBackend": "datafusion"}
        with pytest.raises(SqlServeConfigError) as refused:
            load_sql_serve_config(self._write_config(tmp_path, payload))
        message = str(refused.value)
        assert "executionBackend" in message
        assert MIGRATION_POINTER in message
        assert "sqlQueryPath" in message  # the migration pointer names the field that replaces it

    @pytest.mark.parametrize("value", [None, "", 123, "unknown-engine", "DATAFUSION"])
    def test_an_invalid_execution_backend_refuses_with_a_migration_pointer(self, tmp_path: Path, value: Any) -> None:
        from sdm_connector.sql_serve import SqlServeConfigError, load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"executionBackend": value}
        with pytest.raises(SqlServeConfigError, match=MIGRATION_POINTER):
            load_sql_serve_config(self._write_config(tmp_path, payload))

    def test_an_explicit_sdm_backend_stays_legal(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import load_sql_serve_config

        payload = self._config_payload(tmp_path) | {"executionBackend": "sdm"}
        config = load_sql_serve_config(self._write_config(tmp_path, payload))
        assert config.sql_query_path == SQL_PATH


class TestFailureMapping:
    """Credential failures surface as data-source unavailability, not access denial."""

    def test_both_credential_reasons_map_to_unavailability(self) -> None:
        from coa_serve.exceptions import AccessDeniedError, DataSourceUnavailableError
        from sdm_connector.sql_serve import _mapped_failure

        for reason in ("query-credential-unavailable", "query-credential-conflict"):
            mapped = _mapped_failure(SdmExecutionFailed(reason, "unavailable"))
            assert isinstance(mapped, DataSourceUnavailableError)
            assert "not configured" in str(mapped)
        assert isinstance(_mapped_failure(SdmExecutionFailed("revoked", "unavailable")), AccessDeniedError)

    def test_a_refused_sql_service_maps_to_unavailability_without_the_reason(self) -> None:
        """401/403 on the submission: the client sees 502, never the precise reason (CWE-209)."""
        from coa_serve.exceptions import DataSourceUnavailableError
        from sdm_connector.sql_serve import _mapped_failure

        mapped = _mapped_failure(SdmExecutionFailed("sql-service-refused", "the SQL service rejected the credential"))
        assert isinstance(mapped, DataSourceUnavailableError)
        assert "sql-service-refused" not in str(mapped)
        assert "credential" not in str(mapped).lower()


class TestAssemblyWiring:
    """The real startup wires the selected provider into the pushdown client."""

    @pytest.fixture
    def assembly_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:3000")
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", API_KEY_VALUE)
        monkeypatch.setenv("SDM_SQL_LLM_FACTORY", "vs_sdm_07_stubs:sql_llm_client")
        monkeypatch.setenv("SDM_SQL_VECTOR_FACTORY", "vs_sdm_07_stubs:sql_vector_client")
        monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)

    def test_startup_wires_the_api_key_provider(
        self,
        server: ContractRecordingServer,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        assembly_env: None,
    ) -> None:
        from moto import mock_aws

        from sdm_connector.query_credentials import ApiKeyQueryCredentialProvider
        from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
        from vs_sdm_07_harness import (
            admit_named_source_in_dynamo,
            stub_serve_admission,
            write_named_serve_config,
            write_named_trust_files,
        )

        service = attach_detail_service(server)
        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(tmp_path, paths, query_auth_mode="api_key", sql_query_path=SQL_PATH)
        args = build_parser().parse_args(["--config", str(config_path)])
        stub_serve_admission(monkeypatch)
        monkeypatch.setenv("SOURCES_TABLE", "test-sdm-07-credentials")

        with mock_aws():
            admit_named_source_in_dynamo("test-sdm-07-credentials")
            app = build_sql_serve_runtime(args)
        strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
        # VS-SDM-014 — the provider rides inside the pushdown client the strategy
        # builds per execution; the old page-reader factory attributes are gone.
        backend = strategy._backend_factory()
        assert isinstance(backend, SdmPushdownEngine)
        provider = backend._client._credential_provider
        assert isinstance(provider, ApiKeyQueryCredentialProvider)
        assert provider.kind == "api_key"
        assert backend._client._sql_path == SQL_PATH
        assert not hasattr(strategy, "_page_reader_factory")
        assert not hasattr(strategy, "_query_credential_provider")
        # one real submission through the assembled client carries the API key only
        backend._client.submit(
            "SELECT materials_name FROM item_material_requirement ORDER BY id",
            timeout=10.0,
        )
        submissions = server.sql_requests()
        assert len(submissions) == 1
        assert submissions[0]["api_key"] == API_KEY_VALUE and submissions[0]["authorization"] == ""
        assert server.business_requests() == []
        assert len(service.requests) == 1
        server.close()

    def test_startup_refuses_the_removed_datafusion_backend_before_any_request(
        self,
        server: ContractRecordingServer,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        assembly_env: None,
    ) -> None:
        """A deployment that still names datafusion never starts and never reaches upstream."""
        from moto import mock_aws

        from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime
        from vs_sdm_07_harness import (
            admit_named_source_in_dynamo,
            stub_serve_admission,
            write_named_serve_config,
            write_named_trust_files,
        )

        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(
            tmp_path, paths, query_auth_mode="api_key", execution_backend="datafusion"
        )
        args = build_parser().parse_args(["--config", str(config_path)])
        stub_serve_admission(monkeypatch)
        monkeypatch.setenv("SOURCES_TABLE", "test-sdm-07-credentials")

        with mock_aws():
            admit_named_source_in_dynamo("test-sdm-07-credentials")
            with pytest.raises(SqlServeConfigError) as refused:
                build_sql_serve_runtime(args)
        assert MIGRATION_POINTER in str(refused.value)
        assert server.served_paths() == []  # refused before any upstream request at all
        server.close()


@pytest.fixture
def server() -> ContractRecordingServer:
    """A recording origin serving the named-code contract, the formal SQL route and paged model rows."""
    instance = ContractRecordingServer()
    try:
        yield instance
    finally:
        instance.close()
