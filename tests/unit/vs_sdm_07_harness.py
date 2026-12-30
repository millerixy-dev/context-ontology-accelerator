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
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_NAMED_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3_published_code"

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

# The 04 harness puts deploy/shared/sdm-connector on sys.path and carries the shared
# same-name fixture builders this module reuses.
from sdm_connector.version_manifest import VersionManifest, contract_digest  # noqa: E402
from vs_sdm_04_harness import (  # noqa: E402
    ARN,
    DATABASE,
    METADATA_REF,
    NS,
    ORDER_KEYS,
    SQL_PATH,
    SRC,
    build_rowset,
    make_query_credentials,
)
from vs_sdm_05_harness import SCOPE_POLICY_REF, SCOPE_VALID_UNTIL  # noqa: E402

REPLAY_SUBJECT = "user-sdm-07"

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
        fault = server.fault_for_request(split.path, params)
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

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        server: _RecordingHTTPServer = self.server  # type: ignore[assignment]
        split = urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        body: Any = json.loads(raw.decode("utf-8")) if raw else None
        with server.lock:
            server.requests.append(
                {
                    "path": split.path,
                    "params": {},
                    "authorization": self.headers.get("Authorization", ""),
                    "api_key": self.headers.get("X-API-Key", ""),
                    "body": body,
                }
            )
        handler = server.sql_routes.get(split.path)
        if handler is None:
            self._send(404, {"message": "not found"})
            return
        status, response = handler(body)
        self._send(status, response)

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
        transform = spec.get("row_transform")
        page_rows = rows[start : start + page_size]
        served = transform(page_rows, page) if transform is not None else page_rows
        self._send(
            200,
            {
                "version": spec["version"],
                "checksum": spec["checksum"],
                "batch": spec["batch"],
                "page": spec.get("echo_page", page),
                "pageSize": page_size,
                "rows": served,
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
    sql_routes: dict[str, Any]
    lock: threading.Lock

    def __init__(
        self,
        *,
        routes: dict[str, tuple[int, dict[str, Any]]],
        rows_by_path: dict[str, list[dict[str, Any]]],
        query_specs: dict[str, dict[str, Any]],
        fault_statuses: dict[str, int | Callable[[dict[str, str]], int | None]],
    ) -> None:
        self.lock = threading.Lock()
        self.requests = []
        self.routes = dict(routes)
        self.rows_by_path = dict(rows_by_path)
        self.query_specs = dict(query_specs)
        self.query_paths = set(rows_by_path)
        self.fault_statuses = dict(fault_statuses)
        self.sql_routes: dict[str, Any] = {}
        super().__init__(("127.0.0.1", 0), _RecordingHandler)

    def fault_for_request(self, path: str, params: dict[str, str]) -> int | None:
        """The injected status for this request, or ``None``.

        A plain int faults every request to the path; a callable receives the
        request's query params and returns the status to inject (or ``None``
        to answer normally) — the page-aware fault modes use that.
        """
        fault = self.fault_statuses.get(path)
        if fault is None:
            return None
        if callable(fault):
            return fault(params)
        return fault


class ContractRecordingServer:
    """Loopback SDM origin recording every request with both credential headers."""

    def __init__(
        self,
        *,
        row_count: int = 501,
        route_console_for: dict[str, dict[str, Any]] | None = None,
        query_specs: dict[str, dict[str, Any]] | None = None,
        fault_statuses: dict[str, int | Callable[[dict[str, str]], int | None]] | None = None,
    ) -> None:
        """Serve named-code console documents plus paged model queries.

        ``query_specs`` maps each approved query path to its read contract —
        ``rows`` (the snapshot), ``sort``, ``batch``, ``version``, ``checksum``
        and ``max_page_size`` — plus optional fault aids: ``echo_page`` answers
        every request with a fixed page number (the page-echo drift probe) and
        ``row_transform`` rewrites the served rows as ``(rows, page) -> rows``
        (the type-anomaly and full-key duplicate probes). Unspecified paths
        keep the named-code sample's contract. ``fault_statuses`` maps a path
        to a status injected before any normal answer — a plain int faults
        every request to the path, a callable receives the request's query
        params (e.g. ``lambda params: 502 if params.get("page") == "2" else
        None`` for a page-2-only fault).
        """
        named_rows = build_rowset(row_count)
        console = route_console_for or {NAMED_VIEW_ID: named_protocol_doc()}
        routes: dict[str, tuple[int, dict[str, Any]]] = {
            f"/v1/console/views/{view_id}/api-protocol": (200, doc) for view_id, doc in console.items()
        }
        specs = {path: dict(spec) for path, spec in (query_specs or {}).items()}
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

    def attach_sql_service(self, service: Any, *, path: str = SQL_PATH) -> None:
        """Register a canned SQL service on the formal pushdown path."""
        handler = getattr(service, "handle", None)
        self.httpd.sql_routes[path] = service if callable(service) else handler

    def sql_requests(self) -> list[dict[str, Any]]:
        """The recorded SQL submissions with their credential headers."""
        return [request for request in self.served_paths() if "body" in request]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def make_named_executor(
    server: ContractRecordingServer,
    context: Any,
    *,
    versions: VersionManifest,
    backend_factory: Any | None = None,
    sql_path: str = SQL_PATH,
    credential_provider: Any | None = None,
) -> Any:
    """The real executor over the named-code contract and the recording origin.

    VS-SDM-014 — the execution route is the whole-plan pushdown backend; the
    default client submits to the formal SQL path with the harness bearer
    credential, and the credential suites inject their own provider.
    """
    from sdm_connector.api_client import SdmApiClient
    from sdm_connector.query_executor import SdmQueryExecutor, SingleModelPolicy
    from sdm_connector.registry import ConnectorBinding
    from sdm_connector.runtime_contract import RuntimeContractResolver
    from sdm_connector.sql_pushdown import SdmPushdownEngine, SdmSqlClient

    entry = versions.entry(NS, SRC, NAMED_CODE)
    assert entry is not None
    binding = ConnectorBinding(
        name="sdm-gz",
        arn=ARN,
        region="us-east-1",
        endpoint=server.endpoint,
        database=DATABASE,
        namespaces=(NS,),
        metadata_credential_ref=METADATA_REF,
        query_credential_ref=QUERY_REF,
        models=(NAMED_CODE,),
        tables=(entry["table"],),
    )
    client = SdmApiClient(server.endpoint, bearer=f"Bearer {METADATA_VALUE}")
    resolver = RuntimeContractResolver(
        version_manifest=versions, metadata_client=client, namespace_id=NS, source_id=SRC
    )
    policy = SingleModelPolicy(
        binding=binding,
        manifest_entry=entry,
        protocol_reader=resolver.protocol_reader(NAMED_CODE),
        binding_candidate=build_named_candidate(entry),
        activation_reader=lambda: NAMED_ACTIVE_RELEASE,
    )
    if backend_factory is None:
        sql_client = SdmSqlClient(
            server.endpoint,
            sql_path,
            credential_provider=credential_provider or make_query_credentials(),
        )
        backend_factory = lambda: SdmPushdownEngine(client=sql_client)  # noqa: E731 — one backend per execution
    return SdmQueryExecutor(context=context, policy=policy, backend_factory=backend_factory)


def write_named_trust_files(
    tmp_path: Path,
    endpoint: str,
    entry: dict[str, Any],
    *,
    approved: tuple[str, ...],
    companion_entry: dict[str, Any] | None = None,
) -> dict[str, Path]:
    """The registry, version manifest and binding manifest one startup needs.

    With ``companion_entry``, both models are recorded — the EP6 federated
    assembly needs each model's discovered contract and approved candidate.
    """
    from sdm_connector.binding_manifest import BindingManifest
    from vs_sdm_05_harness import build_candidate

    registry_path = tmp_path / "sdm-connectors.json"
    registry_path.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-gz": {
                        "type": "sdm",
                        "arn": ARN,
                        "endpoint": endpoint,
                        "database": DATABASE,
                        "namespaces": [NS],
                        "metadataCredentialRef": METADATA_REF,
                        "queryCredentialRef": QUERY_REF,
                        "models": [NAMED_VIEW_ID],
                        "tables": [entry["table"]],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    versions = VersionManifest(tmp_path / "version-manifest.json")
    versions.record(entry)
    bindings = BindingManifest(tmp_path / "binding-manifest.json")
    bindings.record_candidate(build_candidate(entry, approved=approved))
    if companion_entry is not None:
        from vs_sdm_06_harness import build_companion_candidate

        versions.record(companion_entry)
        bindings.record_candidate(build_companion_candidate(companion_entry))
    return {
        "registry": registry_path,
        "versions": tmp_path / "version-manifest.json",
        "bindings": tmp_path / "binding-manifest.json",
        "readiness": tmp_path / "readiness.json",
    }


def write_scope_files(
    tmp_path: Path,
    codes_columns: Mapping[str, tuple[str, ...]],
) -> dict[str, Path]:
    """The two independent scope evidence stores (EP8.1) over the replay subject.

    Both stores grant every listed model the same columns to the replay
    subject and its credential, with the shared row-policy reference — the
    shape a working deployment declares; suites that narrow a scope write
    their own files instead.
    """
    subject_store: dict[str, Any] = {NS: {}}
    credential_store: dict[str, Any] = {NS: {}}
    for code, columns in codes_columns.items():
        subject_store[NS][code] = {
            REPLAY_SUBJECT: {
                "readableColumns": list(columns),
                "rowPolicyRef": SCOPE_POLICY_REF,
                "source": "replay-subject-store",
                "authorizationVersion": "v1",
                "validUntil": SCOPE_VALID_UNTIL,
            }
        }
        credential_store[NS][code] = {
            "reachableColumns": list(columns),
            "rowPolicyRef": SCOPE_POLICY_REF,
            "source": "replay-credential-store",
            "credentialVersion": "v1",
            "validUntil": SCOPE_VALID_UNTIL,
        }
    subject_path = tmp_path / "subject-scope-store.json"
    credential_path = tmp_path / "credential-scope-store.json"
    subject_path.write_text(json.dumps(subject_store), encoding="utf-8")
    credential_path.write_text(json.dumps(credential_store), encoding="utf-8")
    return {"subjectScopes": subject_path, "credentialScopes": credential_path}


def write_named_serve_config(
    tmp_path: Path,
    paths: dict[str, Path],
    *,
    query_auth_mode: str | None = None,
    federation_models: tuple[str, ...] = (),
    execution_backend: str | None = None,
    sql_query_path: str | None = None,
    scope_columns: Mapping[str, tuple[str, ...]] | None = None,
    release_evidence_path: str | None = None,
    acceptance_subject: str | None = None,
    acceptance_candidate_version: str | None = None,
) -> Path:
    """The serve configuration file over the named-code trust files."""
    config: dict[str, Any] = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelCode": NAMED_CODE,
        "registryPath": str(paths["registry"]),
        "versionManifestPath": str(paths["versions"]),
        "bindingManifestPath": str(paths["bindings"]),
        "readinessStorePath": str(paths["readiness"]),
        "snapshotBasis": "batch-2026-12-26",
        # VS-SDM-014 — the formal SQL path is required; suites override it for
        # the misconfiguration refusals.
        "sqlQueryPath": SQL_PATH,
    }
    if query_auth_mode is not None:
        config["queryAuthMode"] = query_auth_mode
    if federation_models:
        config["federationModels"] = list(federation_models)
    if execution_backend is not None:
        config["executionBackend"] = execution_backend
    if sql_query_path is not None:
        config["sqlQueryPath"] = sql_query_path
    if scope_columns is not None:
        scope_paths = write_scope_files(tmp_path, scope_columns)
        config["subjectScopePath"] = str(scope_paths["subjectScopes"])
        config["credentialScopePath"] = str(scope_paths["credentialScopes"])
    if release_evidence_path is not None:
        config["releaseEvidencePath"] = release_evidence_path
    if acceptance_subject is not None:
        config["acceptanceSubject"] = acceptance_subject
    if acceptance_candidate_version is not None:
        config["acceptanceCandidateVersion"] = acceptance_candidate_version
    config_path = tmp_path / "serve-config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path


def admit_named_source_in_dynamo(table_name: str) -> None:
    """Create the sources table under moto and admit the source as query-ready."""
    import boto3
    from sdm_connector.readiness import READY_FLAG_FIELD

    dynamo = boto3.resource("dynamodb", region_name="us-east-1")
    dynamo.create_table(
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        BillingMode="PAY_PER_REQUEST",
        TableName=table_name,
    )
    dynamo.Table(table_name).put_item(
        Item={
            "PK": f"NS#{NS}",
            "SK": f"SRC#{SRC}",
            "datasourceId": SRC,
            "configuration": json.dumps(
                {
                    "connectorFunctionArn": ARN,
                    "databaseName": DATABASE,
                    "tableFilter": "",
                }
            ),
            READY_FLAG_FIELD: True,
        }
    )


def stub_serve_admission(monkeypatch: Any) -> None:
    """Replace HTTP admission with stubs; the serve suites exercise it natively."""
    import sdm_connector.sql_serve as sql_serve_module

    class StubValidator:
        def validate(self, header: str) -> Any:
            raise AssertionError("admission is exercised by the serve suites")

    class StubIdentityProvider:
        def resolve(self, token: Any) -> Any:
            raise AssertionError("admission is exercised by the serve suites")

    def build_identity(**kwargs: Any) -> tuple[Any, Any]:
        return StubValidator(), StubIdentityProvider

    monkeypatch.setattr(sql_serve_module, "build_http_identity", build_identity)


def stub_replay_admission(monkeypatch: Any, *, namespace: str | None = None) -> None:
    """Working admission stubs for /invoke replays through the real factory.

    The trusted identity seam returns a fixed allowed client and a namespace-
    bound subject; the Cedar seam allows the query action. Every other stage —
    dispatch readiness, live protocol checks, credential selection, paged
    reads, the engine — runs the real code paths over the recording origin.
    An acceptance script replaying a namespace outside this harness pins it
    with the ``namespace`` keyword.
    """
    from types import SimpleNamespace

    import sdm_connector.sql_serve as sql_serve_module

    allowed_namespace = namespace if namespace is not None else NS

    class ReplayValidator:
        def __init__(self) -> None:
            self.headers: list[str] = []

        def validate(self, header: str) -> Any:
            self.headers.append(header)
            if not header.startswith("Bearer "):
                raise PermissionError("no bearer credential")
            return SimpleNamespace(client_id="coa-local-mcp")

    class ReplayIdentityProvider:
        def resolve(self, token: Any) -> Any:
            return SimpleNamespace(
                principal=SimpleNamespace(user_id=REPLAY_SUBJECT),
                allows_namespace=lambda namespace: namespace == allowed_namespace,
            )

    class AllowCedar:
        def __call__(self) -> AllowCedar:
            return self

        def require(self, principal: Any, action: str, namespace: str) -> Any:
            return SimpleNamespace(allowed=True)

    def build_identity(**kwargs: Any) -> tuple[Any, Any]:
        return ReplayValidator(), ReplayIdentityProvider

    monkeypatch.setattr(sql_serve_module, "build_http_identity", build_identity)
    monkeypatch.setattr(sql_serve_module, "build_service", AllowCedar())
