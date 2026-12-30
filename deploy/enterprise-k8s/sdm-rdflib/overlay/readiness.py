"""Check transport and storage readiness without requiring an ACTIVE deployment."""

import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

import boto3
from botocore.config import Config

role = sys.argv[1]
release_root = Path(os.environ["COA_TTL_RELEASE_ROOT"])
if not release_root.is_dir() or not os.access(release_root, os.R_OK | os.X_OK):
    raise SystemExit("TTL release root is not readable")

http = build_opener(ProxyHandler({}))
settings = Config(connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 1})

if role == "engine":
    for directory in (release_root, Path(os.environ["INDUCE_OUTPUT_DIR"])):
        if not directory.is_dir() or not os.access(directory, os.W_OK | os.X_OK):
            raise SystemExit("Engine cannot write its release or revision volume")
    with http.open("http://127.0.0.1:8001/health", timeout=2) as response:
        if response.status != 200:
            raise SystemExit("Engine health check failed")
elif role in {"mcp", "sql"}:
    with socket.create_connection(("127.0.0.1", 8000 if role == "mcp" else 18892), timeout=1):
        pass
    oidc = json.loads(Path("/etc/coa/identity/oidc.json").read_text())
    for issuer in oidc["issuers"]:
        jwks_uri = issuer["jwks_uri"]
        endpoint = urlsplit(jwks_uri)
        if (endpoint.scheme, endpoint.hostname, endpoint.port) != ("http", "127.0.0.1", 8081):
            raise SystemExit("OIDC keys must use the configured loopback relay")
        with http.open(jwks_uri, timeout=2) as response:
            if not json.load(response).get("keys"):
                raise SystemExit("OIDC relay returned no keys")
    auth_db = boto3.client(
        "dynamodb",
        endpoint_url="http://127.0.0.1:18080",
        region_name=os.environ["COA_AUTH_REGION"],
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
        config=settings,
    )
    if auth_db.describe_table(TableName=os.environ["COA_AUTH_RRM_TABLE"])["Table"]["TableStatus"] != "ACTIVE":
        raise SystemExit("Authorization table is not active")
else:
    raise SystemExit("Unknown TTL process role")

ddb = boto3.client(
    "dynamodb",
    region_name=os.getenv("DYNAMODB_REGION", os.getenv("NA_REGION", "us-east-1")),
    config=settings,
)
if ddb.describe_table(TableName=os.environ["DYNAMODB_TABLE"])["Table"]["TableStatus"] != "ACTIVE":
    raise SystemExit("Ontology control table is not active")
