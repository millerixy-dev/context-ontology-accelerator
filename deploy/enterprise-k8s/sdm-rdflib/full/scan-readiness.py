"""Use the same task table, endpoints and volume as the scan processes."""

import os
import socket
import sys
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from sdm_connector.worker_entry import boto3_dynamodb_client, ensure_task_table_isolation

role = sys.argv[1]
if role not in {"api", "worker"}:
    raise SystemExit("Unknown scan probe role")

if role == "worker":
    parent = Path(os.environ["SDM_VERSION_MANIFEST"]).parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise SystemExit("Scan state is not writable")
    client = boto3_dynamodb_client()
    ensure_task_table_isolation(
        os.environ["SOURCE_SCAN_JOBS_TABLE"],
        os.environ["GENERIC_SOURCE_SCAN_JOBS_TABLE"],
        describe_table=lambda name: client.describe_table(TableName=name),
    )

http = build_opener(ProxyHandler({}))
ports = (8337, 8345) if role == "api" else (8345,)
for port in ports:
    with http.open(f"http://127.0.0.1:{port}/ping", timeout=1) as response:
        if response.status != 200:
            raise SystemExit("Scan HTTP endpoint is not healthy")

for port in (8338, 8343, 8340, 8341) if role == "api" else (8343, 8340):
    with socket.create_connection(("127.0.0.1", port), timeout=1):
        pass
