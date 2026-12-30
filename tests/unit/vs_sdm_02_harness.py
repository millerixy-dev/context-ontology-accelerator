# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared harness for the VS-SDM-02 test files.

Not collected by pytest (the module name does not start with ``test_``). It
carries the pieces every SDM-02 suite needs over real code paths:

* :class:`FixtureServer` — a loopback HTTP server speaking the desensitized
  S00017H v3 contract, so adapter and discovery tests run over real sockets
  (paths, Authorization headers, error statuses);
* :class:`CountingResolver` — a credential-resolver spy proving which
  references were resolved and how often;
* :class:`FakeDataZone` — an in-process stand-in for ``SMUSClient`` at the two
  factories the scan pipeline resolves clients from
  (``metadata_writer.SMUSClient`` and ``metadata_store.reader._client``), so
  the REAL ``write_to_datazone`` and ``read_assets_for_datasource`` run
  end-to-end while moto owns DynamoDB/S3/Lambda. Forms are stored verbatim and
  returned through ``formsOutput``, mirroring the local DataZone endpoint
  contract, so ``serialize_form`` → store → ``deserialize_form`` round-trips
  through real code.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

from coa_common.metadata_store.base import AssetResult, SearchResult

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_FIXTURE_DIR = _SDM_DIR / "fixtures" / "s00017h_v3"
_ENGINE_LOCAL_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

NS = "11111111-1111-4111-8111-111111111111"
SRC = "12345678-1234-4123-8123-123456789abc"
CODE = "S00017H"
METADATA_REF = "sdm-metadata"
METADATA_VALUE = "meta-credential-abcdef"
DATABASE = "sdm_gz"

ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz"


class FixtureHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with the fixture harness's mutable attributes."""

    routes: dict[str, tuple[int, dict[str, Any]]]
    requests: list[dict[str, str]]
    lock: threading.Lock


class _Handler(BaseHTTPRequestHandler):
    """Serve a mutable route table and record every request it receives."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        server: FixtureHTTPServer = self.server  # type: ignore[assignment]
        routes, requests, lock = server.routes, server.requests, server.lock
        with lock:
            requests.append({"path": self.path, "authorization": self.headers.get("Authorization", "")})
        entry = routes.get(self.path.split("?")[0])
        with lock:
            if entry is None:
                status, body = 404, {"message": "not found"}
            else:
                status, body = entry
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class FixtureServer:
    """Loopback SDM metadata API over the desensitized fixture documents."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, str]] = []
        self.routes: dict[str, tuple[int, dict[str, Any]]] = {}
        self.httpd = FixtureHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.routes, self.httpd.requests, self.httpd.lock = self.routes, self.requests, self.lock
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def endpoint(self) -> str:
        host, port = self.httpd.server_address[:2]
        if isinstance(host, bytes):  # an IPv6 bind can address by bytes
            host = host.decode()
        return f"http://{host}:{port}"

    def serve(self, stage: str, body: dict[str, Any], *, status: int = 200, view_id: str = CODE) -> None:
        """Bind one metadata stage's response (``dag`` included, it is a route)."""
        paths = {
            "api-protocol": f"/v1/console/views/{view_id}/api-protocol",
            "detail": f"/v1/console/views/{view_id}/detail",
            "outputs": f"/v1/console/views/{view_id}/outputs",
            "inputs": f"/v1/console/views/{view_id}/inputs",
            "relations": f"/v1/console/views/{view_id}/relations",
            "dag": f"/v1/console/views/{view_id}/dag",
        }
        self.routes[paths[stage]] = (status, body)

    def serve_canonical(self) -> None:
        """Serve all five contract documents from the fixture directory."""
        for stage, name in (
            ("api-protocol", "api_protocol"),
            ("detail", "detail"),
            ("outputs", "outputs"),
            ("inputs", "inputs"),
            ("relations", "relations"),
        ):
            self.serve(stage, self.fixture(name))

    @staticmethod
    def fixture(name: str) -> dict[str, Any]:
        """One desensitized contract document, parsed."""
        return json.loads((_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))

    def served_paths(self) -> list[dict[str, str]]:
        with self.lock:
            return list(self.requests)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class CountingResolver:
    """Credential-resolver spy: every resolution is counted per reference.

    Wraps :class:`sdm_connector.credentials.SdmCredentialResolver` lazily so the
    harness import stays light for suites that never resolve credentials.
    """

    def __init__(self, environ: dict[str, str]) -> None:
        from sdm_connector.credentials import SdmCredentialResolver

        self._resolver = SdmCredentialResolver(environ=environ)
        self.resolutions: list[str] = []

    def resolve(self, ref: str) -> str:
        self.resolutions.append(ref)
        return self._resolver.resolve(ref)

    def bearer_for(self, ref: str) -> str:
        return f"Bearer {self.resolve(ref)}"


class FakeDataZone:
    """In-memory ``SMUSClient`` stand-in shared by the real writer and reader.

    One store per data source project; thread-safe because the native writer
    fans out per-table writes across a thread pool. ``search_assets`` matches
    the way DataZone search is used here: substring match of the search text
    against the asset name.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.assets: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def search_assets(
        self,
        *,
        project_id: str,
        search_text: str,
        max_results: int = 50,
        next_token: str | None = None,
        include_forms: bool = False,
        search_in_attributes: list[str] | None = None,
    ) -> SearchResult:
        with self.lock:
            items = [
                AssetResult(asset_id=asset_id, name=item["name"], project_id=project_id)
                for asset_id, item in self.assets.items()
                if search_text in item["name"]
            ]
        return SearchResult(items=items, next_token=None)

    def create_asset(
        self,
        *,
        project_id: str,
        name: str,
        type_identifier: str,
        description: str = "",
        forms_input: list[dict[str, str]] | None = None,
    ) -> AssetResult:
        with self.lock:
            self._counter += 1
            asset_id = f"asset-{self._counter}"
            self.assets[asset_id] = {
                "name": name,
                "description": description,
                "forms": list(forms_input or []),
            }
            return AssetResult(asset_id=asset_id, name=name, project_id=project_id)

    def create_asset_revision(
        self,
        *,
        asset_id: str,
        name: str,
        description: str = "",
        forms_input: list[dict[str, str]] | None = None,
    ) -> AssetResult:
        with self.lock:
            if asset_id not in self.assets:
                raise KeyError(asset_id)
            self.assets[asset_id].update(
                {
                    "name": name,
                    "description": description,
                    "forms": list(forms_input or []),
                }
            )
            return AssetResult(asset_id=asset_id, name=name, project_id=self.assets[asset_id].get("project", ""))

    def get_asset_forms(self, *, asset_id: str) -> dict[str, Any]:
        with self.lock:
            item = self.assets[asset_id]
            return {"formsOutput": [dict(form) for form in item["forms"]]}

    def forms_payload(self, asset_id: str) -> dict[str, Any]:
        """The deserialized CoaTableMetadata payload of an asset's first form."""
        import coa_common.datazone_forms as forms

        detail = self.get_asset_forms(asset_id=asset_id)
        (form,) = [f for f in detail["formsOutput"] if f["formName"] == forms.FORM_TYPE_NAME]
        return json.loads(form["content"])


def datazone_factories(fake: FakeDataZone) -> tuple[Any, Any]:
    """Replacements for the two client factories the scan pipeline resolves from.

    ``write_to_datazone`` builds its client from ``metadata_writer.SMUSClient``;
    ``read_assets_for_datasource`` from ``metadata_store.reader._client``. Both
    receive the same :class:`FakeDataZone`, so one discovery's writes are exactly
    what a later re-scan reads.
    """

    def writer_client(**_kwargs: Any) -> FakeDataZone:
        return fake

    def reader_client(domain_id: str, session_name: str) -> FakeDataZone:
        return fake

    return writer_client, reader_client


def load_scan_worker() -> ModuleType:
    """The local scan worker module, loaded from its deploy script path once."""
    script = _ENGINE_LOCAL_DIR / "scan_worker.py"
    if not script.exists():
        raise RuntimeError("deploy/macos/vs-onto-engine-local/scan_worker.py is absent from this checkout")
    existing = sys.modules.get("vs_onto_scan_worker")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("vs_onto_scan_worker", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vs_onto_scan_worker"] = module
    spec.loader.exec_module(module)
    return module
