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

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "sdm-connector"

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
