"""Run the enterprise HTTP listeners in one process with independent routing."""

import os
import signal
import threading
from contextlib import ExitStack

import api_entry
import data_catalog_endpoint as catalog
import datazone_endpoint as assets
from sdm_connector import entry


def validate() -> None:
    """Reject unsafe bindings and ambiguous task ownership before opening sockets."""
    if (
        len(
            {
                os.environ[key]
                for key in ("SOURCE_SCAN_JOBS_TABLE", "SDM_SCAN_JOBS_TABLE", "SDM_CONNECTOR_CATALOGS_TABLE")
            }
        )
        != 3
    ):
        raise SystemExit("SDM and generic scan tables and connector catalogs must be distinct")
    for name, expected in {
        "SDM_DISPATCH_ENTRY": "http://127.0.0.1:8345",
        "AWS_ENDPOINT_URL_LAMBDA": "http://127.0.0.1:8343",
        "AWS_ENDPOINT_URL_ATHENA": "http://127.0.0.1:8343",
        "AWS_ENDPOINT_URL_DATAZONE": "http://127.0.0.1:8340",
        "AWS_ENDPOINT_URL_SSM": "http://127.0.0.1:8338",
        "SDM_DISPATCH": "1",
        "CONTROL_PLANE_ROUTES": "1",
        "SOURCES_ROUTES": "1",
    }.items():
        if os.getenv(name) != expected:
            raise SystemExit(f"Invalid {name}")
    for name, port in (
        ("SDM_MANAGEMENT", 8343),
        ("NNI_COMPAT", 8338),
        ("DATAZONE_ENDPOINT", 8340),
        ("DATA_CATALOG", 8341),
    ):
        if os.getenv(name + "_HOST", "127.0.0.1") != "127.0.0.1" or os.getenv(name + "_PORT", str(port)) != str(port):
            raise SystemExit(f"Invalid {name} listener")
    if api_entry.LISTEN_PORT != 8337:
        raise SystemExit("Expected API port 8337")


def start(stack, server, stopped):
    """Supervise a listener and drain its requests before closing dependencies."""
    server.daemon_threads = False

    def serve():
        try:
            server.serve_forever(poll_interval=0.1)
        finally:
            stopped.set()

    thread = threading.Thread(target=serve, name=f"http-{server.server_port}")
    thread.start()
    stack.callback(server.server_close)
    stack.callback(thread.join)
    stack.callback(server.shutdown)


def main() -> None:
    """Start internal listeners before accepting requests from the API Service."""
    validate()
    stopped = threading.Event()
    terminating = threading.Event()

    def terminate(*_):
        terminating.set()
        stopped.set()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    with ExitStack() as stack:
        asset_server = assets.build_assets()
        start(stack, asset_server, stopped)
        catalog.self_check()
        catalog_server = stack.enter_context(catalog.CatalogServer().httpd)
        dedicated, management = entry.build_entry(
            stack, ("127.0.0.1", 8345), scan_table=os.environ["SDM_SCAN_JOBS_TABLE"]
        )
        public, compat = api_entry.build_api(stack)
        for server in (catalog_server, management.httpd, compat, dedicated, public):
            if stopped.is_set():
                break
            start(stack, server, stopped)
        stopped.wait()
        if not terminating.is_set():
            raise SystemExit("API listener stopped unexpectedly")


if __name__ == "__main__":
    main()
