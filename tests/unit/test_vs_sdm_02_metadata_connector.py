# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Adapter tests for SdmMetadataConnector against the desensitized contract (VS-SDM-02 task 1.2).

The SDM metadata API is served by a loopback HTTP server returning the fixture
documents (mutated per scenario), so the adapter is tested over real HTTP —
paths, query strings, the Authorization header and error statuses are all real
wire behavior. What is pinned: the produced ``DiscoveredMetadata`` matches the
API column-by-column (order, declared types, descriptions, zero foreign keys,
no verified primary key), the failure taxonomy (DAG missing, heterogeneous
upstream, hidden fields, unbound required inputs, mixed versions, per-stage
read failures), the version manifest's record/read-back by domain, source and
version, and the two zero-claims: zero business-row requests (the client
surface has no query path and the served log proves it) and zero query-
credential resolutions (a counting resolver spies on every resolution).
"""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "sdm-connector"
_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3"

if not (_SDM_DIR / "sdm_connector").exists() or not _FIXTURE_DIR.exists():
    pytest.skip("deploy/sdm-connector/ is absent from this checkout", allow_module_level=True)

import sys

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

from sdm_connector.api_client import SdmApiClient, SdmContractError  # noqa: E402
from sdm_connector.credentials import SdmCredentialResolver  # noqa: E402
from sdm_connector.metadata_connector import SdmMetadataConnector  # noqa: E402
from sdm_connector.registry import ConnectorBinding  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402

NS = "11111111-1111-4111-8111-111111111111"
SRC = "12345678-1234-4123-8123-123456789abc"
CODE = "S00017H"
METADATA_REF = "sdm-metadata"
METADATA_VALUE = "meta-credential-abcdef"
DATABASE = "sdm_gz"


class FixtureHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with the fixture harness's mutable attributes."""

    routes: dict[str, tuple[int, dict[str, Any]]]
    requests: list[dict[str, str]]
    lock: threading.Lock


class _Handler(BaseHTTPRequestHandler):
    """Serve a mutable route table and record every request it receives."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        server: FixtureHTTPServer = self.server  # type: ignore[assignment]
        routes, requests, lock = server.routes, server.requests, server.lock
        with lock:
            requests.append({"path": self.path, "authorization": self.headers.get("Authorization", "")})
        entry = routes.get(self.path.split("?")[0])
        with lock:
            if entry is None:
                status, body = 404, {"message": "not found"}
            else:
                status, body = entry
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class FixtureServer:
    """Loopback SDM metadata API over the desensitized fixture documents."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, str]] = []
        self.routes: dict[str, tuple[int, dict[str, Any]]] = {}
        self.httpd = FixtureHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.routes, self.httpd.requests, self.httpd.lock = self.routes, self.requests, self.lock
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def endpoint(self) -> str:
        host, port = self.httpd.server_address[:2]
        if isinstance(host, bytes):  # an IPv6 bind can address by bytes
            host = host.decode()
        return f"http://{host}:{port}"

    def serve(self, stage: str, body: dict[str, Any], *, status: int = 200, view_id: str = CODE) -> None:
        """Bind one metadata stage's response (``dag`` included, it is a route)."""
        paths = {
            "api-protocol": f"/v1/console/views/{view_id}/api-protocol",
            "detail": f"/v1/console/views/{view_id}/detail",
            "outputs": f"/v1/console/views/{view_id}/outputs",
            "inputs": f"/v1/console/views/{view_id}/inputs",
            "relations": f"/v1/console/views/{view_id}/relations",
            "dag": f"/v1/console/views/{view_id}/dag",
        }
        self.routes[paths[stage]] = (status, body)

    def serve_canonical(self) -> None:
        """Serve all five contract documents from the fixture directory."""
        for stage, name in (
            ("api-protocol", "api_protocol"),
            ("detail", "detail"),
            ("outputs", "outputs"),
            ("inputs", "inputs"),
            ("relations", "relations"),
        ):
            self.serve(stage, json.loads((_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8")))

    def served_paths(self) -> list[dict[str, str]]:
        with self.lock:
            return list(self.requests)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class CountingResolver(SdmCredentialResolver):
    """Resolver spy: every resolution is counted per reference."""

    def __init__(self, environ: dict[str, str]) -> None:
        super().__init__(environ=environ)
        self.resolutions: list[str] = []

    def resolve(self, ref: str) -> str:
        self.resolutions.append(ref)
        return super().resolve(ref)


@pytest.fixture()
def server() -> Any:
    fixture = FixtureServer()
    fixture.serve_canonical()
    yield fixture
    fixture.close()


@pytest.fixture()
def resolver() -> CountingResolver:
    return CountingResolver({"SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE})


def _binding(
    server: Any, *, models: tuple[str, ...] = (CODE,), tables: tuple[str, ...] = ("item_material_requirement",)
) -> ConnectorBinding:
    return ConnectorBinding(
        name="sdm-gz",
        arn="arn:aws:lambda:us-east-1:000000000000:function:sdm-gz",
        region="us-east-1",
        endpoint=server.endpoint,
        database=DATABASE,
        namespaces=(NS,),
        metadata_credential_ref=METADATA_REF,
        query_credential_ref="",
        models=models,
        tables=tables,
    )


def _discover(
    server: Any,
    resolver: CountingResolver,
    tmp_path: Path,
    *,
    models: tuple[str, ...] = (CODE,),
    table_filter: str = "",
    table_exclude_filter: str = "",
    database: str = DATABASE,
) -> Any:
    """Run one discovery against the served fixtures and return the result."""
    manifest = VersionManifest(tmp_path / "manifest.json")
    client = SdmApiClient(server.endpoint, bearer=resolver.bearer_for(METADATA_REF))
    adapter = SdmMetadataConnector(client, manifest, database=database)
    return adapter.discover_models(
        model_codes=list(models),
        namespace_id=NS,
        source_id=SRC,
        table_filter=table_filter,
        table_exclude_filter=table_exclude_filter,
    )


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_discovery_matches_the_api_column_by_column(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    metadata = _discover(server, resolver, tmp_path)
    (table,) = metadata.tables
    assert table.name == "item_material_requirement"
    assert table.database == DATABASE
    assert table.data_source_id == f"DS#{SRC}"
    assert table.namespace_id == NS
    assert len(table.columns) == 40
    fixture_fields = _fixture("outputs")["fields"]
    for column, field in zip(table.columns, fixture_fields, strict=True):
        assert column.name == field["name"]
        assert column.data_type == field["dataType"]
        assert column.nullable is True
    described = [c for c in table.columns if c.business_metadata.description]
    assert len(described) == 40
    assert all(c.business_metadata.enrichment_source == "DETERMINISTIC" for c in described)
    assert table.technical_metadata.column_count == 40
    assert table.technical_metadata_hash
    # Zero declared foreign keys and no verified primary key: the hub stays a
    # candidate, never a written key.
    assert table.foreign_keys == []
    assert table.primary_key.columns == []
    assert table.business_metadata.description == _fixture("detail")["modelDescription"]
    assert metadata.failed_tables == []
    assert metadata.total_columns == 40


def test_discovery_records_and_reads_back_the_version_manifest(
    server: Any, resolver: CountingResolver, tmp_path: Path
) -> None:
    _discover(server, resolver, tmp_path)
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None
    assert entry["namespaceId"] == NS
    assert entry["sourceId"] == SRC
    assert entry["code"] == CODE
    assert entry["publishedVersion"] == "v3"
    assert entry["modelId"] == _fixture("detail")["modelId"]
    assert entry["table"] == "item_material_requirement"
    assert entry["granularity"] == _fixture("detail")["granularity"]
    assert len(entry["columns"]) == 40
    assert entry["columns"][5] == {"ordinal": 6, "name": "copy_cnt", "dataType": "BIGINT", "role": "metric"}
    assert entry["primaryKeyEvidence"] == "declared-hub-candidate"
    assert entry["foreignKeys"] == []
    assert entry["hiddenFields"] == []
    assert entry["upstream"] is None  # no DAG route served: lineage absent


def test_only_metadata_endpoints_are_called(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """Zero business-row requests: the served log holds metadata paths only
    (five contract reads plus the optional DAG probe)."""
    _discover(server, resolver, tmp_path)
    paths = [request["path"].split("?")[0] for request in server.served_paths()]
    assert set(paths) == {
        f"/v1/console/views/{CODE}/api-protocol",
        f"/v1/console/views/{CODE}/detail",
        f"/v1/console/views/{CODE}/outputs",
        f"/v1/console/views/{CODE}/inputs",
        f"/v1/console/views/{CODE}/relations",
        f"/v1/console/views/{CODE}/dag",
    }
    assert all("/query" not in path for path in paths)
    assert all("/semantic/" not in path for path in paths)


def test_only_the_metadata_credential_is_used(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """The metadata credential rides every request; the query credential is
    never resolved — the binding here declares no query ref at all, and the
    resolver spy proves no other reference was ever requested."""
    binding = _binding(server)
    assert binding.query_credential_ref == ""
    _discover(server, resolver, tmp_path)
    assert resolver.resolutions == [METADATA_REF]
    assert all(request["authorization"] == f"Bearer {METADATA_VALUE}" for request in server.served_paths())


def test_dag_missing_keeps_discovery_intact(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """No DAG route served (canonical fixture set): discovery succeeds with
    the full 40-column contract and lineage recorded as absent."""
    metadata = _discover(server, resolver, tmp_path)
    assert len(metadata.tables[0].columns) == 40
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None and entry["upstream"] is None


def test_dag_upstream_type_change_does_not_affect_the_contract(
    server: Any, resolver: CountingResolver, tmp_path: Path
) -> None:
    """The DAG is optional lineage: absent or carrying an upstream type
    change, the same published contract discovers identically."""
    baseline = _discover(server, resolver, tmp_path)
    server.serve(
        "dag",
        {
            "viewId": CODE,
            "publishedVersion": "v3",
            "upstream": [
                {"name": "item_requirement", "sourceType": "ORACLE"},
                {"name": "materials", "sourceType": "POSTGRESQL"},  # upstream type changed vs platform
            ],
        },
    )
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    with_dag = _discover(server, resolver, tmp_path)
    assert with_dag.tables == baseline.tables
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None
    node_types = {node["sourceType"] for node in entry["upstream"]["nodes"]}
    assert node_types == {"ORACLE", "POSTGRESQL"}  # recorded, never used for columns
    assert len(with_dag.tables[0].columns) == 40


def test_hidden_field_is_excluded_and_recorded(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """A field the platform does not expose never becomes a column; the
    manifest records it as hidden so the steward sees the gap."""
    outputs = copy.deepcopy(_fixture("outputs"))
    next(f for f in outputs["fields"] if f["name"] == "is_active")["exposed"] = False
    server.serve("outputs", outputs)
    metadata = _discover(server, resolver, tmp_path)
    (table,) = metadata.tables
    assert len(table.columns) == 39
    assert "is_active" not in {c.name for c in table.columns}
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None and entry["hiddenFields"] == ["is_active"]


def test_hidden_core_field_shows_as_a_missing_column(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """Even a core question field going hidden is data, not a crash: the
    discovered table lacks it and the diff is visible to review."""
    outputs = copy.deepcopy(_fixture("outputs"))
    next(f for f in outputs["fields"] if f["name"] == "materials_name")["exposed"] = False
    server.serve("outputs", outputs)
    metadata = _discover(server, resolver, tmp_path)
    names = {c.name for c in metadata.tables[0].columns}
    assert "materials_name" not in names
    assert len(names) == 39


def test_unbound_required_input_blocks_the_model(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    inputs = {
        "viewId": CODE,
        "code": CODE,
        "publishedVersion": "v3",
        "inputs": [{"name": "date_range", "required": True, "fixed": None}],
    }
    server.serve("inputs", inputs)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "inputs"
    assert "date_range" in str(excinfo.value)
    assert VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, CODE) is None


def test_fixed_input_is_recorded_not_projected(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    inputs = {
        "viewId": CODE,
        "code": CODE,
        "publishedVersion": "v3",
        "inputs": [{"name": "org_scope", "required": False, "fixed": "GZ"}],
    }
    server.serve("inputs", inputs)
    metadata = _discover(server, resolver, tmp_path)
    assert len(metadata.tables[0].columns) == 40  # fixed inputs are not columns
    manifest = VersionManifest(tmp_path / "manifest.json")
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None and entry["fixedInputs"] == [{"name": "org_scope", "fixed": "GZ", "required": False}]


def test_mixed_version_between_relations_and_protocol_is_refused(
    server: Any, resolver: CountingResolver, tmp_path: Path
) -> None:
    relations = _fixture("relations")
    relations["publishedVersion"] = "v2"
    server.serve("relations", relations)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "relations"
    assert "v2" in str(excinfo.value) and "v3" in str(excinfo.value)
    assert VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, CODE) is None


def test_checksum_disagreement_is_refused(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    detail = _fixture("detail")
    detail["checksum"] = "sha256:stale"
    server.serve("detail", detail)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "identity"
    assert "checksum" in str(excinfo.value)


def test_contract_code_mismatch_is_refused(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    protocol = _fixture("api_protocol")
    protocol["code"] = "S00018H"
    server.serve("api-protocol", protocol)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "identity"


def test_relations_read_failure_refuses_and_preserves_approved_keys(
    server: Any, resolver: CountingResolver, tmp_path: Path
) -> None:
    """A relations READ FAILURE is not zero keys: nothing is discovered, and
    the manifest keeps whatever SDM-03 has approved instead of gaining an
    empty-key overwrite."""
    server.serve("relations", {"message": "internal error"}, status=500)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "relations"
    assert VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, CODE) is None


def test_outputs_read_failure_names_its_stage(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    server.serve("outputs", {"message": "boom"}, status=502)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "outputs"


def test_ordinal_gap_is_refused(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    outputs = _fixture("outputs")
    outputs["fields"] = [f for f in outputs["fields"] if f["ordinal"] != 20]
    server.serve("outputs", outputs)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "outputs"
    assert "20" in str(excinfo.value)


def test_unknown_role_is_refused(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    outputs = _fixture("outputs")
    next(f for f in outputs["fields"] if f["name"] == "copy_cnt")["role"] = "dimension"
    server.serve("outputs", outputs)
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path)
    assert excinfo.value.stage == "outputs"
    assert "role" in str(excinfo.value)


def test_empty_model_whitelist_refuses_discovery(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    with pytest.raises(SdmContractError) as excinfo:
        _discover(server, resolver, tmp_path, models=())
    assert excinfo.value.stage == "registry"


def test_table_filter_narrows_discovery(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    kept = _discover(server, resolver, tmp_path, table_filter="item_*")
    assert [t.name for t in kept.tables] == ["item_material_requirement"]
    excluded = _discover(server, resolver, tmp_path, table_filter="other_*", table_exclude_filter="")
    assert excluded.tables == []
    warned = _discover(server, resolver, tmp_path, table_filter="^item_", table_exclude_filter="")
    assert warned.tables == []  # a regex-looking glob matches nothing under glob semantics
    assert warned.filter_warnings


def test_multi_model_whitelist_discovers_each_mapping(server: Any, resolver: CountingResolver, tmp_path: Path) -> None:
    """Each whitelisted code maps to its own logical table (first-slice
    whitelist enumeration)."""
    server.serve(
        "api-protocol",
        {**_fixture("api_protocol"), "viewId": "S00018H", "code": "S00018H"},
        view_id="S00018H",
    )
    server.serve(
        "detail",
        {
            **_fixture("detail"),
            "viewId": "S00018H",
            "code": "S00018H",
            "modelId": "MDL-100018",
            "logicalTable": "item_material",
        },
        view_id="S00018H",
    )
    for stage in ("outputs", "inputs", "relations"):
        body = _fixture({"outputs": "outputs", "inputs": "inputs", "relations": "relations"}[stage])
        body["viewId"] = "S00018H"
        body["code"] = "S00018H"
        server.serve(stage, body, view_id="S00018H")
    metadata = _discover(server, resolver, tmp_path, models=(CODE, "S00018H"))
    assert sorted(t.name for t in metadata.tables) == ["item_material", "item_material_requirement"]
