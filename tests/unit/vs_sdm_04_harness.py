# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared harness for the VS-SDM-04 test files (SDM-only execution).

Not collected by pytest (the module name does not start with ``test_``). It
carries the pieces every SDM-04 suite needs over real code paths:

* :class:`QueryFixtureServer` — a loopback HTTP server serving the published
  S00017H v3 api-protocol document, a canned record-type SQL service on the
  formal submission path, and (for zero-read assertions) the legacy rowset
  GET endpoint, which an SDM-only execution must never touch. Every request
  is recorded with its query string, body and Authorization header.
* :class:`SqlFixtureService` / :func:`sql_envelope` — the record-type SDM
  SQL service the suites attach to the loopback server: one canned response
  per call, request-checked against the EP12 submission contract.
* :func:`build_rowset` — the deterministic 501-row authorized snapshot: the
  first 500 rows are type A, the last row type B, every ``copy_cnt`` is 2, a
  row pair repeats (materials_name, copy_cnt, material_necessity) with
  different row keys, and nullable / JSON-string payload columns are present.
* :func:`build_binding` / :func:`build_manifest_entry` — the trusted binding
  and the version-manifest entry, from the same desensitized fixture
  documents SDM-02 discovered.
* :func:`make_context` / :func:`make_executor` — a trusted context for a
  subject with explicit column grants, and an executor wired with the real
  :class:`~sdm_connector.sql_pushdown.SdmPushdownEngine` over the loopback
  server. SQL computes only in the approved SDM service; no in-process
  engine exists anymore.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3"

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

from coa_serve.clients.base import QueryResult  # noqa: F401 — suites assert the native result shape
from sdm_connector.credentials import SdmCredentialResolver
from sdm_connector.query_credentials import ApiKeyQueryCredentialProvider, BearerQueryCredentialProvider
from sdm_connector.query_executor import (
    RequestBudget,
    SdmQueryExecutor,
    SingleModelPolicy,
    TrustedQueryContext,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine, SdmSqlClient
from sdm_connector.version_manifest import contract_digest

NS = "11111111-1111-4111-8111-111111111111"
SRC = "12345678-1234-4123-8123-123456789abc"
CODE = "S00017H"
METADATA_REF = "sdm-metadata"
METADATA_VALUE = "meta-credential-abcdef"
QUERY_REF = "sdm-query"
QUERY_VALUE = "query-credential-123456"
DATABASE = "sdm_gz"
TABLE = "item_material_requirement"
QUERY_PATH = "/api/v1/semantic/item_material_requirement/query"
SQL_PATH = "/v1/sql/query"
ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz"

METADATA_BEARER = f"Bearer {METADATA_VALUE}"
QUERY_BEARER = f"Bearer {QUERY_VALUE}"

DETAIL_COLUMNS = ("materials_name", "copy_cnt", "material_necessity")
GROUP_COLUMN = "materials_type"
ORDER_KEYS = ("id", "materials_id")
ACTIVE_RELEASE = "S00017H-v3"
EXPECTED_SORT = "id:asc,materials_id:asc"
_UNSET = object()


class _Handler(BaseHTTPRequestHandler):
    """Serve the fixture route table and record every request it receives."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        server: QueryFixtureServer = self.server  # type: ignore[assignment]
        split = urlsplit(self.path)
        params = {key: values[0] for key, values in parse_qs(split.query).items()}
        entry = server.routes.get(split.path)
        with server.lock:
            server.requests.append(
                {"path": split.path, "params": params, "authorization": self.headers.get("Authorization", "")}
            )
        if split.path == QUERY_PATH:
            self._send_query(params, server.mode)
            return
        if entry is None:
            self._send(404, {"message": "not found"})
            return
        stage, body = entry
        self._send(200, body)

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        server: QueryFixtureServer = self.server  # type: ignore[assignment]
        split = urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = None
        handler = server.sql_routes.get(split.path)
        with server.lock:
            server.requests.append(
                {
                    "path": split.path,
                    "method": "POST",
                    "body": body,
                    "authorization": self.headers.get("Authorization", ""),
                    "x_api_key": self.headers.get("X-API-Key", ""),
                }
            )
        if handler is None:
            self._send(404, {"message": "not found"})
            return
        status, payload = handler(body)
        self._send(status, payload)

    def _send_query(self, params: dict[str, str], mode: str) -> None:
        server: _QueryHTTPServer = self.server  # type: ignore[assignment]
        if mode == "slow":
            time.sleep(server.slow_seconds)
        try:
            page = int(params.get("page", ""))
            page_size = int(params.get("page_size", ""))
        except ValueError:
            self._send(400, {"message": "page and page_size must be integers"})
            return
        if page < 1 or not 1 <= page_size <= server.max_page_size:
            self._send(400, {"message": "page/page_size out of range"})
            return
        if params.get("sort") != server.expected_sort:
            self._send(400, {"message": "sort must be the approved total order"})
            return
        if params.get("batch") != server.batch:
            self._send(400, {"message": "batch must be the declared snapshot basis"})
            return
        payload = {
            "version": server.version,
            "checksum": server.checksum,
            "batch": server.batch,
            "page": page,
            "pageSize": page_size,
            "rows": server.page_rows(page),
        }
        self._send(200, payload)

    def _send(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _QueryHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with the query fixture harness's mutable attributes."""

    daemon_threads = True

    routes: dict[str, tuple[str, dict[str, Any]]]
    requests: list[dict[str, Any]]
    lock: threading.Lock

    def __init__(self) -> None:
        """Start with the published protocol document and no rows."""
        self.lock = threading.Lock()
        self.requests = []
        self.routes = {}
        self.rows: list[dict[str, Any]] = []
        self.mode = "normal"
        self.slow_seconds = 0.0
        self.batch = "batch-2026-12-26"
        self.expected_sort = EXPECTED_SORT
        self.sort_column = ORDER_KEYS[0]
        self.order_columns = ORDER_KEYS
        self.version = "v3"
        self.checksum = "sha256:7f3c1a09d2b64e0581f4c9de2a76b3015c8d94e7a0b2f6d35e81c4a79b6f02d1"
        self.max_page_size = 500
        self.on_page_served: Any = None
        self.sql_routes: dict[str, Any] = {}
        protocol = json.loads((_FIXTURE_DIR / "api_protocol.json").read_text(encoding="utf-8"))
        self.routes[f"/v1/console/views/{CODE}/api-protocol"] = ("api-protocol", protocol)
        super().__init__(("127.0.0.1", 0), _Handler)

    def page_rows(self, page: int) -> list[dict[str, Any]]:
        """The rowslice for ``page`` under the current page size."""
        start = (page - 1) * self.max_page_size
        return self.rows[start : start + self.max_page_size]


class QueryFixtureServer:
    """Loopback SDM SQL service and metadata API over the S00017H v3 contract.

    The rowset GET endpoint still answers so suites can prove an SDM-only
    execution never reads it; every business read is one POST to the formal
    SQL path.
    """

    def __init__(self) -> None:
        """Start the loopback server and its serving thread."""
        self.httpd = _QueryHTTPServer()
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

    def business_requests(self) -> list[dict[str, Any]]:
        """The recorded requests that hit the model rowset path."""
        return [request for request in self.served_paths() if request["path"] == QUERY_PATH]

    def sql_requests(self) -> list[dict[str, Any] | None]:
        """The recorded SQL submissions so far."""
        return [request for request in self.served_paths() if request["path"] == SQL_PATH]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def build_rowset(rows: int = 501, *, duplicate_pair: tuple[int, int] = (10, 11)) -> list[dict[str, Any]]:
    """The deterministic authorized snapshot: 500 type-A rows then one type-B row.

    Every row carries ``copy_cnt=2``; ``duplicate_pair`` names two row keys
    with identical (materials_name, copy_cnt, material_necessity) — the detail
    question's multiplicity probe. Nullable fields stay null on selected rows
    and one row carries a JSON-string payload in ``remark``.
    """
    rows_out: list[dict[str, Any]] = []
    for row_id in range(1, rows + 1):
        row_type = "A" if row_id <= rows - 1 else "B"
        rows_out.append(
            {
                "id": row_id,
                "materials_id": f"M-{row_id:04d}",
                "materials_name": f"材料-{duplicate_pair[0] if row_id == duplicate_pair[1] else row_id:04d}",
                "materials_type": row_type,
                "material_necessity": row_id not in (7, 13, 101),
                "copy_cnt": 2,
                "requirement_qty": row_id if row_id % 3 == 0 else None,
                "requirement_date": "2026-01-15",
                "effective_from": "2026-01-01",
                "page_format": "2026-01-15",
                "is_active": True,
                "warehouse_code": "WH01" if row_id % 5 else None,
                "remark": '{"note": "payload"}' if row_id == 99 else None,
            }
        )
    return rows_out


def build_manifest_entry(endpoint: str) -> dict[str, Any]:
    """The version-manifest entry for the desensitized S00017H v3 contract."""
    outputs = json.loads((_FIXTURE_DIR / "outputs.json").read_text(encoding="utf-8"))
    detail = json.loads((_FIXTURE_DIR / "detail.json").read_text(encoding="utf-8"))
    protocol = json.loads((_FIXTURE_DIR / "api_protocol.json").read_text(encoding="utf-8"))
    fields = [field for field in outputs["fields"] if field.get("exposed", False)]
    entry = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelId": str(detail["modelId"]),
        "viewId": CODE,
        "code": CODE,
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


def build_binding_candidate(manifest_entry: dict[str, Any], *, release: str = ACTIVE_RELEASE) -> dict[str, Any]:
    """The recorded binding candidate the approval chain hands the policy.

    ``primaryKey`` is the verified composite key (task 1.3 evidence), cited
    against the manifest entry's discovery digest; ``release`` is what the
    activation reader must report before any business read.
    """
    return {
        "namespaceId": manifest_entry["namespaceId"],
        "sourceId": manifest_entry["sourceId"],
        "code": manifest_entry["code"],
        "modelVersion": manifest_entry["publishedVersion"],
        "tableId": f"{DATABASE}.{TABLE}",
        "discoveryDigest": manifest_entry["contractDigest"],
        "primaryKey": list(ORDER_KEYS),
        "release": release,
    }


def build_binding(endpoint: str, *, namespaces: tuple[str, ...] = (NS,)) -> Any:
    """A trusted ConnectorBinding pointing at the loopback server."""
    from sdm_connector.registry import ConnectorBinding

    return ConnectorBinding(
        name="sdm-gz",
        arn=ARN,
        region="us-east-1",
        endpoint=endpoint,
        database=DATABASE,
        namespaces=namespaces,
        metadata_credential_ref=METADATA_REF,
        query_credential_ref=QUERY_REF,
        models=(CODE,),
        tables=(TABLE,),
    )


class RevocationProbe:
    """An authorization probe the tests can revoke mid-flight."""

    def __init__(self) -> None:
        """Start authorized; ``revoke()`` flips every later check."""
        self.revoked = False
        self.calls = 0

    def revoke(self) -> None:
        """Revoke from now on."""
        self.revoked = True

    def __call__(self) -> None:
        self.calls += 1
        if self.revoked:
            raise PermissionError("grant withdrawn")


def make_context(
    endpoint: str,
    *,
    authorized: tuple[str, ...] = ("id", "materials_id", *DETAIL_COLUMNS, GROUP_COLUMN),
    scope: tuple[str, ...] | None = None,
    budget: RequestBudget | None = None,
    probe: RevocationProbe | None = None,
) -> TrustedQueryContext:
    """A trusted context for the fixed test subject over the loopback server.

    The credential resolves per submission in the EP7.3 provider; the context
    carries only the read-scope evidence the approval chain checks.
    """
    scope = scope or authorized
    return TrustedQueryContext(
        subject="user-sdm-04",
        namespace_id=NS,
        source_id=SRC,
        authorized_columns=frozenset(authorized),
        credential_scope_columns=frozenset(scope),
        snapshot_basis="batch-2026-12-26",
        authorization_probe=probe or RevocationProbe(),
        budget=budget or RequestBudget(wall_clock_seconds=60.0),
    )


def make_query_credentials(value: str = QUERY_VALUE, *, kind: str = "bearer") -> Any:
    """An EP7.3 provider resolving the fixed test credential from the env."""
    resolver = SdmCredentialResolver(environ={"SDM_CREDENTIAL_SDM_QUERY": value})
    if kind == "bearer":
        return BearerQueryCredentialProvider(resolver=resolver, ref=QUERY_REF)
    return ApiKeyQueryCredentialProvider(resolver=resolver, ref=QUERY_REF)


def make_sql_client(
    server: QueryFixtureServer,
    *,
    value: str = QUERY_VALUE,
    kind: str = "bearer",
    sql_path: str = SQL_PATH,
) -> SdmSqlClient:
    """A real pushdown client over the loopback origin with the harness credential."""
    return SdmSqlClient(
        server.endpoint,
        sql_path,
        credential_provider=make_query_credentials(value, kind=kind),
    )


def make_protocol_reader(server: QueryFixtureServer, resolutions: list[str] | None = None) -> Any:
    """A live api-protocol reader over the metadata credential.

    Every resolution of a credential reference is recorded so suites can prove
    the metadata reader never touches the query credential.
    """

    def reader() -> Any:
        if resolutions is not None:
            resolutions.append(METADATA_REF)
        return json.loads((_FIXTURE_DIR / "api_protocol.json").read_text(encoding="utf-8"))

    return reader


def make_executor(
    server: QueryFixtureServer,
    context: TrustedQueryContext,
    *,
    manifest_entry: dict[str, Any] | None = None,
    binding_candidate: Any = _UNSET,
    activation_reader: Any | None = None,
    resolutions: list[str] | None = None,
    backend_factory: Any = _UNSET,
    sql_path: str = SQL_PATH,
) -> Any:
    """Wire the real executor: approval chain, frozen plans and the pushdown backend.

    The default approval chain cites the manifest entry's discovery digest
    with the composite key and reports ``ACTIVE_RELEASE`` as the active
    release; tests override either to exercise refusal paths. The default
    backend is the real :class:`SdmPushdownEngine` submitting to the formal
    SQL path on the loopback origin; suites inject recording stand-ins via
    ``backend_factory``. There is no in-process engine to fall back to.
    """
    entry = manifest_entry or build_manifest_entry(server.endpoint)
    candidate = build_binding_candidate(entry) if binding_candidate is _UNSET else binding_candidate
    if activation_reader is None:
        release = candidate["release"] if candidate else ACTIVE_RELEASE
        activation_reader = lambda: release  # noqa: E731 — the active pointer is a fixed value here
    policy = SingleModelPolicy(
        binding=build_binding(server.endpoint),
        manifest_entry=entry,
        protocol_reader=make_protocol_reader(server, resolutions),
        binding_candidate=candidate,
        activation_reader=activation_reader,
    )
    if backend_factory is _UNSET:
        client = make_sql_client(server, sql_path=sql_path)
        backend_factory = lambda: SdmPushdownEngine(client=client)  # noqa: E731 — one backend per execution
    return SdmQueryExecutor(
        context=context,
        policy=policy,
        backend_factory=backend_factory,
        health_reader=make_protocol_reader(server, resolutions),
    )


DETAIL_SQL = f"SELECT materials_name, copy_cnt, material_necessity FROM {DATABASE}.{TABLE} ORDER BY id"
AGGREGATE_SQL = (
    f"SELECT materials_type, COUNT(*) AS material_count FROM {DATABASE}.{TABLE} "
    "GROUP BY materials_type ORDER BY material_count DESC, materials_type"
)


class SqlFixtureService:
    """A record-type SDM SQL service: one canned response per call, request-checked."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any] | None] = []
        self.responses: list[tuple[int, dict[str, Any]]] = []
        self.default: tuple[int, dict[str, Any]] | None = None
        self.by_statement: dict[str, tuple[int, dict[str, Any]]] = {}
        self.by_fragment: list[tuple[str, tuple[int, dict[str, Any]]]] = []
        self.on_submit: Any = None

    def attach(self, server: QueryFixtureServer, path: str = SQL_PATH) -> None:
        server.httpd.sql_routes[path] = self.handle

    def handle(self, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        self.requests.append(body)
        if self.on_submit is not None:
            self.on_submit()
        if self.responses:
            return self.responses.pop(0)
        statement = str(body.get("sql", "")) if body else ""
        if statement in self.by_statement:
            return self.by_statement[statement]
        for fragment, response in self.by_fragment:
            if fragment in statement:
                return response
        if self.default is None:
            return 500, {"message": "no canned SQL response"}
        return self.default

    def respond(self, status: int, payload: dict[str, Any]) -> None:
        self.responses.append((status, payload))

    def respond_default(self, status: int, payload: dict[str, Any]) -> None:
        self.default = (status, payload)

    def respond_for(self, statement: str, payload: dict[str, Any]) -> None:
        self.by_statement[statement] = (200, payload)

    def respond_matching(self, fragment: str, payload: dict[str, Any]) -> None:
        """Answer any submission whose statement carries ``fragment``."""
        self.by_fragment.append((fragment, (200, payload)))


def sql_envelope(
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
    *,
    resolved_sql: str | None = None,
    row_count: int | None = None,
) -> dict[str, Any]:
    """The real ``POST /v1/sql/query`` result envelope (measured 2026-12-28).

    ``rows`` arrive as arrays in column order and ``row_count`` echoes the
    row count; the real contract has no ``columnTypes``, no ``hasMore`` and
    no participant echo. ``row_count`` overrides the echoed count so drift
    tests can forge a disagreement.
    """
    array_rows = [row if isinstance(row, list) else [row[column] for column in columns] for row in rows]
    payload: dict[str, Any] = {
        "columns": list(columns),
        "rows": array_rows,
        "row_count": len(array_rows) if row_count is None else row_count,
        "sql": "SELECT 1",
        "semantic_sql": resolved_sql if resolved_sql is not None else "SELECT 1",
        "mode": "semantic",
    }
    return payload
