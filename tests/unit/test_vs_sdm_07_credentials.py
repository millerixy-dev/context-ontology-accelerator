# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 task 2.1 — the selected query credential and its conflicts.

The deployment declares one query auth mode. A bearer deployment keeps the
legacy compat entry: the admission-time bearer rides in the trusted context
and the page-reader factory cross-checks it against the per-request
resolution, refusing a deployment whose credential changed between the two.
An API-key deployment resolves ``X-API-Key`` per request and the context
carries no bearer at all, so an API key can never travel the bearer field.
Exactly one credential kind reaches each business read, the metadata reads
keep their independent identity, an unresolvable credential refuses before
any page, and a 401/403 never downgrades the connector to another identity
or a retry with different headers.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector on sys.path before sdm_connector imports.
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
    make_context,
)
from vs_sdm_07_harness import (
    API_KEY_VALUE,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    ContractRecordingServer,
    build_named_entry,
    make_named_executor,
)
from sdm_connector.api_client import SdmApiError
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.query_credentials import (
    API_KEY_AUTH_MODE,
    BEARER_AUTH_MODE,
    QueryClientFactory,
    select_query_credential_provider,
)
from sdm_connector.query_executor import (
    RequestBudget,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    TrustedQueryContext,
)
from sdm_connector.version_manifest import VersionManifest

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
CONSOLE_PROTOCOL_PATH = f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"
BEARER_ENV = {"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE, "SDM_CREDENTIAL_SDM_QUERY": QUERY_VALUE}
API_KEY_ENV = {"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE, "SDM_CREDENTIAL_SDM_QUERY": API_KEY_VALUE}


def make_versions(tmp_path: Path, endpoint: str) -> VersionManifest:
    """A version manifest recording the named-code entry."""
    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(build_named_entry(endpoint))
    return versions


def make_credential_executor(
    server: ContractRecordingServer,
    tmp_path: Path,
    *,
    auth_mode: str,
    environ: dict[str, str],
    query_bearer: str,
) -> SdmQueryExecutor:
    """The real executor whose page reader carries only the selected credential."""
    context: TrustedQueryContext = make_context(
        server.endpoint,
        authorized=DETAIL_GRANT,
        scope=DETAIL_GRANT,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    context = replace(context, query_bearer=query_bearer)
    resolver = SdmCredentialResolver(environ=environ)
    provider = select_query_credential_provider(auth_mode, resolver=resolver, ref=QUERY_REF)
    factory = QueryClientFactory(endpoint=server.endpoint, provider=provider)
    return make_named_executor(
        server, context, versions=make_versions(tmp_path, server.endpoint), page_reader_factory=factory
    )


class TestBearerCompatMode:
    """The default mode keeps one Authorization bearer per business read."""

    async def test_only_the_bearer_travels_on_business_reads(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        executor = make_credential_executor(
            server, tmp_path, auth_mode=BEARER_AUTH_MODE, environ=BEARER_ENV, query_bearer=QUERY_BEARER
        )
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count > 0
        business = server.business_requests()
        assert business
        for request in business:
            assert request["authorization"] == QUERY_BEARER
            assert request["api_key"] == ""
        console = server.console_requests()
        assert len(console) >= 1
        for request in console:
            assert request["path"] == CONSOLE_PROTOCOL_PATH
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
            assert request["api_key"] == ""
        server.close()

    async def test_admission_and_read_time_disagreement_refuses(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        executor = make_credential_executor(
            server, tmp_path, auth_mode=BEARER_AUTH_MODE, environ=BEARER_ENV, query_bearer="Bearer drifted-admission"
        )
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-credential-conflict"
        assert QUERY_VALUE not in str(failed.value)
        assert server.business_requests() == []
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        server.close()

    async def test_unresolvable_credential_refuses_before_any_read(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        executor = make_credential_executor(
            server,
            tmp_path,
            auth_mode=BEARER_AUTH_MODE,
            environ={"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE},
            query_bearer="",
        )
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-credential-unavailable"
        assert server.business_requests() == []
        server.close()

    def test_the_resolver_still_reports_the_unresolvable_reference(self) -> None:
        with pytest.raises(CredentialResolutionError) as error:
            SdmCredentialResolver(environ={}).resolve(QUERY_REF)
        assert QUERY_REF in str(error.value)
        assert QUERY_VALUE not in str(error.value)


class TestApiKeyMode:
    """An API-key deployment sends X-API-Key only, and never via the bearer field."""

    async def test_only_the_api_key_travels_on_business_reads(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        executor = make_credential_executor(
            server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV, query_bearer=""
        )
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count > 0
        for request in server.business_requests():
            assert request["api_key"] == API_KEY_VALUE
            assert request["authorization"] == ""
        for request in server.console_requests():
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
            assert request["api_key"] == ""
        server.close()

    async def test_an_api_key_deployment_refuses_a_bearing_context(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        executor = make_credential_executor(
            server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV, query_bearer=QUERY_BEARER
        )
        with pytest.raises(SdmExecutionFailed) as failed:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert failed.value.reason == "query-credential-conflict"
        assert server.business_requests() == []
        server.close()

    async def test_a_401_never_downgrades_to_another_identity(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        server.httpd.fault_statuses[NAMED_QUERY_PATH] = 401
        executor = make_credential_executor(
            server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV, query_bearer=""
        )
        with pytest.raises(SdmApiError) as rejected:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert API_KEY_VALUE not in str(rejected.value)
        assert QUERY_VALUE not in str(rejected.value)
        assert METADATA_VALUE not in str(rejected.value)
        server.httpd.fault_statuses.clear()
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count > 0
        for request in server.business_requests():
            assert request["api_key"] == API_KEY_VALUE
            assert request["authorization"] == ""
        for request in server.console_requests():
            assert request["api_key"] == ""
            assert request["authorization"] == f"Bearer {METADATA_VALUE}"
        server.close()

    async def test_a_403_on_the_metadata_read_refuses_before_any_business_read(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        server.httpd.fault_statuses[CONSOLE_PROTOCOL_PATH] = 403
        executor = make_credential_executor(
            server, tmp_path, auth_mode=API_KEY_AUTH_MODE, environ=API_KEY_ENV, query_bearer=""
        )
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert refused.value.reason == "protocol-unreadable"
        assert server.business_requests() == []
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
    """The serve configuration validates the declared query auth mode."""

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
            "sqlQueryPath": "/v1/console/views/execute-sql",
        }

    def test_the_mode_defaults_to_bearer(self, tmp_path: Path) -> None:
        from sdm_connector.sql_serve import BEARER_AUTH_MODE, load_sql_serve_config

        config = load_sql_serve_config(self._write_config(tmp_path, self._config_payload(tmp_path)))
        assert config.query_auth_mode == BEARER_AUTH_MODE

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


class TestAssemblyWiring:
    """The real startup wires the selected provider into the strategy and factory."""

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

        from sdm_connector.query_credentials import QueryClientFactory
        from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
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
            app = build_sql_serve_runtime(args)
        strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
        assert strategy._query_credential_provider is not None
        assert strategy._query_credential_provider.kind == "api_key"
        assert isinstance(strategy._page_reader_factory, QueryClientFactory)
        client = strategy._page_reader_factory("")
        client.read_page(
            NAMED_QUERY_PATH,
            page=1,
            page_size=500,
            sort="id:asc,materials_id:asc",
            batch="batch-2026-12-26",
        )
        requests = server.business_requests()
        assert requests and requests[0]["api_key"] == API_KEY_VALUE and requests[0]["authorization"] == ""
        server.close()


@pytest.fixture
def server() -> ContractRecordingServer:
    """A recording origin serving the named-code contract and paged model rows."""
    instance = ContractRecordingServer()
    try:
        yield instance
    finally:
        instance.close()
