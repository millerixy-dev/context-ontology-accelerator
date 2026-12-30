"""Run in the scan/model image on an isolated network for startup validation."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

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
        RESOURCE_PREFIX="fixture-",
        SDM_CONNECTOR_REGISTRY=str(registry),
    )
    processes = []
    try:
        for module, port, settings in (
            ("sdm_connector.entry", 8345, {"SOURCE_SCAN_JOBS_TABLE": "fixture-sdm-jobs"}),
            (
                "api_entry",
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
            ),
        ):
            child = subprocess.Popen(
                [sys.executable, "-m", module],
                env={**env, **settings, "API_ENTRY_PORT": str(port)},
            )
            processes.append(child)
            for _ in range(80):
                try:
                    with urlopen(f"http://127.0.0.1:{port}/ping", timeout=1) as response:
                        if response.status == 200:
                            print(f"{module} started and passed /ping")
                            break
                except OSError:
                    if child.poll() is not None:
                        raise
                    time.sleep(0.25)
            else:
                raise SystemExit(f"{module} did not start")
    finally:
        for child in reversed(processes):
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
