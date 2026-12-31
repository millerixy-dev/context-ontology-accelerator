"""Run API, SDM entry and Engine in the unified backend on an isolated network."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from importlib.resources import files
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# Installed resources must be present without any source-tree bind mount.
assert files("coa_ontology.inducer.strategies").joinpath("prompts/rigor_system.prompt").is_file()
assert any(files("coa_authorization").joinpath("seed").iterdir())

with tempfile.TemporaryDirectory() as folder:
    registry = Path(folder) / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "connectors": {
                    "sdm-fixture": {
                        "type": "sdm",
                        "arn": "arn:aws:lambda:us-east-1:000000000000:function:sdm-fixture",
                        "endpoint": "http://127.0.0.1:9900",
                        "database": "fixture",
                        "namespaces": ["00000000-0000-4000-8000-000000000001"],
                        "metadataCredentialRef": "fixture",
                        "models": ["fixture-model"],
                        "tables": ["fixture-table"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        ONTOLOGY_ENGINE_ENDPOINT="http://127.0.0.1:8001",
        JWKS_ISSUER="http://127.0.0.1:8081/realms/fixture",
        AWS_REGION="us-east-1",
        AWS_ACCESS_KEY_ID="fixture",
        AWS_SECRET_ACCESS_KEY="fixture",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_ENDPOINT_URL_DYNAMODB="http://127.0.0.1:18080",
        AWS_ENDPOINT_URL_LAMBDA="http://127.0.0.1:8343",
        AWS_ENDPOINT_URL_ATHENA="http://127.0.0.1:8343",
        AWS_ENDPOINT_URL_DATAZONE="http://127.0.0.1:8340",
        AWS_ENDPOINT_URL_SSM="http://127.0.0.1:8338",
        DATAZONE_DOMAIN_ID="fixture",
        PROJECT_ACCESS_ROLE_ARN_SSM="/fixture/role",
        DYNAMODB_TABLE="fixture-ontology",
        RESOURCE_ROLE_MAPPINGS_TABLE_NAME="fixture-rrm",
        RESOURCE_ROLE_MAPPINGS_TABLE="fixture-rrm",
        ROLES_TABLE_NAME="fixture-roles",
        ROLES_TABLE="fixture-roles",
        NAMESPACES_TABLE_NAME="fixture-namespaces",
        NAMESPACES_TABLE="fixture-namespaces",
        SMUS_DOMAIN_ID="fixture",
        ALLOWED_ORIGIN="http://127.0.0.1:8080",
        SOURCES_TABLE="fixture-sources",
        IDEMPOTENCY_TABLE="fixture-idempotency",
        BUCKET_NAME="fixture-artifacts",
        ONTOLOGY_ARTIFACTS_BUCKET="fixture-artifacts",
        RESOURCE_PREFIX="fixture-",
        SDM_SCAN_JOBS_TABLE="fixture-sdm-jobs",
        SDM_CONNECTOR_CATALOGS_TABLE="fixture-catalogs",
        SDM_CONNECTOR_REGISTRY=str(registry),
    )
    processes = []
    try:
        for module, port, settings, path, extra in (
            (
                "unified_api",
                8337,
                dict(
                    SOURCE_SCAN_JOBS_TABLE="fixture-generic-jobs",
                    CONTROL_PLANE_ROUTES="1",
                    SOURCES_ROUTES="1",
                    INDUCIBLE_PROJECTION="1",
                    ONTOLOGY_PREFIX_ROUTES="1",
                    SDM_DISPATCH="1",
                    SDM_DISPATCH_ENTRY="http://127.0.0.1:8345",
                ),
                "/ping",
                [],
            ),
            (
                "uvicorn",
                8001,
                {"WORKBENCH_BACKEND": "ttl_release_only"},
                "/health",
                ["coa_ontology.main:app", "--host", "127.0.0.1", "--port", "8001"],
            ),
        ):
            command = [sys.executable, "-m", module, *extra]
            if module == "unified_api":
                # Only storage checks need a live backend. Exercise the real socket lifecycle.
                command = [
                    sys.executable,
                    "-c",
                    """
from unittest.mock import patch
import unified_api
with (
    patch("datazone_endpoint.AssetStore.ensure_table"),
    patch("datazone_endpoint.self_check"),
    patch("data_catalog_endpoint.self_check"),
):
    unified_api.main()
""",
                ]
            child = subprocess.Popen(
                command,
                env={**env, **settings, "API_ENTRY_PORT": str(port)},
            )
            processes.append(child)
            for _ in range(160):
                if child.poll() is not None:
                    raise SystemExit(f"{module} exited before startup")
                try:
                    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=1) as response:
                        if response.status == 200:
                            print(f"{module} started and passed {path}")
                            break
                except OSError:
                    if child.poll() is not None:
                        raise
                    time.sleep(0.25)
            else:
                raise SystemExit(f"{module} did not start")
            if child.poll() is not None:
                raise SystemExit(f"{module} exited during startup")
            if module == "unified_api":
                for internal in (8338, 8340, 8341, 8343, 8345):
                    with socket.create_connection(("127.0.0.1", internal), timeout=2):
                        pass
                with urlopen("http://127.0.0.1:8345/ping", timeout=2) as response:
                    assert response.status == 200
                # Only the public listener has the control-plane namespace routes.
                headers = {"Origin": env["ALLOWED_ORIGIN"], "Access-Control-Request-Method": "GET"}
                for address, expected in ((8337, 200), (8345, 403)):
                    request = Request(f"http://127.0.0.1:{address}/namespaces", headers=headers, method="OPTIONS")
                    try:
                        with urlopen(request, timeout=2) as response:
                            status = response.status
                    except HTTPError as exc:
                        status = exc.code
                    if status != expected:
                        raise SystemExit(f"Unexpected namespace preflight on {address}: {status}")
    finally:
        for child in reversed(processes):
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)
    if processes[0].returncode != 0:
        raise SystemExit("Unified API did not shut down cleanly")
    for port in (8337, 8338, 8340, 8341, 8343, 8345):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
