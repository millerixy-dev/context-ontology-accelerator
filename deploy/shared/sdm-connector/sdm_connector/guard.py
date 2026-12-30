# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Trusted-binding guard in front of the native sources handler (VS-SDM-01).

The dedicated SDM entry binds every sources template to this wrapper instead
of the raw native handler. Native authorization has already passed when the
guard runs (the route group's authorized dispatch does the authorizer round
trip first), so the guard adds the one thing native code cannot know: whether
this request names a connector the deployer trusted, for this namespace, with
this database and filter scope. A request the registry refuses never reaches
the native handler, so no source row, scan job or catalog registration can
result from an unbound ARN.

Scope discipline:

* Only source-creating or connector-config-changing operations are checked
  (create, and the metadata update that can carry a configuration blob or the
  enrichment toggle). Reads, rescans, deletes and table review pass through —
  the scan-time binding re-check and catalog ownership live in native code and
  the management endpoint respectively.
* Only ``CUSTOM_CONNECTOR`` sources may be created through this entry. Ordinary
  Glue/JDBC/Databricks sources belong to the unmodified assembly deployment;
  letting one through here would also write a non-SDM job into the dedicated
  scan-task table.
* In the domain discovery mode (VS-ONTOLOGY-013) the create/update payload's
  ``databaseName`` is the SDM business-domain id. After the registry resolves
  the binding, the guard validates that domain against the documented SDM API
  with the deployment's *metadata* credential — a domain that does not exist,
  is not visible, or cannot be validated refuses the write, so no source row
  is ever persisted with an unverifiable domain binding.
* Failures return the native ``api_response`` shape so callers cannot tell a
  guard refusal from a native one by structure.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from coa_common.response import api_response
from coa_sources.database.connector_binding import unqualified_function_arn

from sdm_connector.api_client import SdmApiClient, SdmApiError, SdmContractError, SdmDomainMissing
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.registry import ConnectorBinding, ConnectorRegistry, RegistryRefusal

logger = logging.getLogger("sdm_connector.guard")

_CREATE_TEMPLATE = "/namespaces/{namespaceId}/sources"
_METADATA_TEMPLATE = "/namespaces/{namespaceId}/sources/{sourceId}/metadata"

# Configuration members the native update path maps to other sub-types. The
# SDM entry manages trusted custom-connector sources only.
_NON_SDM_CONFIG_MEMBERS = ("glueConfiguration", "jdbcConfiguration", "databricksConfiguration", "sparqlConfiguration")


def _default_domain_validator(binding: ConnectorBinding, domain_code: str) -> None:
    """Validate the domain through the ordinary registry face, live.

    A binding may only target a business domain listed by
    ``GET /v1/console/domains/meta/options`` — the plain registry face the
    platform's own asset forms use. The scope-filtered management lists and
    the per-domain detail read are deliberately not consulted.
    """
    client = SdmApiClient(binding.endpoint, bearer=SdmCredentialResolver().bearer_for(binding.metadata_credential_ref))
    if domain_code not in client.domain_codes():
        raise SdmDomainMissing(
            "domain-validate",
            f"business domain '{domain_code}' is not registered under the domain options face",
        )


class BindingGuard:
    """Wrap the native sources handler with the trusted-binding constraints."""

    def __init__(
        self,
        registry: ConnectorRegistry,
        native_handler: Any,
        domain_validator: Callable[[ConnectorBinding, str], None] | None = None,
    ) -> None:
        """Bind the trusted registry, the wrapped native handler and the domain validator.

        ``domain_validator`` defaults to a live ``GET
        /v1/console/domains/meta/options`` registry read under the binding's
        metadata credential; tests inject a stub.
        """
        self._registry = registry
        self._native = native_handler
        self._domain_validator = domain_validator

    def handle(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        """Check the operations that write connector state, then delegate."""
        template = str(event.get("resource", ""))
        method = str(event.get("httpMethod", "")).upper()
        params = event.get("pathParameters") or {}
        namespace_id = str(params.get("namespaceId", ""))
        refusal: dict[str, Any] | None = None
        if method == "POST" and template == _CREATE_TEMPLATE:
            refusal = self._check_create(namespace_id, _parse_body(event))
        elif method == "PUT" and template == _METADATA_TEMPLATE:
            refusal = self._check_metadata_update(namespace_id, _parse_body(event))
        if refusal is not None:
            return refusal
        return self._native(event, context)

    def __call__(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        """Lambda-proxy call contract: the route dispatch invokes handlers as callables."""
        return self.handle(event, context)

    def _check_create(self, namespace_id: str, body: dict[str, Any]) -> dict[str, Any] | None:
        if body.get("sourceType") not in (None, "DATABASE"):
            return self._refuse("source-not-supported", "This assembly serves trusted custom-connector sources only.")
        database_source = body.get("databaseSource")
        if not isinstance(database_source, dict):
            return self._refuse("source-not-supported", "A DATABASE source with databaseSource is required.")
        if database_source.get("metadataEnrichmentEnabled"):
            return self._refuse(
                "enrichment-not-supported",
                "Metadata enrichment is not available in this assembly; create the source with "
                "metadataEnrichmentEnabled=false.",
            )
        config = database_source.get("customConnectorConfiguration")
        if not isinstance(config, dict) or not config:
            return self._refuse(
                "source-not-supported",
                "This assembly manages trusted custom-connector (SDM) sources only; submit the source with "
                "customConnectorConfiguration.",
            )
        arn = str(config.get("connectorFunctionArn") or "")
        domain_code = str(config.get("databaseName") or "").strip()
        try:
            binding = self._registry.resolve(
                namespace_id, arn, str(config.get("databaseName") or ""), str(config.get("tableFilter") or "")
            )
        except RegistryRefusal as refusal_exc:
            return self._refuse(refusal_exc.reason, refusal_exc.message)
        if binding.discovery_mode == "domain":
            if not domain_code:
                return self._refuse(
                    "domain-id-required",
                    "Business-domain discovery mode requires databaseName to carry the SDM business-domain id.",
                )
            refusal = self._validate_domain(binding, domain_code)
            if refusal is not None:
                return refusal
        logger.info(
            "sdm_binding_accepted namespace_id=%s connector=%s function=%s region=%s mode=%s database=%s "
            "domain=%s query_ref=%s",
            namespace_id,
            binding.name,
            unqualified_function_arn(arn).rsplit(":", 1)[-1],
            binding.region,
            binding.discovery_mode,
            binding.database,
            domain_code if binding.discovery_mode == "domain" else "",
            bool(binding.query_credential_ref),
        )
        return None

    def _check_metadata_update(self, namespace_id: str, body: dict[str, Any]) -> dict[str, Any] | None:
        if body.get("metadataEnrichmentEnabled"):
            return self._refuse(
                "enrichment-not-supported",
                "Metadata enrichment is not available in this assembly; the toggle cannot be enabled.",
            )
        for member in _NON_SDM_CONFIG_MEMBERS:
            if body.get(member):
                return self._refuse("source-not-supported", f"Configuration member '{member}' is not managed here.")
        config = body.get("customConnectorConfiguration")
        if not isinstance(config, dict) or not config:
            return None
        arn = str(config.get("connectorFunctionArn") or "")
        if not arn:
            # A partial update without an ARN: the native update guard already
            # pins connectorFunctionArn and databaseName to the stored values,
            # and discovery re-checks the binding against the stored ARN.
            logger.info("sdm_binding_update_partial namespace_id=%s", namespace_id)
            return None
        try:
            binding = self._registry.resolve(
                namespace_id, arn, str(config.get("databaseName") or ""), str(config.get("tableFilter") or "")
            )
        except RegistryRefusal as refusal_exc:
            return self._refuse(refusal_exc.reason, refusal_exc.message)
        if binding.discovery_mode == "domain":
            # An update carrying no databaseName keeps the stored domain; one
            # that changes it must be re-validated before the write.
            domain_code = str(config.get("databaseName") or "").strip()
            if domain_code:
                refusal = self._validate_domain(binding, domain_code)
                if refusal is not None:
                    return refusal
        logger.info(
            "sdm_binding_update_accepted namespace_id=%s connector=%s query_ref=%s",
            namespace_id,
            binding.name,
            bool(binding.query_credential_ref),
        )
        return None

    def _validate_domain(self, binding: ConnectorBinding, domain_code: str) -> dict[str, Any] | None:
        """Verify the business domain is registered and reachable, refusing otherwise.

        The validator consults the ordinary registry face only: a domain
        absent from it refuses as not accessible, since neither an unknown
        nor an unregistered domain may back a binding. Any transport, HTTP
        or contract failure is a reachability refusal: creation is blocked,
        not silently accepted.
        """
        validator = self._domain_validator or _default_domain_validator
        try:
            validator(binding, domain_code)
        except SdmDomainMissing:
            return self._refuse(
                "domain-not-accessible",
                f"Business domain '{domain_code}' does not exist or is not registered under the domain options face.",
            )
        except SdmApiError as exc:
            return self._refuse(
                "domain-unreachable",
                f"Business domain '{domain_code}' could not be validated: {exc.detail}",
            )
        except SdmContractError as exc:
            return self._refuse(
                "domain-unreachable",
                f"Business domain '{domain_code}' could not be validated: {exc.detail}",
            )
        except CredentialResolutionError as exc:
            return self._refuse("binding-unresolved", str(exc))
        logger.info("sdm_domain_validated connector=%s domain=%s", binding.name, domain_code)
        return None

    def _refuse(self, reason: str, message: str) -> dict[str, Any]:
        logger.warning("sdm_binding_refused reason=%s", reason)
        return api_response(403, {"error": message})


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
