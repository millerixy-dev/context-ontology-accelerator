# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""SDM HTTP credentials and endpoint boundaries over loopback."""

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PROTOCOL_BYTES = (
    _REPO_ROOT / "deploy" / "shared" / "sdm-connector" / "fixtures" / "s00017h_v3" / "api_protocol.json"
).read_bytes()

# The harness adds the deployment package to sys.path.
# isort: off
from vs_sdm_02_harness import CODE

from sdm_connector.api_client import SdmApiClient, SdmApiError, SdmContractError
from sdm_connector.query_client import SdmQueryClient
# isort: on

pytestmark = pytest.mark.unit

LoopbackEndpoint = tuple[str, list[tuple[str, str | None, str | None]]]


@pytest.fixture
def endpoint() -> Iterator[LoopbackEndpoint]:
    requests: list[tuple[str, str | None, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            requests.append((path, self.headers.get("Authorization"), self.headers.get("X-API-Key")))
            if path.endswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{server.server_port}/model/read")
            elif path.endswith("/unauthorized"):
                self.send_response(401)
            elif path.endswith("/forbidden"):
                self.send_response(403)
            else:
                self.send_response(200)
            self.end_headers()
            if path.endswith("/api-protocol"):
                # the read boundary normalizes the metadata envelope, so the
                # loopback serves a document in the canonical shape
                self.wfile.write(_PROTOCOL_BYTES)
            else:
                self.wfile.write(b'{"version":"3","rows":[]}')

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def test_header_selection(endpoint: LoopbackEndpoint) -> None:
    base, requests = endpoint
    SdmApiClient(base, bearer="Bearer metadata-fixture").api_protocol(CODE)
    SdmQueryClient(base, api_key="query-fixture").read_page("/model/read", page=1, page_size=1, sort="id", batch="1")
    assert requests == [
        (f"/v1/console/views/{CODE}/api-protocol", "Bearer metadata-fixture", None),
        ("/model/read", None, "query-fixture"),
    ]


@pytest.mark.parametrize("path", ["//invalid.example/model", "https://invalid.example/model", "/model/../read"])
def test_invalid_path_never_sends_credentials(endpoint: LoopbackEndpoint, path: str) -> None:
    base, requests = endpoint
    client = SdmQueryClient(base, api_key="query-fixture")
    with pytest.raises(SdmContractError):
        client.read_page(path, page=1, page_size=1, sort="id", batch="1")
    assert requests == []


@pytest.mark.parametrize(("path", "status"), [("redirect", 302), ("unauthorized", 401), ("forbidden", 403)])
def test_failed_response_is_not_retried(endpoint: LoopbackEndpoint, path: str, status: int) -> None:
    base, requests = endpoint
    client = SdmQueryClient(base, api_key="query-fixture")
    with pytest.raises(SdmApiError) as failure:
        client.read_page(f"/model/{path}", page=1, page_size=1, sort="id", batch="1")
    assert failure.value.status == status
    assert requests == [(f"/model/{path}", None, "query-fixture")]
