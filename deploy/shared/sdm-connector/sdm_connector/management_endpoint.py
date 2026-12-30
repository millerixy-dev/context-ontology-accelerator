# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Lambda/Athena management compatibility endpoint for VS-SDM-01 (EP1).

Native source management calls three AWS operations that have no self-hosted
counterpart yet — Lambda ``ListTags`` (the connector namespace binding) and
Athena ``GetDataCatalog`` / ``CreateDataCatalog`` / ``DeleteDataCatalog`` (the
derived per-source catalog). This loopback listener answers exactly those,
on their real wire protocols, so the UNMODIFIED native code keeps its SDK
semantics with ``AWS_ENDPOINT_URL_LAMBDA`` / ``AWS_ENDPOINT_URL_ATHENA``
pointed here. Anything else is refused: the compatibility layer implements the
operations native create/rescan/delete actually touch, and never proxies to
AWS.

* **Tags** come from the trusted registry, derived from each binding's
  namespace list under the shared ``<prefix>:namespace`` tag key. An unknown
  ARN is Lambda's ``ResourceNotFoundException``, which the native binding
  checker fails closed on (an "unreadable" verdict).
* **Catalog ownership** is derived, not invented: a catalog name must be the
  one derived from a registered ``CUSTOM_CONNECTOR`` source row
  (``derive_catalog_name``), its ``Parameters.function`` must match that row's
  connector ARN, and that ARN must resolve in the trusted registry. The
  registration store (one ExtendDB table) records what was registered so
  retries compare type, handler and ownership, and delete releases only the
  named catalog. Revoked bindings keep cleanup working — delete never
  consults the registry.
* **Error semantics** follow the native reader's expectations: unknown
  catalogs answer ``InvalidRequestException`` with a "not found" message
  (Athena declares no not-found code for data catalogs), duplicate creates are
  an indistinguishable 400, and ``GetDataCatalog`` reports the composite
  parameter map rewritten the way Athena does (``function`` → the
  ``metadata-function``/``record-function`` pair plus ``catalog``).

Binds 127.0.0.1 only: the trusted callers are this deployment's own processes
(the dedicated entry and, from 02, the dedicated worker). No request bodies
are logged; ids and error codes only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote

import boto3
from coa_common.constants import namespace_tag_key
from coa_sources.database.connectors.glue_connection_provisioner import build_catalog_name

from sdm_connector.registry import ConnectorRegistry

logger = logging.getLogger("sdm_connector.management_endpoint")

_CATALOG_TYPE = "LAMBDA"
_PARAM_COMPOSITE_FUNCTION = "function"
_PARAM_METADATA_FUNCTION = "metadata-function"
_PARAM_RECORD_FUNCTION = "record-function"

_TAGS_ROUTE = re.compile(r"^/2017-03-31/tags/(?P<resource>.+)$")
_ATHENA_TARGET_PREFIX = "AmazonAthena."


class CatalogStore:
    """Registration store for data catalogs this endpoint has registered.

    Backed by one DynamoDB table through the ambient endpoint chain. The
    conditional put is the duplicate defense: two racing creates cannot both
    register the same name.
    """

    def __init__(self, table_name: str, *, resource=None) -> None:
        """Bind the catalogs table through the ambient boto3 endpoint chain."""
        self._table = (
            resource or boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
        ).Table(table_name)

    def get(self, name: str) -> dict[str, Any] | None:
        """The registration row for ``name``, or ``None`` when absent."""
        response = self._table.get_item(Key={"catalogName": name})
        return response.get("Item")

    def put(self, name: str, item: dict[str, Any]) -> bool:
        """Register ``name`` once; ``False`` means a registration already exists."""
        from botocore.exceptions import ClientError

        try:
            self._table.put_item(
                Item={"catalogName": name, **item}, ConditionExpression="attribute_not_exists(catalogName)"
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code", "") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def delete(self, name: str) -> None:
        """Drop the registration row; deleting an absent name is a no-op."""
        self._table.delete_item(Key={"catalogName": name})


class SourceOwnershipIndex:
    """Maps a derived catalog name back to its registered source row.

    The catalog name is a digest of the source id, so the index rebuilds the
    name per row (``derive_catalog_name``) and matches — there is nothing to
    parse out of the name itself. With a small self-hosted sources table a
    consistent scan per management call is cheap and always current: a row
    dropped by the native delete flow makes the name unknown again.
    """

    def __init__(self, sources_table: str, resource_prefix: str, *, resource=None) -> None:
        """Bind the sources table and the catalog-name prefix."""
        self._table = (
            resource or boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
        ).Table(sources_table)
        self._prefix = resource_prefix

    def row_for_catalog(self, catalog_name: str) -> dict[str, Any] | None:
        """The source row whose derived catalog name matches, or ``None``."""
        scan_kwargs: dict[str, Any] = {"ConsistentRead": True}
        while True:
            response = self._table.scan(**scan_kwargs)
            for item in response.get("Items", []):
                source_id = str(item.get("SK", "")).removeprefix("SRC#")
                if source_id and build_catalog_name(self._prefix, source_id) == catalog_name:
                    return item
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return None
            scan_kwargs["ExclusiveStartKey"] = last_key


def row_connector_arn(row: dict[str, Any]) -> str:
    """The connector ARN stored on a source row's configuration blob."""
    try:
        config = json.loads(row.get("configuration") or "{}")
    except (json.JSONDecodeError, TypeError):
        return ""
    arn = config.get("connectorFunctionArn")
    return str(arn) if isinstance(arn, str) else ""


def read_back_parameters(parameters: dict[str, str], catalog_name: str) -> dict[str, str]:
    """The parameter map Athena reports on read, not the one written.

    The native idempotency check reads all three handler keys, so both the
    composite and the split spelling compare equal — reproducing the rewrite
    keeps ``GetDataCatalog`` faithful to what the live service documented.
    """
    if _PARAM_COMPOSITE_FUNCTION in parameters:
        arn = parameters[_PARAM_COMPOSITE_FUNCTION]
        return {
            "catalog": catalog_name,
            _PARAM_METADATA_FUNCTION: arn,
            _PARAM_RECORD_FUNCTION: arn,
        }
    return dict(parameters)


class SdmManagementEndpoint:
    """Binds the loopback listener carrying both management protocols."""

    def __init__(
        self,
        registry: ConnectorRegistry,
        *,
        sources_table: str,
        catalogs_table: str,
        resource_prefix: str,
        host: str = "127.0.0.1",
        port: int = 8343,
        resource=None,
        store: CatalogStore | None = None,
        index: SourceOwnershipIndex | None = None,
    ) -> None:
        """Bind the registry, the stores, and the loopback listener."""
        self.registry = registry
        self.store = store or CatalogStore(catalogs_table, resource=resource)
        self.index = index or SourceOwnershipIndex(sources_table, resource_prefix, resource=resource)
        handler = _ManagementHandler
        handler.server_ref = self
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.endpoint = f"http://{host}:{self.httpd.server_address[1]}"
        logger.info("sdm_management_listening endpoint=%s", self.endpoint)

    def start(self) -> threading.Thread:
        """Serve the listener on a daemon thread and return it."""
        thread = threading.Thread(target=self.httpd.serve_forever, name="sdm-management-endpoint", daemon=True)
        thread.start()
        return thread

    # -- operation handlers --------------------------------------------------

    def lambda_list_tags(self, resource_arn: str) -> tuple[int, dict[str, Any]]:
        """Lambda ListTags: registry-derived namespace tag, or not-found."""
        binding = self.registry.binding_for(resource_arn)
        if binding is None:
            logger.info("sdm_list_tags_unknown function=%s", resource_arn.rsplit(":", 1)[-1])
            return 404, {
                "__type": "ResourceNotFoundException",
                "message": f"Function not found: {resource_arn}",
            }
        return 200, {"Tags": {namespace_tag_key(): " ".join(binding.namespaces)}}

    def athena_get_data_catalog(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """GetDataCatalog: only names this endpoint registered, read back as Athena does."""
        name = str(body.get("Name") or "")
        item = self.store.get(name)
        if item is None:
            return _athena_not_found(name)
        return 200, {
            "DataCatalog": {
                "Name": name,
                "Type": str(item.get("type", _CATALOG_TYPE)),
                "Parameters": read_back_parameters(json.loads(str(item.get("parameters") or "{}")), name),
            }
        }

    def athena_create_data_catalog(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """CreateDataCatalog: refuse anything not derived from a trusted source row."""
        name = str(body.get("Name") or "")
        if body.get("Type") != _CATALOG_TYPE:
            return _athena_error(f"Data catalog Type must be {_CATALOG_TYPE} for this assembly")
        parameters = dict(body.get("Parameters") or {})
        arn = str(parameters.get(_PARAM_COMPOSITE_FUNCTION) or "")
        if not arn:
            return _athena_error("Parameters.function is required for a LAMBDA data catalog")
        row = self.index.row_for_catalog(name)
        if row is None:
            return _athena_error(
                f"Data catalog {name!r} does not derive from a registered source; refusing to register it"
            )
        stored_arn = row_connector_arn(row)
        if stored_arn != arn:
            return _athena_error(
                f"Data catalog {name!r} derives from source {row.get('sourceId', '')!r}, whose connector is "
                f"{stored_arn!r}, not {arn!r}"
            )
        if self.registry.binding_for(arn) is None:
            return _athena_error(f"Connector {arn!r} is not registered in the trusted connector registry")
        created = self.store.put(
            name,
            {
                "type": _CATALOG_TYPE,
                "parameters": json.dumps(parameters),
                "sourceId": str(row.get("sourceId", "")),
                "namespaceId": str(row.get("namespaceId", "") or str(row.get("PK", "")).removeprefix("NS#")),
                "connectorArn": arn,
                "createdAt": datetime.now(UTC).isoformat(),
            },
        )
        if not created:
            return _athena_error(f"Data catalog {name!r} already exists")
        logger.info("sdm_data_catalog_registered name=%s source_id=%s", name, row.get("sourceId", ""))
        return 200, {}

    def athena_delete_data_catalog(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """DeleteDataCatalog: absent counts as not-found, per the live service."""
        name = str(body.get("Name") or "")
        item = self.store.get(name)
        if item is None:
            return _athena_not_found(name)
        self.store.delete(name)
        logger.info("sdm_data_catalog_deleted name=%s source_id=%s", name, item.get("sourceId", ""))
        return 200, {}


def _athena_not_found(name: str) -> tuple[int, dict[str, Any]]:
    return _athena_error(f"Catalog {name!r} was not found")


def _athena_error(message: str) -> tuple[int, dict[str, Any]]:
    # Athena declares no not-found code for data catalogs; the native reader
    # matches InvalidRequestException + message text, so the code is exact and
    # the message carries the "not found" phrase where that is the case.
    return 400, {"__type": "InvalidRequestException", "message": message}


class _ManagementHandler(BaseHTTPRequestHandler):
    server_ref: SdmManagementEndpoint
    protocol_version = "HTTP/1.1"
    server_version = "coa-sdm-management/1.0"

    def do_GET(self) -> None:  # noqa: N802 — Lambda rest-json ListTags
        match = _TAGS_ROUTE.fullmatch(self.path.split("?", 1)[0])
        if not match:
            self._respond(404, {"__type": "UnknownOperationException", "message": "unsupported GET"})
            return
        status, body = self.server_ref.lambda_list_tags(unquote(match.group("resource")))
        self._respond(status, body)

    def do_POST(self) -> None:  # noqa: N802 — Athena JSON 1.1 POST /
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        target = self.headers.get("X-Amz-Target", "")
        operation = (
            getattr(
                self.server_ref,
                self._OPERATIONS.get(target.removeprefix(_ATHENA_TARGET_PREFIX), ""),
                None,
            )
            if target.startswith(_ATHENA_TARGET_PREFIX)
            else None
        )
        if operation is None:
            self._respond(400, {"__type": "UnknownOperationException", "message": f"unsupported target {target}"})
            return
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._respond(400, {"__type": "InvalidRequestException", "message": "malformed request body"})
            return
        status, response = operation(body if isinstance(body, dict) else {})
        self._respond(status, response)

    def _respond(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body)
        self.send_response(status)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        error_type = str(body.get("__type") or "")
        if error_type:
            self.send_header("x-amzn-ErrorType", error_type)
        self.send_header("Content-Length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        logger.debug("management %s", format % args)

    _OPERATIONS = {
        "GetDataCatalog": "athena_get_data_catalog",
        "CreateDataCatalog": "athena_create_data_catalog",
        "DeleteDataCatalog": "athena_delete_data_catalog",
    }
