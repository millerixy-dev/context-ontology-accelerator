# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Shared harness for the VS-SDM-03 test files.

Not collected by pytest (the module name does not start with ``test_``). It
reuses the VS-SDM-02 harness pieces read-only (fixture server, connector
constants) and adds the SDM-03 evidence fixtures: synthetic, desensitized
result rows for ``item_material_requirement`` that carry two materials under
one Hub ``id`` — the array expansion that makes a Hub-only key wrong.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

if str(_REPO_ROOT / "tests" / "unit") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "tests" / "unit"))

# isort: off

from vs_sdm_02_harness import (  # noqa: E402,F401  — re-exported for SDM-03 suites
    ARN,
    CODE,
    DATABASE,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    SRC,
    CountingResolver,
    FakeDataZone,
    FixtureServer,
)

# isort: on

GRANULARITY = "一行一条事项材料要求记录"
MODEL_VERSION = "v3"

# The approved, visible projection an SDM-02 scan leaves behind: every column
# a binding may reference, in the contract's ordinal order (subset shown).
VISIBLE_COLUMNS = (
    "id",
    "materials_id",
    "materials_name",
    "materials_type",
    "material_necessity",
    "copy_cnt",
    "page_format",
)

# One matter, two materials: the composite candidate must mint two subjects.
MATERIAL_ROWS = (
    {
        "id": 9001,
        "materials_id": "M-0001",
        "materials_name": "营业执照副本",
        "materials_type": "证照",
        "material_necessity": True,
        "copy_cnt": 1,
        "page_format": "2026-11-03",
    },
    {
        "id": 9001,
        "materials_id": "M-0002",
        "materials_name": "法定代表人授权书",
        "materials_type": "授权",
        "material_necessity": False,
        "copy_cnt": 2,
        "page_format": "2026-11-03",
    },
)

TABLE_NAME = "item_material_requirement"
TABLE_ID = f"{DATABASE}.{TABLE_NAME}"
TARGET_TABLE = "matter"
SOURCES_TABLE = "vs-sdm03-sources"
NAMESPACES_TABLE = "vs-sdm03-namespaces"
DOMAIN_ID = "dz-sdm03"
PROJECT_ID = "proj-sdm03"
BUCKET_NAME = "vs-sdm03-backup"
ALLOWED_ORIGIN = "http://127.0.0.1:3000"

# Publish phase: the acceptance domain describe_schema reads, distinct from the
# catalog domain the binding edits.
ACCEPTANCE_NS = "22222222-2222-4222-8222-222222222222"
ACCEPTANCE_DOMAIN = "sdm_acceptance"
OPERATOR = "sdm-binding-workflow"
READ_ENDPOINT = "http://127.0.0.1:3031/coa/query"
ONTOLOGY_PREFIX = "http://coa.local/sdm/"
REVIEW_RESOURCE = "/namespaces/{namespaceId}/sources/{sourceId}/tables/{tableId}/review"

# The four business properties the acceptance questions ask for, on approved
# columns (task 2.1: 名称、份数、必需性、类型).
BUSINESS_COLUMNS = ("materials_name", "copy_cnt", "material_necessity", "materials_type")


class BindingDataZone(FakeDataZone):
    """FakeDataZone plus the exact-name lookup the native review routes use."""

    def find_asset_by_name(self, *, project_id: str, name: str, max_pages: int = 20) -> Any | None:
        from coa_common.metadata_store.base import AssetResult

        with self.lock:
            for asset_id, item in self.assets.items():
                if item["name"] == name:
                    return AssetResult(asset_id=asset_id, name=item["name"], project_id=project_id)
        return None


@dataclass
class BindingStack:
    """What one binding test works against: moto tables, the SDM fixture API,
    the in-memory DataZone store and the native handler modules."""

    resource: Any
    server: FixtureServer
    fake: FakeDataZone
    sources_handler: ModuleType
    routes: ModuleType


def native_sources_modules() -> tuple[ModuleType, ModuleType]:
    """The native handler modules, sources_handler first (import cycle)."""
    import importlib

    sources_handler = importlib.import_module("coa_sources.api.sources_handler")
    database_routes = importlib.import_module("coa_sources.api.database_routes")
    return sources_handler, database_routes


def discovered_sdm_metadata(server: FixtureServer, manifest_path: Path) -> Any:
    """The real adapter's metadata for the whitelisted S00017H contract."""
    from sdm_connector.api_client import SdmApiClient
    from sdm_connector.metadata_connector import SdmMetadataConnector
    from sdm_connector.version_manifest import VersionManifest

    client = SdmApiClient(server.endpoint, bearer=f"Bearer {METADATA_VALUE}")
    connector = SdmMetadataConnector(client, VersionManifest(manifest_path), database=DATABASE)
    return connector.discover_models(
        model_codes=[CODE],
        namespace_id=NS,
        source_id=SRC,
        table_filter=TABLE_NAME,
        table_exclude_filter="",
    )


def discovery_snapshot(manifest_path: Path, code: str = CODE) -> dict[str, Any]:
    """The immutable discovery snapshot the recorded scan entry cites.

    The binding publish and the executor both consume this exact snapshot:
    the digest it carries is the approval reference 03 records and 04
    re-checks before any business read.
    """
    from sdm_connector.version_manifest import VersionManifest

    manifest = VersionManifest(manifest_path)
    entry = manifest.entry(NS, SRC, code)
    if entry is None:
        raise AssertionError(f"no discovery entry recorded for {NS}/{SRC}/{code}")
    snapshot = manifest.snapshot(NS, SRC, code, str(entry["contractDigest"]))
    if snapshot is None:
        raise AssertionError(f"no discovery snapshot recorded for {NS}/{SRC}/{code}")
    return snapshot


def _patch_native_sources(monkeypatch: Any, fake: FakeDataZone) -> None:
    """Point the baked handler constants and client factories at this test's
    backend, whichever module imported first in the shared pytest process."""
    from coa_common.metadata_store import reader as metadata_reader
    from coa_sources.database import metadata_writer

    sources_handler, database_routes = native_sources_modules()
    monkeypatch.setattr(sources_handler, "_SOURCES_TABLE", SOURCES_TABLE)
    monkeypatch.setattr(sources_handler, "_NAMESPACES_TABLE", NAMESPACES_TABLE)
    monkeypatch.setattr(sources_handler, "_SMUS_DOMAIN_ID", DOMAIN_ID)
    monkeypatch.setattr(sources_handler, "_BUCKET_NAME", BUCKET_NAME)
    monkeypatch.setattr(sources_handler, "_AWS_REGION", "us-east-1")
    monkeypatch.setattr(sources_handler, "_dao", None)
    monkeypatch.setattr(sources_handler, "_ns_dao", None)
    monkeypatch.setattr(sources_handler, "_scan_dao", None)
    monkeypatch.setattr(database_routes, "_SMUS_DOMAIN_ID", DOMAIN_ID)
    monkeypatch.setattr(database_routes, "SMUSClient", lambda **_kwargs: fake)
    monkeypatch.setattr(metadata_writer, "SMUSClient", lambda **_kwargs: fake)
    monkeypatch.setattr(metadata_reader, "_client", lambda _domain_id, _session_name: fake)


@contextmanager
def binding_stack(monkeypatch: Any, tmp_path: Path) -> Iterator[BindingStack]:
    """Moto backend plus the real adapter output: a first-scan-equivalent
    asset pair (the whitelisted SDM table and a plain target table) over the
    fake DataZone store, with the native handler modules wired to both."""
    import boto3
    from coa_common.domain_models import Column, DiscoveredMetadata, Table
    from coa_sources.database.metadata_writer import write_to_datazone
    from moto import mock_aws

    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("PROJECT_ACCESS_ROLE_ARN", raising=False)
    monkeypatch.setenv("ALLOWED_ORIGIN", ALLOWED_ORIGIN)

    server = FixtureServer()
    server.serve_canonical()
    fake = BindingDataZone()
    sources_handler, database_routes = native_sources_modules()
    try:
        with mock_aws():
            _patch_native_sources(monkeypatch, fake)
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            for name in (SOURCES_TABLE, NAMESPACES_TABLE):
                resource.create_table(
                    TableName=name,
                    KeySchema=[
                        {"AttributeName": "PK", "KeyType": "HASH"},
                        {"AttributeName": "SK", "KeyType": "RANGE"},
                    ],
                    AttributeDefinitions=[
                        {"AttributeName": "PK", "AttributeType": "S"},
                        {"AttributeName": "SK", "AttributeType": "S"},
                    ],
                    BillingMode="PAY_PER_REQUEST",
                )
            resource.Table(NAMESPACES_TABLE).put_item(
                Item={"PK": f"NS#{NS}", "SK": "METADATA", "dataZoneProjectId": PROJECT_ID}
            )
            resource.Table(SOURCES_TABLE).put_item(
                Item={
                    "PK": f"NS#{NS}",
                    "SK": f"SRC#{SRC}",
                    "sourceId": SRC,
                    "namespaceId": NS,
                    "sourceType": "DATABASE",
                    "sourceSubType": "CUSTOM_CONNECTOR",
                    "status": "PENDING_REVIEW",
                    "metadataEnrichmentEnabled": False,
                    "tablesApproved": 0,
                    "discoveredSchemas": [DATABASE],
                    "configuration": {
                        "connectorFunctionArn": ARN,
                        "databaseName": DATABASE,
                        "tableFilter": TABLE_NAME,
                    },
                }
            )
            metadata = discovered_sdm_metadata(server, tmp_path / "manifest.json")
            # The S00017H contract hides the physical join column, but the SDM
            # relation document declares a verified outbound on it; the native
            # editor validates FK columns against the table's stored columns.
            for table in metadata.tables:
                if table.name == TABLE_NAME:
                    table.columns.append(Column(name="matter_id", data_type="BIGINT"))
            # The pipeline's datasourceId is the SK form "DS#<uuid>", and the
            # asset name embeds it verbatim; _find_table_asset expects that.
            write_to_datazone(domain_id=DOMAIN_ID, project_id=PROJECT_ID, metadata=metadata, data_source_id=f"DS#{SRC}")
            # A plain same-source table a verified relation may point at; the
            # native key editor validates foreign-key targets within one source.
            matter = Table(
                name=TARGET_TABLE,
                database=DATABASE,
                data_source_id=SRC,
                namespace_id=NS,
                columns=[
                    Column(name="id", data_type="BIGINT"),
                    Column(name="name", data_type="VARCHAR"),
                ],
            )
            write_to_datazone(
                domain_id=DOMAIN_ID,
                project_id=PROJECT_ID,
                metadata=DiscoveredMetadata(tables=[matter]),
                data_source_id=f"DS#{SRC}",
            )
            yield BindingStack(
                resource=resource, server=server, fake=fake, sources_handler=sources_handler, routes=database_routes
            )
    finally:
        server.close()


class RecordingHandler:
    """Records which native routes the workflow actually calls."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.events: list[tuple[str, str]] = []

    def __call__(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        self.events.append((event["httpMethod"], event["path"]))
        return self._handler(event, context)


def _proxy_event(
    resource: str, path_parameters: dict[str, str], method: str, body: dict[str, Any] | None
) -> dict[str, Any]:
    path = resource
    for name, value in path_parameters.items():
        path = path.replace(f"{{{name}}}", value)
    return {
        "resource": resource,
        "path": path,
        "httpMethod": method,
        "headers": {},
        "queryStringParameters": {},
        "pathParameters": path_parameters,
        "requestContext": {"authorizer": {"principalId": OPERATOR, "context": {}}},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def approve_table(stack: BindingStack, table_id: str) -> dict[str, Any]:
    """The steward's native review decision on one table (PUT review route)."""
    response = stack.sources_handler.handler(
        _proxy_event(
            REVIEW_RESOURCE,
            {"namespaceId": NS, "sourceId": SRC, "tableId": table_id},
            "PUT",
            {"decision": "APPROVED"},
        ),
        None,
    )
    assert response["statusCode"] == 200, response.get("body")
    return json.loads(response["body"])


class ApprovedCatalogReader:
    """Catalog-side adapter: the approved-only projection over the stack.

    Reads the same ``build_catalog`` shape the engine's HTTP catalog endpoint
    serves, through the stack's moto tables and in-memory DataZone store —
    the real projection code, no HTTP hop.
    """

    def __init__(self, stack: BindingStack) -> None:
        self._stack = stack

    def read_approved(self, namespace_id: str, source_id: str) -> dict[str, Any]:
        import sys

        engine_local = str(Path(__file__).resolve().parents[2] / "deploy" / "macos" / "vs-onto-engine-local")
        if engine_local not in sys.path:
            sys.path.insert(0, engine_local)
        from coa_common.metadata_store.reader import read_assets_for_datasource
        from data_catalog_endpoint import build_catalog

        return build_catalog(
            self._stack.resource.Table(SOURCES_TABLE),
            self._stack.resource.Table(NAMESPACES_TABLE),
            read_assets_for_datasource,
            f"DS#{source_id}",
            DOMAIN_ID,
        )


class InProcessInducer:
    """Model-side adapter: the real strategy over the approved catalog.

    Induction runs the engine's actual ontology builder and R2RML writer in
    process (no embedding pipeline: every table is novel with zero matches).
    Proposal reuse mirrors the route's duplicate detection — the REAL
    structural-fingerprint function, matched against this store's accepted
    proposals; a match returns the stored artifacts flagged ``duplicate_of``
    so the workflow's verification chain still runs over them.
    """

    def __init__(self) -> None:
        self.proposals: dict[str, dict[str, str]] = {}
        self.counter = 0

    def induce(self, *, catalog: dict[str, Any], ontology_prefix: str, code: str) -> Any:
        from sdm_connector.binding_candidate import InductionArtifacts

        tables = self._catalog_tables(catalog)
        fingerprint = self._fingerprint(tables)
        existing = self.proposals.get(fingerprint)
        if existing is not None:
            return InductionArtifacts(
                proposal_id=existing["proposalId"],
                structural_fingerprint=fingerprint,
                ontology_turtle=existing["ontology.ttl"],
                r2rml_turtle=existing["r2rml.ttl"],
                duplicate_of=existing["proposalId"],
            )
        strategy = self._strategy()
        proposal_graph, novel_tables = strategy._build_proposal_ontology(ontology_prefix, tables, [])
        r2rml_graph = strategy.build_r2rml(ontology_prefix, tables, novel_tables, proposal_graph)
        self.counter += 1
        proposal_id = f"proposal-{self.counter}"
        artifacts = InductionArtifacts(
            proposal_id=proposal_id,
            structural_fingerprint=fingerprint,
            ontology_turtle=proposal_graph.serialize(format="turtle"),
            r2rml_turtle=r2rml_graph.serialize(format="turtle"),
        )
        self.proposals[fingerprint] = {
            "proposalId": proposal_id,
            "ontology.ttl": artifacts.ontology_turtle,
            "r2rml.ttl": artifacts.r2rml_turtle,
        }
        return artifacts

    def _catalog_tables(self, catalog: dict[str, Any]) -> list[Any]:
        from coa_ontology.induce_catalog import _catalog_to_tables
        from coa_ontology.inducer.services.data_catalog import CatalogTable

        tables = []
        for tbl_dict in _catalog_to_tables(catalog):
            tbl_dict["datasourceId"] = catalog["datasourceId"]
            tables.append(CatalogTable(**tbl_dict))
        return tables

    @staticmethod
    def _fingerprint(tables: list[Any]) -> str:
        from coa_ontology.induce_catalog import _compute_structural_fingerprint

        return _compute_structural_fingerprint(tables)

    @staticmethod
    def _strategy() -> Any:
        from coa_ontology.inducer.strategies.table_to_ontology import TableToOntologyStrategy

        return TableToOntologyStrategy()


class AcceptanceDomain:
    """The separate acceptance domain a candidate deploys into.

    Real LocalControl + LocalArtifacts over one SQLite state directory: the
    deployer registers a release WITHOUT activating it, so a candidate can
    exist while describe_schema still reports the previously active version.
    """

    def __init__(self, state_dir: Any) -> None:
        from coa_ontology.local import LocalArtifacts, LocalControl, initialize_state

        initialize_state(state_dir, ACCEPTANCE_NS, ACCEPTANCE_DOMAIN, operator=OPERATOR)
        self.state_dir = state_dir
        self.control = LocalControl(state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
        self.artifacts = LocalArtifacts(state_dir)
        self._ontology_ids: dict[str, str] = {}

    def deploy(self, *, code: str, model_version: str, ontology_turtle: str, r2rml_turtle: str) -> str:
        """Register one candidate release; never activates it.

        Re-deploying the same release name is a no-op returning the existing
        release (an engine deploy route would re-register nothing).
        """
        release = f"{code}-{model_version}"
        if release in self._ontology_ids:
            return release
        from coa_ontology.local.artifacts import GraphEntry
        from coa_ontology.local.control import ReleaseGraphRecord
        from coa_ontology.local.graphs import graph_iri_for

        ontology_id = code
        graph_iri = graph_iri_for(ACCEPTANCE_DOMAIN, ontology_id)
        self.control.register_ontology(ACCEPTANCE_DOMAIN, ontology_id, graph_iri, operator=OPERATOR)
        self.artifacts.save_revision(
            ACCEPTANCE_DOMAIN,
            ontology_id,
            "v1",
            {"ontology.ttl": ontology_turtle, "r2rml-mappings.ttl": r2rml_turtle},
        )
        entries = [
            ReleaseGraphRecord(
                domain_key=ACCEPTANCE_DOMAIN,
                release="",
                ontology_id=ontology_id,
                graph_iri=graph_iri,
                revision="v1",
            )
        ]
        graph_entries = [
            GraphEntry(ontology_id=e.ontology_id, graph_iri=e.graph_iri, revision=e.revision) for e in entries
        ]
        self.artifacts.write_release(ACCEPTANCE_DOMAIN, release, graph_entries)
        digest = self.artifacts.manifest_sha256(ACCEPTANCE_DOMAIN, release)
        assert digest is not None
        self.control.register_release(ACCEPTANCE_DOMAIN, release, digest, operator=OPERATOR, graphs=entries)
        self.artifacts.verify_release(ACCEPTANCE_DOMAIN, release)
        self._ontology_ids[release] = ontology_id
        return release

    def seed_active_release(self, release: str, ontology_turtle: str) -> None:
        """Seed an initial deployment and activate it (expected_seq=0)."""
        self.deploy(code="seed", model_version=release, ontology_turtle=ontology_turtle, r2rml_turtle="")
        self.activate(f"seed-{release}", expected_seq=0)

    def activate(self, release: str, *, expected_seq: int) -> None:
        self.control.set_active(
            ACCEPTANCE_DOMAIN,
            release,
            expected_seq=expected_seq,
            operator=OPERATOR,
            dataset="tdb-sdm",
            read_endpoint=READ_ENDPOINT,
        )

    def current_release(self) -> str | None:
        deployment = self.control.current_deployment(ACCEPTANCE_DOMAIN)
        return None if deployment is None else str(deployment.release)

    def release_turtles(self, release: str) -> dict[str, str]:
        """The named-graph turtles of a release, for the describe_schema stub."""
        from coa_ontology.local.graphs import graph_iri_for

        ontology_id = self._ontology_ids[release]
        turtle = self.artifacts.read_revision_file(ACCEPTANCE_DOMAIN, ontology_id, "v1", "ontology.ttl")
        assert turtle is not None
        return {graph_iri_for(ACCEPTANCE_DOMAIN, ontology_id): turtle}


def describe_schema_schema(domain: AcceptanceDomain) -> Any:
    """The real describe_schema resolution against the acceptance domain.

    resolve_schema runs its real control path (read-only LocalControl,
    namespace resolution, release graphs, reader-endpoint validation); only
    the Fuseki adapter is a controlled stand-in that derives classes and
    properties from the ACTUAL release artifact turtles, in the real
    adapter's response shape.
    """
    from coa_mcp.local_discovery import resolve_schema

    def factory(_slot: Any, _domain_key: str) -> Any:
        return _TurtleSchemaAdapter(domain)

    result = resolve_schema(
        domain.state_dir,
        ACCEPTANCE_NS,
        limit=50,
        include_properties=True,
        class_filter=None,
        username="reader",
        password="unused",
        adapter_factory=factory,
    )
    assert result.error is None, result.error
    assert result.payload is not None
    return result.payload


class _TurtleSchemaAdapter:
    """Stand-in for the Fuseki adapter over the release's own OWL turtles."""

    def __init__(self, domain: AcceptanceDomain) -> None:
        self._domain = domain

    def get_namespace_schema(self, graph_names: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        from rdflib import OWL, RDF, RDFS
        from rdflib import Graph as RDFGraph

        classes: dict[str, dict[str, Any]] = {}
        release = self._domain.current_release()
        assert release is not None
        turtles = self._domain.release_turtles(release)
        for graph_name in graph_names:
            turtle = turtles.get(graph_name)
            if turtle is None:
                continue
            graph = RDFGraph()
            graph.parse(data=turtle, format="turtle")
            class_iris = {s for s, _p, o in graph.triples((None, RDF.type, OWL.Class))}
            for class_iri in sorted(class_iris, key=str):
                item: dict[str, Any] = {"uri": str(class_iri), "label": _label(graph, class_iri), "properties": []}
                for prop in graph.subjects(RDFS.domain, class_iri):
                    prop_types = set(graph.objects(prop, RDF.type))
                    if prop_types & {OWL.DatatypeProperty, OWL.ObjectProperty}:
                        entry = {"uri": str(prop), "label": _label(graph, prop)}
                        ranges = list(graph.objects(prop, RDFS.range))
                        if ranges:
                            entry["range"] = str(ranges[0])
                        item["properties"].append(entry)
                classes[str(class_iri)] = item
        return classes


def _label(graph: Any, subject: Any) -> str:
    from rdflib import RDFS

    labels = list(graph.objects(subject, RDFS.label))
    return str(labels[0]) if labels else str(subject).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
