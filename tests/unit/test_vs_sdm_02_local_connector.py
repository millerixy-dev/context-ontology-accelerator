# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""LocalCustomConnector tests — the EP2 factory swap and its binding checks (VS-SDM-02 task 2.1).

The dedicated worker swaps the native connector factory's ``CUSTOM_CONNECTOR``
slot to :class:`LocalCustomConnector` exactly once at startup. What is pinned
here: the registration contract (swap, idempotence, refusal to replace a
foreign registration, every other factory entry untouched), the deployment-side
binding checks ``test_connection`` runs against the persisted source record —
trusted registry resolution, namespace, database, filter scope, derived catalog
tamper check — with NO cloud fallback for any refusal, and the discovery
delegation, which talks only to the loopback SDM metadata API with the metadata
credential. The claim isolation between the dedicated and generic workers is
pinned in ``test_vs_sdm_02_worker_entry.py``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"

if not (_SDM_DIR / "sdm_connector").exists():
    pytest.skip("deploy/shared/sdm-connector/ is absent from this checkout", allow_module_level=True)

# isort: off

from vs_sdm_02_harness import (  # noqa: E402
    ARN,
    CODE,
    DATABASE,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    SRC,
    FixtureServer,
)

from sdm_connector.local_connector import LocalCustomConnector, register_local_connector  # noqa: E402
from sdm_connector.registry import ConnectorRegistry, RegistryRefusal  # noqa: E402

# isort: on

OTHER_NS = "22222222-2222-4222-8222-222222222222"


@pytest.fixture()
def connector_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clean endpoint env so moto owns DynamoDB; pin region and prefix."""
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("RESOURCE_PREFIX", "vs")
    monkeypatch.setenv("SOURCES_TABLE", "test-sources")
    yield


@pytest.fixture(autouse=True)
def factory_slot() -> Iterator[None]:
    """Preserve the native connector factory mapping around every registration."""
    from coa_sources.database.connectors import CONNECTOR_REGISTRY

    snapshot = dict(CONNECTOR_REGISTRY)
    try:
        yield
    finally:
        CONNECTOR_REGISTRY.clear()
        CONNECTOR_REGISTRY.update(snapshot)


@pytest.fixture()
def sources(connector_env: None) -> Iterator[Any]:
    """One moto backend holding the sources table."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName="test-sources",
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
        yield resource


def _put_source(
    resource: Any,
    *,
    configuration: dict[str, Any] | None = None,
    catalog: str | None = None,
) -> None:
    """One CUSTOM_CONNECTOR source row for the SDM binding."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    item: dict[str, Any] = {
        "PK": f"NS#{NS}",
        "SK": f"SRC#{SRC}",
        "sourceId": SRC,
        "namespaceId": NS,
        "sourceType": "DATABASE",
        "sourceSubType": "CUSTOM_CONNECTOR",
        "status": "SCANNING",
        "metadataEnrichmentEnabled": False,
        "athenaDataCatalogName": catalog if catalog is not None else derive_catalog_name(SRC),
        "configuration": configuration
        if configuration is not None
        else {"connectorFunctionArn": ARN, "tableFilter": "item_material_requirement", "databaseName": DATABASE},
    }
    resource.Table("test-sources").put_item(Item=item)


def _registry_file(tmp_path: Path, **overrides: Any) -> str:
    """Write the trusted registry file with one SDM binding, returning its path."""
    entry: dict[str, Any] = {
        "type": "sdm",
        "arn": ARN,
        "endpoint": "https://sdm.example.invalid",
        "database": DATABASE,
        "namespaces": [NS],
        "metadataCredentialRef": METADATA_REF,
        "models": [CODE],
        "tables": ["item_material_requirement"],
    }
    entry.update(overrides)
    path = tmp_path / "sdm-registry.json"
    path.write_text(json.dumps({"connectors": {"sdm-gz": entry}}), encoding="utf-8")
    return str(path)


def _config(catalog: str) -> dict[str, Any]:
    """The connector config the native discovery handler maps for this source."""
    return {
        "database_name": DATABASE,
        "athena_data_catalog_name": catalog,
        "namespace_id": NS,
        "data_source_id": f"DS#{SRC}",
        "source_sub_type": "CUSTOM_CONNECTOR",
    }


def _registered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: Any) -> LocalCustomConnector:
    """Point the connector at a written registry file and swap the factory slot."""
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", _registry_file(tmp_path, **overrides))
    register_local_connector()
    return LocalCustomConnector()


def test_registration_swaps_only_the_custom_connector_slot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One factory slot opens; every other sub-type keeps its native connector."""
    from coa_control_plane_server.models.source_sub_type import SourceSubType
    from coa_sources.database.connectors import CONNECTOR_REGISTRY, CustomConnector, get_connector

    assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is CustomConnector
    _registered(monkeypatch, tmp_path)
    assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is LocalCustomConnector
    assert isinstance(get_connector(SourceSubType.CUSTOM_CONNECTOR), LocalCustomConnector)
    # DATABRICKS_SQL_WAREHOUSE shares the native CustomConnector class and must
    # never be swept up by the swap; the other slots stay their own classes.
    assert CONNECTOR_REGISTRY[SourceSubType.DATABRICKS_SQL_WAREHOUSE] is CustomConnector
    for sub_type in (SourceSubType.GLUE_DATABASE, SourceSubType.JDBC_DATABASE):
        assert CONNECTOR_REGISTRY[sub_type] is not LocalCustomConnector

    register_local_connector()  # idempotent
    assert CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] is LocalCustomConnector


def test_registration_refuses_a_foreign_slot(tmp_path: Path, factory_slot: None) -> None:
    """A mapping that is not the native factory's state is not silently replaced."""
    from coa_control_plane_server.models.source_sub_type import SourceSubType
    from coa_sources.database.connectors import CONNECTOR_REGISTRY

    CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] = object
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SDM_CONNECTOR_REGISTRY", _registry_file(tmp_path))
    try:
        with pytest.raises(RuntimeError, match="refusing to replace"):
            register_local_connector()
    finally:
        monkeypatch.undo()


def test_connection_accepts_a_registered_source(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored ARN resolves for this namespace, database and filter scope."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    _put_source(sources)
    connector = _registered(monkeypatch, tmp_path)
    result = connector.test_connection(_config(derive_catalog_name(SRC)))
    assert result.success is True
    assert "sdm-gz" in result.message
    assert [c.check for c in result.checks] == ["connector_binding"]
    assert result.checks[0].status == "ok"


def test_connection_refuses_without_cloud_fallback(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown stored ARN fails its check locally; the native connector is
    never reached, so no Athena call can leak to AWS."""
    from coa_sources.database.connectors import CustomConnector
    from coa_sources.database.connectors.base import ConnectionTestResult

    def _forbidden(self: Any, config: dict) -> ConnectionTestResult:
        raise AssertionError("the native CustomConnector must not be reached for an unregistered binding")

    _put_source(sources)
    # A registry that does not know this ARN at all: the resolution must refuse
    # locally before any catalog fact is consulted.
    connector = _registered(
        monkeypatch,
        tmp_path,
        arn="arn:aws:lambda:us-east-1:000000000000:function:another-connector",
    )
    monkeypatch.setattr(CustomConnector, "test_connection", _forbidden)
    monkeypatch.setattr(CustomConnector, "discover_metadata", _forbidden)

    result = connector.test_connection(_config("any-catalog"))
    assert result.success is False
    assert result.checks[0].message.startswith("[unknown-connector]")
    assert result.checks[0].status == "failed"


def test_connection_refuses_an_unlisted_namespace(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry binds the connector to named namespaces only."""
    _put_source(sources)
    connector = _registered(monkeypatch, tmp_path, namespaces=[OTHER_NS])
    result = connector.test_connection(_config("any-catalog"))
    assert result.success is False
    assert result.checks[0].message.startswith("[namespace-not-listed]")


def test_connection_refuses_a_database_mismatch(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan's database must be the one the deployer registered."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    _put_source(sources)
    connector = _registered(monkeypatch, tmp_path)
    config = _config(derive_catalog_name(SRC))
    config["database_name"] = "someone_else_db"
    result = connector.test_connection(config)
    assert result.success is False
    assert result.checks[0].message.startswith("[database-mismatch]")


def test_connection_refuses_an_out_of_scope_filter(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tableFilter naming tables outside the registered scope is refused."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    _put_source(sources, configuration={"connectorFunctionArn": ARN, "tableFilter": "secret_*"})
    connector = _registered(monkeypatch, tmp_path)
    result = connector.test_connection(_config(derive_catalog_name(SRC)))
    assert result.success is False
    assert result.checks[0].message.startswith("[filter-out-of-scope]")


def test_connection_refuses_a_moved_or_tampered_record(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Athena catalog name is derived from the source id; a row carrying
    another one is not this deployment's record and is refused."""
    _put_source(sources, catalog="vs-other-source-catalog")
    connector = _registered(monkeypatch, tmp_path)
    result = connector.test_connection(_config("vs-other-source-catalog"))
    assert result.success is False
    assert result.checks[0].message.startswith("[binding-unresolved]")
    assert "moved or tampered" in result.message


def test_connection_refuses_a_row_without_an_arn(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_source(sources, configuration={"tableFilter": "item_material_requirement"})
    connector = _registered(monkeypatch, tmp_path)
    result = connector.test_connection(_config("any-catalog"))
    assert result.success is False
    assert result.checks[0].message.startswith("[binding-unresolved]")


def test_connection_refuses_a_missing_source_row(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _registered(monkeypatch, tmp_path)
    result = connector.test_connection(_config("any-catalog"))
    assert result.success is False
    assert "source record not found" in result.message


def test_discovery_reads_only_the_metadata_api_with_the_metadata_credential(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end delegation: the connector resolves the binding from the source
    row, then talks ONLY to the metadata endpoints, ONLY with the metadata
    credential resolved from the deployment-side environment."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    server = FixtureServer()
    server.serve_canonical()
    try:
        _put_source(sources)
        monkeypatch.setenv("SDM_VERSION_MANIFEST", str(tmp_path / "manifest.json"))
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
        connector = _registered(monkeypatch, tmp_path, endpoint=server.endpoint)
        metadata = connector.discover_metadata(_config(derive_catalog_name(SRC)))

        (table,) = metadata.tables
        assert table.name == "item_material_requirement"
        assert table.database == DATABASE
        assert len(table.columns) == 40
        requests = server.served_paths()
        assert requests, "the SDM metadata API was never called"
        assert all("/semantic/" not in r["path"] and "/query" not in r["path"] for r in requests)
        assert {r["authorization"] for r in requests} == {f"Bearer {METADATA_VALUE}"}
    finally:
        server.close()


def test_discovery_propagates_binding_refusals(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused binding raises; the native handler turns it into the scan's
    client-safe failure — it must never fall through to the cloud connector."""
    _put_source(sources)
    connector = _registered(monkeypatch, tmp_path, namespaces=[OTHER_NS])
    with pytest.raises(RegistryRefusal) as excinfo:
        connector.discover_metadata(_config("any-catalog"))
    assert excinfo.value.reason == "namespace-not-listed"


def test_discovery_applies_the_recorded_table_filter(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source record's tableExcludeFilter narrows discovery; a filter
    excluding every model yields an empty scan, not an error."""
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    server = FixtureServer()
    server.serve_canonical()
    try:
        _put_source(sources, configuration={"connectorFunctionArn": ARN, "tableExcludeFilter": "item_*"})
        monkeypatch.setenv("SDM_VERSION_MANIFEST", str(tmp_path / "manifest.json"))
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
        connector = _registered(monkeypatch, tmp_path, endpoint=server.endpoint)
        metadata = connector.discover_metadata(_config(derive_catalog_name(SRC)))
        assert metadata.tables == []
    finally:
        server.close()


def test_registry_resolution_stays_deterministic(tmp_path: Path, connector_env: None) -> None:
    """The registry file alone decides the binding; asking for a qualified or
    unqualified ARN lands on the same entry."""
    registry = ConnectorRegistry.from_path(_registry_file(tmp_path))
    qualified = f"{ARN}:v1"
    assert registry.binding_for(qualified) is registry.binding_for(ARN)
    binding = registry.resolve(NS, qualified, DATABASE, "item_material_requirement")
    assert binding.name == "sdm-gz"


def test_published_metric_references_are_opt_in(
    sources: Any, tmp_path: Path, connector_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coa_sources.database.connectors.athena_catalog import derive_catalog_name

    server = FixtureServer()
    server.serve_canonical()
    base = {"view_id": CODE, "code": "m_base", "metric_category": "definition", "serving_status": "ready"}
    derived = dict(
        base, code="m_derived", metric_category="derived", lifecycle_status="published", parent_metric_code="m_base"
    )
    rows = [
        {k: v for k, v in derived.items() if k != "lifecycle_status"},
        dict(base, view_id="other"),
        dict(base, code="disabled", serving_status="disabled"),
        dict(derived, code="draft", lifecycle_status="draft"),
        dict(base, expression="private"),
    ]
    server.routes["/v1/console/metrics"] = (200, {"items": rows, "total": len(rows)})
    try:
        _put_source(sources)
        manifest = tmp_path / "manifest.json"
        monkeypatch.setenv("SDM_VERSION_MANIFEST", str(manifest))
        monkeypatch.setenv("SDM_CREDENTIAL_SDM_METADATA", METADATA_VALUE)
        connector = _registered(monkeypatch, tmp_path, endpoint=server.endpoint, discoverMetrics=True)
        metadata = connector.discover_metadata(_config(derive_catalog_name(SRC)))
        assert len(metadata.tables[0].columns) == 40
        (entry,) = json.loads(manifest.read_text())["entries"].values()
        assert entry["metricRefs"] == [
            {"code": "m_base", "metric_category": "definition"},
            {"code": "m_derived", "metric_category": "derived", "parent_metric_code": "m_base"},
        ]
        assert all("/query" not in req["path"] for req in server.served_paths())
    finally:
        server.close()
