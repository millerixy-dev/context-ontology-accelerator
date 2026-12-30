# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""LocalCustomConnector — the EP2 process-local replacement for CUSTOM_CONNECTOR (VS-SDM-02).

The native connector factory (:func:`coa_sources.database.connectors.get_connector`)
constructs its connector with NO arguments from a process-global registry. The
dedicated SDM worker calls :func:`register_local_connector` exactly once at
startup, swapping ``CUSTOM_CONNECTOR`` to this class; no task ever mutates the
mapping. Without that registration the factory keeps the native
``CustomConnector`` — the extension is closed by default.

The connector resolves everything from process-local, read-only configuration
(the trusted registry path and the environment) plus the persisted source
record. It caches no request identity and performs no cloud fallback: a source
whose stored ARN is not in the trusted registry fails its connection check
instead of being handed to the native Athena-backed implementation, so an
unknown binding can never leak to AWS.

The native discovery handler keeps owning the wiring this class must not
duplicate: the stored-ARN namespace-tag re-check
(``require_connector_namespace_binding``) runs in the handler BEFORE
``test_connection``, and the connector config (namespace, database, filters,
catalog name) is mapped by the handler's ``_discover``. This class verifies the
remaining deployment-side facts per source record — the stored ARN resolves in
the trusted registry for this namespace, the database matches the binding, the
table filters stay inside the registered scope, and the derived Athena catalog
name is the one the record carries — then delegates discovery to
:class:`sdm_connector.metadata_connector.SdmMetadataConnector`.

In the domain discovery mode (VS-ONTOLOGY-013) the request's databaseName is
the SDM business-domain id: the registry carries no pre-registered database
to compare, and discovery enumerates the domain's published models instead
of reading a whitelist, re-checking the domain binding on every scan.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import boto3
from botocore.exceptions import ClientError
from coa_sources.database.connectors.athena_catalog import derive_catalog_name
from coa_sources.database.connectors.base import ConnectionCheck, ConnectionTestResult

from sdm_connector.api_client import SdmApiClient
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.metadata_connector import SdmMetadataConnector
from sdm_connector.registry import ConnectorRegistry, RegistryRefusal
from sdm_connector.service_token import ServiceTokenProvider
from sdm_connector.version_manifest import VersionManifest

logger = logging.getLogger("sdm_connector.local_connector")


class LocalCustomConnector:
    """Parameterless ``MetadataConnector`` for registered SDM sources."""

    def __init__(self) -> None:
        """Hold only lazily-loaded process-local config; no request state."""
        self._registry: ConnectorRegistry | None = None
        self._sources: Any = None

    def test_connection(self, config: dict) -> ConnectionTestResult:
        """Verify the source record resolves to a trusted binding, locally.

        No network call beyond the ambient DynamoDB read of the source row:
        the native handler has already re-checked the namespace tag on the
        stored ARN, so what remains is the registry resolution (ARN, namespace,
        database, filter scope) and the derived-catalog check. Any refusal is
        reported with its machine reason and never falls back to the cloud
        connector.
        """
        try:
            binding, _ = self._resolve_binding(config)
        except RegistryRefusal as exc:
            return _refused(exc.reason, exc.message)
        except (CredentialResolutionError, ValueError, ClientError) as exc:
            return _refused("binding-unresolved", str(exc))
        if binding.discovery_mode == "domain":
            message = (
                f"SDM connector '{binding.name}' bound for this source: business-domain discovery mode; "
                "the domain is validated at create time and re-checked on every scan."
            )
        else:
            message = (
                f"SDM connector '{binding.name}' bound for this source: database '{binding.database}', "
                f"{len(binding.models)} model(s) in scope."
            )
        return ConnectionTestResult(
            success=True,
            message=message,
            checks=[
                ConnectionCheck(
                    check="connector_binding",
                    status="ok",
                    message=f"trusted registry entry '{binding.name}' matches the source record",
                )
            ],
        )

    def discover_metadata(self, config: dict) -> Any:
        """Discover the whitelisted models through the SDM metadata API.

        Re-resolves the binding from the source record (cheap, no cloud calls)
        and delegates to :class:`SdmMetadataConnector`, which talks ONLY to the
        metadata endpoints with the metadata credential. Raises on any binding
        or contract refusal; the native handler turns that into the scan's
        client-safe failure.
        """
        binding, configuration = self._resolve_binding(config)
        namespace_id = str(config.get("namespace_id", ""))
        source_id = str(config.get("data_source_id", "")).removeprefix("DS#")
        manifest = VersionManifest(os.environ["SDM_VERSION_MANIFEST"])
        resolver = SdmCredentialResolver()
        client = SdmApiClient(
            binding.endpoint,
            bearer=(
                ServiceTokenProvider(binding.endpoint, resolver, binding.metadata_credential_ref).resolve
                if binding.published_model_codes
                else resolver.bearer_for(binding.metadata_credential_ref)
            ),
            published_model_codes=dict(binding.published_model_codes),
        )
        adapter = SdmMetadataConnector(
            client, manifest, database=str(config.get("database_name", "")), discover_metrics=binding.discover_metrics
        )
        if binding.discovery_mode == "domain":
            return adapter.discover_domain_models(
                domain_code=str(config.get("database_name", "") or "").strip(),
                namespace_id=namespace_id,
                source_id=source_id,
                table_filter=str(configuration.get("tableFilter") or ""),
                table_exclude_filter=str(configuration.get("tableExcludeFilter") or ""),
            )
        return adapter.discover_models(
            model_codes=sorted(binding.models),
            namespace_id=namespace_id,
            source_id=source_id,
            table_filter=str(configuration.get("tableFilter") or ""),
            table_exclude_filter=str(configuration.get("tableExcludeFilter") or ""),
        )

    def _resolve_binding(self, config: dict) -> tuple[Any, dict[str, Any]]:
        """Resolve the trusted binding from the source record, per the spec.

        Reads the persisted source row (the stored configuration blob carries
        the connector ARN and the table filters), then resolves it against the
        trusted registry: unknown ARN, unlisted namespace, database mismatch
        and out-of-scope filters each raise :class:`RegistryRefusal`. The
        derived Athena catalog name must equal the one the record carries —
        the name is derived from the source id at create time, so a mismatch
        means the row was tampered with or moved.
        """
        namespace_id = str(config.get("namespace_id", ""))
        datasource_id = str(config.get("data_source_id", ""))
        source_id = datasource_id.removeprefix("DS#")
        if not namespace_id or not source_id:
            raise ValueError("connector config is missing namespace_id or data_source_id")

        item = self._source_record(namespace_id, source_id)
        if not item:
            raise ValueError(f"source record not found: {datasource_id}")
        raw_configuration = item.get("configuration", "{}")
        parsed = json.loads(raw_configuration) if isinstance(raw_configuration, str) else raw_configuration
        configuration = parsed or {}
        if not isinstance(configuration, dict):
            raise ValueError(f"source record {datasource_id} carries a malformed configuration")

        arn = str(configuration.get("connectorFunctionArn", "") or "")
        if not arn:
            raise ValueError(f"source record {datasource_id} carries no connectorFunctionArn")

        binding = self._load_registry().resolve(
            namespace_id,
            arn,
            str(config.get("database_name", "") or ""),
            str(configuration.get("tableFilter") or ""),
        )

        catalog = str(config.get("athena_data_catalog_name", "") or "")
        expected_catalog = derive_catalog_name(source_id)
        if catalog != expected_catalog:
            raise ValueError(
                f"source {datasource_id} carries Athena data catalog {catalog!r} but its id derives "
                f"{expected_catalog!r}; refusing a moved or tampered record"
            )
        return binding, configuration

    def _load_registry(self) -> ConnectorRegistry:
        """The trusted registry, loaded once per process from its path env."""
        if self._registry is None:
            path = os.environ.get("SDM_CONNECTOR_REGISTRY", "")
            if not path:
                raise ValueError(
                    "SDM_CONNECTOR_REGISTRY is not set; the dedicated worker must provide the trusted "
                    "registry path — there is no default and no cloud fallback"
                )
            self._registry = ConnectorRegistry.from_path(path)
        return self._registry

    def _source_record(self, namespace_id: str, source_id: str) -> dict[str, Any] | None:
        """The sources-table row for this scan, through the ambient endpoint."""
        if self._sources is None:
            table_name = os.environ.get("SOURCES_TABLE", "")
            if not table_name:
                raise ValueError("SOURCES_TABLE is not set; cannot read the source record")
            self._sources = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1")).Table(
                table_name
            )
        return self._sources.get_item(Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"}).get("Item")


def _refused(reason: str, message: str) -> ConnectionTestResult:
    """A connection-check refusal naming the failing deployment-side fact."""
    return ConnectionTestResult(
        success=False,
        message=message,
        checks=[ConnectionCheck(check="connector_binding", status="failed", message=f"[{reason}] {message}")],
    )


def register_local_connector() -> None:
    """Swap ``CUSTOM_CONNECTOR`` to :class:`LocalCustomConnector`, once per process.

    Idempotent for this class; refuses to silently replace a foreign
    registration. ``DATABRICKS_SQL_WAREHOUSE`` and every other entry stay
    native — the extension opens exactly one factory slot on the dedicated
    worker process and nothing else.
    """
    from coa_control_plane_server.models.source_sub_type import SourceSubType
    from coa_sources.database.connectors import CONNECTOR_REGISTRY, CustomConnector

    current = CONNECTOR_REGISTRY.get(SourceSubType.CUSTOM_CONNECTOR)
    if current is LocalCustomConnector:
        return
    if current is not CustomConnector:
        raise RuntimeError(
            f"refusing to replace CUSTOM_CONNECTOR registration {current!r}; the dedicated worker expects "
            "the native factory state"
        )
    CONNECTOR_REGISTRY[SourceSubType.CUSTOM_CONNECTOR] = LocalCustomConnector
    logger.info("sdm_local_connector_registered custom_connector=LocalCustomConnector")
