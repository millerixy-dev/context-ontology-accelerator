# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared harness for the VS-SDM-07 test files.

Not collected by pytest (the module name does not start with ``test_``). It
carries the pieces every SDM-07 suite needs over real code paths:

* the *named-code* desensitized sample (:mod:`fixtures.s00017h_v3_published_code`)
  — console resource id ``S00017H`` differs from the published code
  ``item_material_requirement``, and the public fields are numbered from
  ordinal 0 — the shape task 1.1 adds to the same-name, one-based fixture the
  04 harness builds from;
* :class:`ContractRecordingServer` — a loopback HTTP server that records every
  request path with both credential headers (``Authorization`` and
  ``X-API-Key``) so suites can prove console metadata reads address the
  trusted viewId, business reads address the approved query path, and exactly
  one credential kind travels per request. Fault modes answer the model query
  path with 401/403/502 for the no-downgrade assertions;
* drifted protocol documents — same viewId/code/version/checksum with one
  declaration field changed, for the same-version drift refusals.
"""

from __future__ import annotations

import copy
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "sdm-connector"
_NAMED_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3_published_code"

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

# The 04 harness puts deploy/sdm-connector on sys.path and carries the shared
# same-name fixture builders this module reuses.
from sdm_connector.version_manifest import contract_digest  # noqa: E402
from vs_sdm_04_harness import (  # noqa: E402
    DATABASE,
    NS,
    ORDER_KEYS,
    SRC,
    build_rowset,
)

NAMED_VIEW_ID = "S00017H"
NAMED_CODE = "item_material_requirement"
NAMED_QUERY_PATH = "/api/v1/semantic/item_material_requirement/query"
NAMED_CHECKSUM = "sha256:d7b2ea8b654ebb3e129ecfffc19b557ddc86613456a485e969299ae42e398269"
NAMED_ACTIVE_RELEASE = "S00017H-v3-published-code"

QUERY_REF = "sdm-query"
QUERY_VALUE = "query-credential-123456"
QUERY_BEARER = f"Bearer {QUERY_VALUE}"
API_KEY_VALUE = "api-key-778899"
METADATA_VALUE = "meta-credential-abcdef"

NAMED_SORT = "id:asc,materials_id:asc"


def _named_doc(name: str) -> dict[str, Any]:
    """One desensitized contract document of the named-code sample."""
    return json.loads((_NAMED_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def named_protocol_doc() -> dict[str, Any]:
    """The named-code sample's api-protocol document."""
    return _named_doc("api_protocol")


def drifted_protocol_doc(field: str, value: Any) -> dict[str, Any]:
    """The protocol document with one declaration field changed at the same version."""
    doc = copy.deepcopy(named_protocol_doc())
    doc["apiProtocol"][field] = value
    return doc


def build_named_entry(endpoint: str) -> dict[str, Any]:
    """The version-manifest entry for the named-code sample's contract."""
    detail = _named_doc("detail")
    protocol = _named_doc("api_protocol")
    outputs = _named_doc("outputs")
    fields = [field for field in outputs["fields"] if field.get("exposed", False)]
    entry = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelId": str(detail["modelId"]),
        "viewId": str(protocol["viewId"]),
        "code": str(protocol["code"]),
        "publishedVersion": str(protocol["publishedVersion"]),
        "checksum": str(protocol["checksum"]),
        "table": str(detail["logicalTable"]),
        "granularity": str(detail.get("granularity", "")),
        "hubField": str((detail.get("hub") or {}).get("field", "")),
        "queryProtocol": protocol["apiProtocol"],
        "columns": [
            {"ordinal": field["ordinal"], "name": field["name"], "dataType": field["dataType"], "role": field["role"]}
            for field in fields
        ],
    }
    entry["contractDigest"] = contract_digest(entry)
    return entry


def build_named_candidate(entry: dict[str, Any], *, release: str = NAMED_ACTIVE_RELEASE) -> dict[str, Any]:
    """The recorded binding candidate for the named-code sample."""
    return {
        "namespaceId": entry["namespaceId"],
        "sourceId": entry["sourceId"],
        "code": entry["code"],
        "modelVersion": entry["publishedVersion"],
        "tableId": f"{DATABASE}.{entry['table']}",
        "discoveryDigest": entry["contractDigest"],
        "primaryKey": list(ORDER_KEYS),
        "release": release,
    }


class _RecordingHandler(BaseHTTPRequestHandler):
    """Serve the configured routes, record every request with both headers."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        server: _RecordingHTTPServer = self.server  # type: ignore[assignment]
        split = urlsplit(self.path)
        params = {key: values[0] for key, values in parse_qs(split.query).items()}
        with server.lock:
            server.requests.append(
                {
                    "path": split.path,
                    "params": params,
                    "authorization": self.headers.get("Authorization", ""),
                    "api_key": self.headers.get("X-API-Key", ""),
                }
            )
        fault = server.fault_for_path(split.path)
        if fault is not None:
            self._send(fault, {"message": "injected fault"})
            return
        if split.path in server.query_paths:
            self._send_query_page(split.path, params, server)
            return
        entry = server.routes.get(split.path)
        if entry is None:
            self._send(404, {"message": "not found"})
            return
        status, body = entry
        self._send(status, body)

    def _send_query_page(self, path: str, params: dict[str, str], server: _RecordingHTTPServer) -> None:
        """One paged model query answer over the approved snapshot contract."""
        rows = server.rows_by_path[path]
        spec = server.query_specs[path]
        try:
            page = int(params.get("page", ""))
            page_size = int(params.get("page_size", ""))
        except ValueError:
            self._send(400, {"message": "page and page_size must be integers"})
            return
        if page < 1 or not 1 <= page_size <= spec["max_page_size"]:
            self._send(400, {"message": "page/page_size out of range"})
            return
        if params.get("sort") != spec["sort"]:
            self._send(400, {"message": "sort must be the approved total order"})
            return
        if params.get("batch") != spec["batch"]:
            self._send(400, {"message": "batch must be the declared snapshot basis"})
            return
        start = (page - 1) * page_size
        self._send(
            200,
            {
                "version": spec["version"],
                "checksum": spec["checksum"],
                "batch": spec["batch"],
                "page": page,
                "pageSize": page_size,
                "rows": rows[start : start + page_size],
            },
        )

    def _send(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _RecordingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with the recording harness's mutable attributes."""

    daemon_threads = True

    routes: dict[str, tuple[int, dict[str, Any]]]
    query_paths: set[str]
    rows_by_path: dict[str, list[dict[str, Any]]]
    query_specs: dict[str, dict[str, Any]]
    requests: list[dict[str, Any]]
    lock: threading.Lock

    def __init__(
        self,
        *,
        routes: dict[str, tuple[int, dict[str, Any]]],
        rows_by_path: dict[str, list[dict[str, Any]]],
        query_specs: dict[str, dict[str, Any]],
        fault_statuses: dict[str, int],
    ) -> None:
        self.lock = threading.Lock()
        self.requests = []
        self.routes = dict(routes)
        self.rows_by_path = dict(rows_by_path)
        self.query_specs = dict(query_specs)
        self.query_paths = set(rows_by_path)
        self.fault_statuses = dict(fault_statuses)
        super().__init__(("127.0.0.1", 0), _RecordingHandler)

    def fault_for_path(self, path: str) -> int | None:
        """The injected status for ``path``, or ``None``."""
        return self.fault_statuses.get(path)


class ContractRecordingServer:
    """Loopback SDM origin recording every request with both credential headers."""

    def __init__(
        self,
        *,
        row_count: int = 501,
        route_console_for: dict[str, dict[str, Any]] | None = None,
        query_specs: dict[str, dict[str, Any]] | None = None,
        fault_statuses: dict[str, int] | None = None,
    ) -> None:
        """Serve named-code console documents plus paged model queries.

        ``query_specs`` maps each approved query path to its read contract —
        ``rows`` (the snapshot), ``sort``, ``batch``, ``version``, ``checksum``
        and ``max_page_size``. Unspecified paths keep the named-code sample's
        contract.
        """
        named_rows = build_rowset(row_count)
        console = route_console_for or {NAMED_VIEW_ID: named_protocol_doc()}
        routes: dict[str, tuple[int, dict[str, Any]]] = {
            f"/v1/console/views/{view_id}/api-protocol": (200, doc) for view_id, doc in console.items()
        }
        specs = dict(query_specs or {})
        if NAMED_QUERY_PATH not in specs:
            specs[NAMED_QUERY_PATH] = {
                "rows": named_rows,
                "sort": NAMED_SORT,
                "batch": "batch-2026-12-26",
                "version": "v3",
                "checksum": NAMED_CHECKSUM,
                "max_page_size": 500,
            }
        rows_by_path = {path: spec.pop("rows") for path, spec in specs.items()}
        self.httpd = _RecordingHTTPServer(
            routes=routes, rows_by_path=rows_by_path, query_specs=specs, fault_statuses=fault_statuses or {}
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def __getattr__(self, name: str) -> Any:
        """Forward attribute reads to the underlying HTTP server's state."""
        return getattr(self.httpd, name)

    @property
    def endpoint(self) -> str:
        """The loopback base URL of this server."""
        host, port = self.httpd.server_address[:2]
        if isinstance(host, bytes):
            host = host.decode()
        return f"http://{host}:{port}"

    def served_paths(self) -> list[dict[str, Any]]:
        """Every recorded request so far."""
        with self.httpd.lock:
            return list(self.httpd.requests)

    def console_requests(self) -> list[dict[str, Any]]:
        """The recorded requests that hit a console metadata path."""
        return [request for request in self.served_paths() if "/v1/console/views/" in request["path"]]

    def business_requests(self, query_path: str = NAMED_QUERY_PATH) -> list[dict[str, Any]]:
        """The recorded requests that hit the approved model query path."""
        return [request for request in self.served_paths() if request["path"] == query_path]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
