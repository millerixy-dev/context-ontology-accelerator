# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-07 tasks 1.1/1.2 — resource identity and the approved query declaration.

The runtime contract resolver turns one approved discovery snapshot into the
frozen facts an execution may address: the console resource id (``viewId``),
the published code, the logical table and the approved query declaration. A
model whose published code differs from its resource id is discovered by its
viewId and queried by its published code; console metadata reads address the
trusted viewId only. A same-version change of the declaration — query path,
sort requirement or page defaults — refuses before any business read, and the
plan keeps citing the approved declaration instead of adopting the live one.

VS-SDM-014 — the runtime contract validates only ``apiProtocol.queryPath``
as the approved read surface: model rowset paging fields (``maxPageSize``,
``pageEndSemantics``) are no longer frozen contract facts. Business reads are
one whole-plan SQL submission on the formal SQL path; the approved rowset
``queryPath`` is still validated, compared against the live document and
cited, but zero GET rowset reads happen on any path.
"""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harnesses put deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    SqlFixtureService,
    sql_envelope,
    make_context,
)
from vs_sdm_05_harness import DETAIL_TYPES, canned_detail
from vs_sdm_07_harness import (
    NAMED_ACTIVE_RELEASE,
    NAMED_CHECKSUM,
    NAMED_CODE,
    NAMED_QUERY_PATH,
    NAMED_VIEW_ID,
    SQL_PATH,
    ContractRecordingServer,
    build_named_candidate,
    build_named_entry,
    drifted_protocol_doc,
    make_named_executor,
    named_protocol_doc,
)
from sdm_connector.api_client import SdmApiClient
from sdm_connector.query_executor import RequestBudget, SdmExecutionRefused, SdmQueryExecutor
from sdm_connector.runtime_contract import ModelRuntimeContract, RuntimeContractResolver
from sdm_connector.version_manifest import VersionManifest

pytestmark = pytest.mark.unit

DETAIL_GRANT = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN)
CONSOLE_PROTOCOL_PATH = f"/v1/console/views/{NAMED_VIEW_ID}/api-protocol"


def named_participants() -> list[dict[str, str]]:
    """The participant echo a verified named-code envelope carries back.

    The named-code sample's published code is ``item_material_requirement``
    (not the 04 harness's ``S00017H`` default), so the envelope must echo it.
    """
    return [{"code": NAMED_CODE, "publishedVersion": "v3", "snapshot": "batch-2026-12-26"}]


def attach_detail_service(server: ContractRecordingServer) -> SqlFixtureService:
    """A canned SQL service answering the detail projection on the formal path.

    ``ContractRecordingServer.attach_sql_service`` registers its argument as the
    POST route handler and calls it with the request body, so the callable it
    wants is ``service.handle`` (the 04 harness's ``SqlFixtureService.attach``
    does the same against ``QueryFixtureServer``).
    """
    service = SqlFixtureService()
    service.respond_default(
        200, sql_envelope(DETAIL_COLUMNS, canned_detail(501), types=DETAIL_TYPES, participants=named_participants())
    )
    server.attach_sql_service(service.handle)
    return service


def make_named_versions(tmp_path: Path, *, strip: tuple[str, ...] = ()) -> VersionManifest:
    """A version manifest recording the named-code entry, with fields removed on demand."""
    entry = build_named_entry("http://loopback")
    for field in strip:
        entry.pop(field, None)
    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(entry)
    if "contractDigest" in strip:
        # record() re-stamps the digest on every write, so the missing-digest
        # refusal is exercised by removing it from the stored file instead.
        manifest_path = tmp_path / "version-manifest.json"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        key = f"{entry['namespaceId']}/{entry['sourceId']}/{entry['code']}"
        data["entries"][key].pop("contractDigest", None)
        manifest_path.write_text(json.dumps(data), encoding="utf-8")
    return versions


def make_named_resolver(
    tmp_path: Path, endpoint: str, *, strip: tuple[str, ...] = ()
) -> tuple[RuntimeContractResolver, VersionManifest]:
    """A real resolver over the named-code manifest and the recording origin."""
    versions = make_named_versions(tmp_path, strip=strip)
    client = SdmApiClient(endpoint, bearer=f"Bearer {METADATA_VALUE}")
    return RuntimeContractResolver(
        version_manifest=versions, metadata_client=client, namespace_id=NS, source_id=SRC
    ), versions


class TestNamedCodeSample:
    """1.1 — the desensitized sample separates viewId, code, table and query path."""

    def test_the_sample_keeps_view_id_code_and_query_path_distinct(self) -> None:
        protocol = named_protocol_doc()
        assert protocol["viewId"] == NAMED_VIEW_ID
        assert protocol["code"] == NAMED_CODE
        assert protocol["viewId"] != protocol["code"]
        assert protocol["checksum"] == NAMED_CHECKSUM
        assert protocol["apiProtocol"]["queryPath"] == NAMED_QUERY_PATH

    def test_the_resolver_freezes_the_approved_runtime_contract(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        resolver, versions = make_named_resolver(tmp_path, server.endpoint)
        contract = resolver.contract(NAMED_CODE)
        assert isinstance(contract, ModelRuntimeContract)
        assert contract.view_id == NAMED_VIEW_ID
        assert contract.code == NAMED_CODE
        assert contract.table == NAMED_CODE
        assert contract.query_path == NAMED_QUERY_PATH
        assert contract.contract_digest == versions.entry(NS, SRC, NAMED_CODE)["contractDigest"]
        # VS-SDM-014 — only apiProtocol.queryPath is a frozen contract fact; the
        # rowset paging fields (maxPageSize, pageEndSemantics) are gone.
        assert not hasattr(contract, "max_page_size")
        assert not hasattr(contract, "page_end_semantics")
        assert set(field.name for field in fields(contract)) == {
            "namespace_id",
            "source_id",
            "view_id",
            "code",
            "table",
            "model_id",
            "published_version",
            "checksum",
            "contract_digest",
            "query_path",
        }
        server.close()

    def test_the_sample_numbers_public_columns_from_zero(self, server: ContractRecordingServer, tmp_path: Path) -> None:
        _, versions = make_named_resolver(tmp_path, server.endpoint)
        entry = versions.entry(NS, SRC, NAMED_CODE)
        assert [column["ordinal"] for column in entry["columns"]] == list(range(len(entry["columns"])))
        server.close()

    def test_the_same_name_contract_still_resolves(self, tmp_path: Path) -> None:
        from vs_sdm_04_harness import CODE as SAME_NAME_CODE

        versions = VersionManifest(tmp_path / "same-name.json")
        versions.record(build_named_entry("http://loopback") | {"viewId": SAME_NAME_CODE, "code": SAME_NAME_CODE})
        resolver = RuntimeContractResolver(
            version_manifest=versions,
            metadata_client=SdmApiClient("http://loopback", bearer="Bearer x"),
            namespace_id=NS,
            source_id=SRC,
        )
        contract = resolver.contract(SAME_NAME_CODE)
        assert contract.view_id == SAME_NAME_CODE == contract.code


class TestResolverRefusals:
    """A manifest without trusted identity or an approved declaration refuses to guess."""

    @pytest.mark.parametrize("field", ["viewId", "contractDigest", "publishedVersion", "table"])
    def test_missing_identity_refuses(self, server: ContractRecordingServer, tmp_path: Path, field: str) -> None:
        resolver, _ = make_named_resolver(tmp_path, server.endpoint, strip=(field,))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.contract(NAMED_CODE)
        assert refused.value.reason == "missing-approved-identity"
        server.close()

    def test_missing_query_declaration_refuses(self, server: ContractRecordingServer, tmp_path: Path) -> None:
        resolver, _ = make_named_resolver(tmp_path, server.endpoint, strip=("queryProtocol",))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.contract(NAMED_CODE)
        assert refused.value.reason == "missing-approved-query-path"
        server.close()

    @pytest.mark.parametrize("value", [None, "", 123, "https://other.example.com/query"])
    def test_query_declaration_without_a_path_refuses(
        self, server: ContractRecordingServer, tmp_path: Path, value: Any
    ) -> None:
        """VS-SDM-014 — queryPath is the one declaration the contract still validates."""
        versions_entry = build_named_entry("http://loopback")
        if value is None:
            versions_entry["queryProtocol"].pop("queryPath", None)
        else:
            versions_entry["queryProtocol"]["queryPath"] = value
        versions = VersionManifest(tmp_path / "no-query-path.json")
        versions.record(versions_entry)
        client = SdmApiClient(server.endpoint, bearer=f"Bearer {METADATA_VALUE}")
        resolver = RuntimeContractResolver(
            version_manifest=versions, metadata_client=client, namespace_id=NS, source_id=SRC
        )
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.contract(NAMED_CODE)
        assert refused.value.reason == "missing-approved-query-path"
        assert server.served_paths() == []  # a contract refusal never polls the live service
        server.close()

    def test_a_well_formed_query_path_is_frozen_verbatim(self, tmp_path: Path) -> None:
        """A usable approved path is frozen exactly as recorded — the contract never re-derives one."""
        versions = VersionManifest(tmp_path / "verbatim.json")
        versions.record(build_named_entry("http://loopback"))
        resolver = RuntimeContractResolver(
            version_manifest=versions,
            metadata_client=SdmApiClient("http://loopback", bearer="Bearer x"),
            namespace_id=NS,
            source_id=SRC,
        )
        assert resolver.contract(NAMED_CODE).query_path == NAMED_QUERY_PATH

    @pytest.mark.parametrize(
        "path",
        [
            "api/v1/query",  # not a path
            "https://other.example.com/query",  # an absolute address
            "/api/query?x=1",  # a query string
            "/api/query#frag",  # a fragment
            "//evil.example.com/query",  # a protocol-relative address
            "/api/query with space",  # an unusable character
        ],
    )
    def test_unusable_query_path_refuses(self, server: ContractRecordingServer, tmp_path: Path, path: str) -> None:
        versions_entry = build_named_entry("http://loopback")
        versions_entry["queryProtocol"] = dict(versions_entry["queryProtocol"], queryPath=path)
        versions = VersionManifest(tmp_path / "bad-path.json")
        versions.record(versions_entry)
        client = SdmApiClient(server.endpoint, bearer=f"Bearer {METADATA_VALUE}")
        resolver = RuntimeContractResolver(
            version_manifest=versions, metadata_client=client, namespace_id=NS, source_id=SRC
        )
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.contract(NAMED_CODE)
        assert refused.value.reason == "missing-approved-query-path"
        assert server.served_paths() == []
        server.close()

    def test_unknown_code_refuses(self, server: ContractRecordingServer, tmp_path: Path) -> None:
        resolver, _ = make_named_resolver(tmp_path, server.endpoint)
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.contract("unknown-model")
        assert refused.value.reason == "no-discovered-contract"
        server.close()


class TestViewIdAddressing:
    """1.2 — console reads address each model's trusted viewId, never the code."""

    def test_the_protocol_reader_polls_the_trusted_view_id(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        resolver, _ = make_named_resolver(tmp_path, server.endpoint)
        protocol = resolver.protocol_reader(NAMED_CODE)()
        assert protocol["viewId"] == NAMED_VIEW_ID
        paths = [request["path"] for request in server.console_requests()]
        assert paths == [CONSOLE_PROTOCOL_PATH]
        assert f"/v1/console/views/{NAMED_CODE}/" not in " ".join(paths)
        server.close()


class TestApprovedDeclarationFreeze:
    """The plan cites the approved declaration; same-version drift refuses pre-read."""

    def _prepare(self, server: ContractRecordingServer, tmp_path: Path) -> SdmQueryExecutor:
        _, versions = make_named_resolver(tmp_path, server.endpoint)
        context = make_context(
            server.endpoint,
            authorized=DETAIL_GRANT,
            scope=DETAIL_GRANT,
            budget=RequestBudget(wall_clock_seconds=60.0),
        )
        return make_named_executor(server, context, versions=versions)

    async def test_business_reads_follow_the_approved_path_by_published_code(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        service = attach_detail_service(server)
        executor = self._prepare(server, tmp_path)
        result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert result.row_count == 501
        # VS-SDM-014 — one whole-plan SQL submission on the formal path; the
        # approved rowset queryPath is cited by the plan, never read.
        submissions = server.sql_requests()
        assert len(submissions) == 1
        assert submissions[0]["path"] == SQL_PATH
        assert len(service.requests) == 1  # the service saw exactly that one submission
        assert server.business_requests() == []
        console_paths = [request["path"] for request in server.console_requests()]
        assert console_paths == [CONSOLE_PROTOCOL_PATH]
        server.close()

    @pytest.mark.parametrize(
        "field,value",
        [
            ("queryPath", "/api/v1/semantic/renamed_model/query"),
            ("sortRequired", False),
            ("defaultPageSize", 50),
        ],
    )
    async def test_same_version_declaration_drift_refuses_before_any_read(
        self, server: ContractRecordingServer, tmp_path: Path, field: str, value: Any
    ) -> None:
        server.httpd.routes[CONSOLE_PROTOCOL_PATH] = (200, drifted_protocol_doc(field, value))
        executor = self._prepare(server, tmp_path)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert refused.value.reason == "protocol-declaration-drift"
        assert server.business_requests() == []
        assert server.sql_requests() == []  # refused before any SQL submission too
        server.close()

    async def test_a_live_protocol_without_a_query_path_refuses_before_any_submission(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        """The live document must still carry a usable queryPath — the one field 014 validates."""
        service = attach_detail_service(server)
        server.httpd.routes[CONSOLE_PROTOCOL_PATH] = (200, drifted_protocol_doc("queryPath", None))
        executor = self._prepare(server, tmp_path)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
        assert refused.value.reason == "protocol-declaration-drift"
        assert server.business_requests() == [] and server.sql_requests() == []
        assert service.requests == []
        server.close()

    async def test_a_missing_approved_declaration_refuses_without_any_request(
        self, server: ContractRecordingServer, tmp_path: Path
    ) -> None:
        versions = make_named_versions(tmp_path, strip=("queryProtocol",))
        entry = versions.entry(NS, SRC, NAMED_CODE)
        assert entry is not None
        from sdm_connector.query_executor import SingleModelPolicy
        from sdm_connector.registry import ConnectorBinding
        from vs_sdm_04_harness import ARN, DATABASE

        policy = SingleModelPolicy(
            binding=ConnectorBinding(
                name="sdm-gz",
                arn=ARN,
                region="us-east-1",
                endpoint=server.endpoint,
                database=DATABASE,
                namespaces=(NS,),
                metadata_credential_ref=METADATA_REF,
                query_credential_ref=QUERY_REF,
                models=(NAMED_CODE,),
                tables=(entry["table"],),
            ),
            manifest_entry=entry,
            protocol_reader=lambda: (_ for _ in ()).throw(AssertionError("the live service must not be read")),
            binding_candidate=build_named_candidate(entry),
            activation_reader=lambda: NAMED_ACTIVE_RELEASE,
        )
        context = make_context(server.endpoint, authorized=DETAIL_GRANT, scope=DETAIL_GRANT)
        with pytest.raises(SdmExecutionRefused) as refused:
            policy.approve(DETAIL_SQL, None, 1000, context)
        assert refused.value.reason == "missing-approved-query-path"
        assert server.served_paths() == []
        server.close()


class TestRuntimeAssembly:
    """1.2 — the real startup assembly validates each model's runtime contract."""

    @pytest.fixture
    def assembly_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:3000")
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_QUERY", QUERY_VALUE)
        monkeypatch.setenv("SDM_SQL_LLM_FACTORY", "vs_sdm_07_stubs:sql_llm_client")
        monkeypatch.setenv("SDM_SQL_VECTOR_FACTORY", "vs_sdm_07_stubs:sql_vector_client")
        monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)

    def test_startup_resolves_the_named_code_contract(
        self,
        server: ContractRecordingServer,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        assembly_env: None,
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import build_parser, build_sql_serve_runtime
        from vs_sdm_07_harness import (
            admit_named_source_in_dynamo,
            stub_serve_admission,
            write_named_serve_config,
            write_named_trust_files,
        )

        entry = build_named_entry(server.endpoint)
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(tmp_path, paths)
        args = build_parser().parse_args(["--config", str(config_path)])
        stub_serve_admission(monkeypatch)
        monkeypatch.setenv("SOURCES_TABLE", "test-sdm-07-sources")

        with mock_aws():
            admit_named_source_in_dynamo("test-sdm-07-sources")
            app = build_sql_serve_runtime(args)
        assert app._source_id == SRC
        strategy = app._deps.orchestrator._structured_query_tier._strategies[0]
        protocol = strategy._protocol_reader()
        assert protocol["viewId"] == NAMED_VIEW_ID
        assert [request["path"] for request in server.console_requests()] == [CONSOLE_PROTOCOL_PATH]
        # VS-SDM-014 — the startup wires the whole-plan pushdown route; no page
        # reader factory or in-process session strategy attribute exists.
        from sdm_connector.sql_pushdown import SdmPushdownEngine

        backend = strategy._backend_factory()
        assert isinstance(backend, SdmPushdownEngine)
        assert not hasattr(strategy, "_page_reader_factory")
        assert not hasattr(strategy, "_query_credential_provider")
        assert server.sql_requests() == []  # startup itself submits nothing
        server.close()

    def test_startup_refuses_a_contract_without_trusted_identity(
        self,
        server: ContractRecordingServer,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        assembly_env: None,
    ) -> None:
        from moto import mock_aws

        from sdm_connector.sql_serve import SqlServeConfigError, build_parser, build_sql_serve_runtime
        from vs_sdm_07_harness import (
            admit_named_source_in_dynamo,
            stub_serve_admission,
            write_named_serve_config,
            write_named_trust_files,
        )

        entry = build_named_entry(server.endpoint)
        entry.pop("viewId")
        paths = write_named_trust_files(tmp_path, server.endpoint, entry, approved=DETAIL_GRANT)
        config_path = write_named_serve_config(tmp_path, paths)
        args = build_parser().parse_args(["--config", str(config_path)])
        stub_serve_admission(monkeypatch)
        monkeypatch.setenv("SOURCES_TABLE", "test-sdm-07-sources")

        with mock_aws():
            admit_named_source_in_dynamo("test-sdm-07-sources")
            with pytest.raises(SqlServeConfigError) as error:
                build_sql_serve_runtime(args)
        assert "runtime contract" in str(error.value)
        server.close()


@pytest.fixture
def server() -> ContractRecordingServer:
    """A recording origin serving the named-code contract and paged model rows."""
    instance = ContractRecordingServer()
    try:
        yield instance
    finally:
        instance.close()
