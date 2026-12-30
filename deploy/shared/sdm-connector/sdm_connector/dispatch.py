# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Console-side SDM dispatch for the generic assembly entry (VS-ONTOLOGY-012, 4.1).

The operator's console keeps ONE API base URL: the generic assembly entry.
Custom-connector sources, however, are managed by the dedicated SDM entry
(VS-SDM-01) with its own trusted registry, dedicated scan-task table and
Lambda/Athena management endpoints. This module closes that gap without
touching the native handler: ``SourceRoutes``' private ``_load_handler`` seam
(the same seam ``SdmSourceRoutes`` pins) swaps the native handler for
``SdmDispatch``, which forwards exactly the operations that belong to
CUSTOM_CONNECTOR sources to the dedicated entry and lets every other request
reach the native handler unchanged.

Forwarding is routing, not authorization — the dedicated entry re-runs the
same native authorizer (OIDC + Cedar) before its BindingGuard:

* ``POST /namespaces/{namespaceId}/sources`` — forward when the create body
  carries a ``customConnectorConfiguration`` blob under ``databaseSource``
  (the wire shape of a CUSTOM_CONNECTOR create). Ordinary DATABASE creates
  (Glue/JDBC) stay native.
* every per-source template (``.../sources/{sourceId}/...``) — forward when
  the stored row's ``sourceSubType`` is CUSTOM_CONNECTOR: status reads,
  rescans, metadata updates and table review all live on the dedicated side,
  and the scan job rows of such sources sit in the DEDICATED table, so even
  a read dispatched at the generic entry would find nothing. A missing row
  stays native — the native handler owns the 404.
* the namespace-level list and upload-urls stay native: that list is the
  console's cross-kind catalog.

When the dedicated entry is unreachable the dispatch fails with 502 and
NEVER falls back to the native handler: the native path would write SDM scan
jobs into the generic table and answer them from the wrong discovery state.
"""

from __future__ import annotations

import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from coa_common.response import api_response

_ENGINE_LOCAL_DIR = Path(__file__).resolve().parents[3] / "macos" / "vs-onto-engine-local"
if str(_ENGINE_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_LOCAL_DIR))

from api_entry import SourceRoutes  # noqa: E402 — deploy-local sibling module

from sdm_connector.guard import _parse_body  # noqa: E402 — deploy-local sibling module

logger = logging.getLogger("sdm_connector.dispatch")

_CREATE_TEMPLATE = "/namespaces/{namespaceId}/sources"
_SOURCE_PARAM = "{sourceId}"

# Hop-by-hop members urllib owns on the relayed request; everything else
# (Authorization, user-agent headers the console sends) passes verbatim.
_HOP_HEADERS = frozenset({"host", "content-length", "connection"})

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class EntryUnreachableError(RuntimeError):
    """The dedicated SDM entry did not answer the forwarded request."""


def forward_request(
    *,
    entry: str,
    method: str,
    raw_path: str,
    query: str,
    headers: dict[str, str],
    body: str,
    timeout: float,
) -> dict[str, Any]:
    """Relay one authorized request to the dedicated entry as plain HTTP.

    The relay carries the raw (still percent-encoded) path and the query
    parameters so the entry's adapter rebuilds the same Lambda-proxy event.
    A non-2xx answer from the entry is the entry's OWN response (refusals
    included) and is relayed as-is; only a connection-level failure raises.
    """
    url = f"{entry}{raw_path}"
    if query:
        url = f"{url}?{query}"
    request = urllib.request.Request(
        url,
        data=body.encode("utf-8") if body else None,
        method=method,
    )
    for name, value in headers.items():
        if name.lower() not in _HOP_HEADERS:
            request.add_header(name, value)
    try:
        with _NO_PROXY_OPENER.open(request, timeout=timeout) as response:
            status, response_headers, payload = response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        status, response_headers, payload = exc.code, exc.headers, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise EntryUnreachableError(f"{entry}: {exc}") from exc
    return {
        "statusCode": int(status),
        "headers": dict(response_headers.items()),
        "body": payload.decode("utf-8", errors="replace"),
    }


class ConnectorRowReader:
    """Answers whether one stored source row is a CUSTOM_CONNECTOR source."""

    def __init__(self, table_name: str | None = None) -> None:
        """Bind the sources table name; the boto3 handle connects lazily."""
        self._table_name = table_name or os.environ.get("SOURCES_TABLE", "")
        self._lazy_table: Any | None = None

    def is_custom_connector(self, namespace_id: str, source_id: str) -> bool:
        """True only when the row exists and stores sourceSubType=CUSTOM_CONNECTOR."""
        if not self._table_name:
            logger.warning(
                "sdm_dispatch_row_unreadable namespace=%s source=%s reason=no_sources_table", namespace_id, source_id
            )
            return False
        try:
            item = self._table().get_item(Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"}).get("Item")
        except Exception as exc:  # noqa: BLE001 — one lookup must never break dispatching
            logger.warning("sdm_dispatch_row_unreadable namespace=%s source=%s error=%s", namespace_id, source_id, exc)
            return False
        return bool(item) and item.get("sourceSubType") == "CUSTOM_CONNECTOR"

    def _table(self) -> Any:
        if self._lazy_table is None:
            import boto3

            self._lazy_table = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1")).Table(
                self._table_name
            )
        return self._lazy_table


class SdmDispatch:
    """Wrap the native sources handler with the per-source routing decision."""

    def __init__(
        self,
        sdm_entry: str,
        native_handler: Any,
        row_reader: ConnectorRowReader,
        timeout: float = 30.0,
    ) -> None:
        """Bind the dedicated entry URL, the wrapped native handler and the row reader."""
        self._entry = sdm_entry.rstrip("/")
        self._native = native_handler
        self._rows = row_reader
        self._timeout = timeout

    def handle(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        """Route one authorized request: forward SDM-owned operations, else native."""
        if self._targets_sdm(event):
            return self._forward(event)
        return self._native(event, context)

    def __call__(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        """Lambda-proxy call contract: the route dispatch invokes handlers as callables."""
        return self.handle(event, context)

    def _targets_sdm(self, event: dict[str, Any]) -> bool:
        template = str(event.get("resource", ""))
        method = str(event.get("httpMethod", "")).upper()
        params = event.get("pathParameters") or {}
        if method == "POST" and template == _CREATE_TEMPLATE:
            database_source = _parse_body(event).get("databaseSource")
            return isinstance(database_source, dict) and "customConnectorConfiguration" in database_source
        if _SOURCE_PARAM in template:
            namespace_id = str(params.get("namespaceId", ""))
            source_id = str(params.get("sourceId", ""))
            if not namespace_id or not source_id:
                return False
            return self._rows.is_custom_connector(namespace_id, source_id)
        return False

    def _forward(self, event: dict[str, Any]) -> dict[str, Any]:
        headers = {str(k): str(v) for k, v in (event.get("headers") or {}).items()}
        try:
            return forward_request(
                entry=self._entry,
                method=str(event.get("httpMethod", "GET")).upper(),
                raw_path=str(event.get("path", "")),
                query=_query_string(event.get("queryStringParameters") or {}),
                headers=headers,
                body=str(event.get("body") or ""),
                timeout=self._timeout,
            )
        except EntryUnreachableError as exc:
            logger.warning("sdm_dispatch_unreachable entry=%s path=%s error=%s", self._entry, event.get("path"), exc)
            return api_response(
                502,
                {"error": "the dedicated SDM connector entry is unreachable; the request was not processed"},
            )


def _query_string(params: dict[str, Any]) -> str:
    return urllib.parse.urlencode(params) if params else ""


class SdmDispatchRoutes(SourceRoutes):
    """Sources route group that routes CUSTOM_CONNECTOR operations to the SDM entry.

    Only the ``_load_handler`` seam changes: every sources template keeps its
    OpenAPI-derived methods, preflight and response post-processors, but
    dispatches through ``SdmDispatch`` instead of the raw native handler. The
    same seam discipline as ``SdmSourceRoutes``: a native refactor that moves
    handler binding away from ``__init__`` fails loudly here instead of
    silently sending CUSTOM_CONNECTOR requests to the generic assembly.
    """

    def __init__(self, spec_dir: Any = None) -> None:
        """Require the dedicated entry URL, then bind every template to the dispatch wrapper."""
        self._sdm_entry = os.getenv("SDM_DISPATCH_ENTRY", "").rstrip("/")
        self._timeout = float(os.getenv("SDM_DISPATCH_TIMEOUT", "30"))
        if not self._sdm_entry:
            raise SystemExit("sdm dispatch: SDM_DISPATCH_ENTRY is required (the dedicated SDM entry base URL)")
        super().__init__(spec_dir) if spec_dir is not None else super().__init__()
        unwrapped = sorted(
            template for template, (_methods, handler) in self._handlers.items() if not isinstance(handler, SdmDispatch)
        )
        if unwrapped:
            raise SystemExit(f"sdm dispatch routes not dispatch-wrapped: {unwrapped}")

    def _load_handler(self):
        from coa_sources.api import sources_handler

        return SdmDispatch(self._sdm_entry, sources_handler.handler, ConnectorRowReader(), self._timeout)
