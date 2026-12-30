# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Task 3.1/3.3 verification: route-group matrix for the sources API.

Spawns ``deploy/macos/vs-onto-engine-local/api_entry.py`` once per
``CONTROL_PLANE_ROUTES`` x ``SOURCES_ROUTES`` combination, each on its own
loopback port with the same environment the start script exports (auth tables
on ExtendDB, Keycloak JWKS, engine endpoint). One real Keycloak code+PKCE
login mints the steward's bearer token; the steward holds ``data-steward`` on
namespace A, which the native Cedar seed maps to both ``viewSource`` and
``manageSource``.

Matrix (task 3.1 acceptance):

  both off       POST /namespaces/{A}/sources -> 403 Missing Authentication Token
                 GET  /namespaces             -> 403 Missing Authentication Token
  CP only        GET  /namespaces             -> 200 native namespaces list
                 POST .../sources             -> 403 Missing Authentication Token
  sources only   GET  .../sources             -> 200 native {"items": [...]}
                 GET  /namespaces             -> 403 Missing Authentication Token
                 OPTIONS .../sources          -> 200 preflight, POST advertised
  both on        GET  /namespaces -> 200; GET .../sources -> 200
                 POST .../sources {"sourceType": "BOGUS"}
                                              -> 400 {"error": ...} from the
                       unmodified handler's Smithy validation, then the list
                       still reads back (native contract responses)

The Secrets Manager/STS endpoint vars point at a closed loopback port on
purpose: none of these cases may resolve credentials, and if a regression ever
made one try, it must fail fast locally rather than reach real AWS.

Task 4.3 adds the scan-behaviors combo: it spawns its own entry with the REAL
secrets/datazone endpoints (creation resolves the credential binding), creates
four JDBC sources through the native create route — ``tableFilter: Claim*``,
unfiltered, unreachable host port, wrong-password secret — and runs the local
scan worker (the start script's ``scan-worker`` command) until every scan job
is terminal. The recorded outcomes are asserted through the same API:
the filtered source lands in PENDING_REVIEW with exactly the matching tables
listed, the unfiltered one lists exactly the pc_insurance tables with no
``pg_catalog`` / ``information_schema`` rows, and the unreachable and
auth-failure sources land in SCAN_FAILED with the handler's client-safe
scan-job errorMessage.

Task 5.1 adds the review-persistence cases on the unfiltered source: table
detail, metadata override read-back, review approve (counted in
tablesApproved), restart persistence via a fresh entry, explicit-deny 403
for a steward of another namespace on every table operation, and domain
isolation — an entry configured with another SMUS domain sees no tables.

Task 3.3 adds the unauthorized-access section: authenticated principals
without ``manageSource`` on the namespace (an outsider with no roles, and a
steward of a different namespace) get the authorizer's explicit-deny 403 on
create, rescan and delete — which, with the secrets chain closed, is also the
proof that no credentials resolution or database connection happened.

Evidence lands in ~/.coa-vs-onto-engine-local/evidence/sources-api-cases.jsonl.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets as pysecrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRY_SCRIPT = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "api_entry.py"
SCAN_WORKER_SCRIPT = REPO_ROOT / "scripts" / "vs-onto-engine-local.sh"
EVIDENCE = Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "sources-api-cases.jsonl"

KEYCLOAK = os.getenv("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
CLIENT = "coa-ontology-entry"
REDIRECT = "http://127.0.0.1:8337/callback"
PASSWORD = os.environ["COA_ONTO_LOCAL_TEST_PASSWORD"]

ENGINE = "http://127.0.0.1:8001"
EXTENDDB = os.getenv("VS_ONTO_ENGINE_DDB_ENDPOINT", "http://127.0.0.1:18080")

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
STEWARD = "onto-steward"
OUTSIDER = "onto-outsider"
CROSS = "onto-cross"

SOURCES_PATH = f"/namespaces/{NS_A}/sources"
# Syntactically valid source id for deny cases: the authorizer runs before
# any handler, so existence is irrelevant — a deny here is authorization,
# not a 404 from the business handler.
DENY_SOURCE_ID = "00000000-0000-4000-8000-000000000000"
DENY_RESCAN_PATH = f"/namespaces/{NS_A}/sources/{DENY_SOURCE_ID}/rescan"
DENY_DELETE_PATH = f"/namespaces/{NS_A}/sources/{DENY_SOURCE_ID}"
MISSING_TOKEN = "Missing Authentication Token"
EXPLICIT_DENY_PREFIX = "User is not authorized"

# Closed port: a credentials call here is a bug and must fail fast, locally.
NO_SECRETS = "http://127.0.0.1:1"

_session = requests.Session()
_session.trust_env = False

# This run's records only; the evidence file accumulates across runs.
RUN_RECORDS: list[dict] = []


class Case:
    """One acceptance case: run, capture, append evidence."""

    def __init__(self, name: str, expect: str):
        self.name = name
        self.expect = expect
        self.observed: dict = {}
        self.passed = False

    def ok(self, **observed: Any) -> None:
        self.passed = True
        self.observed = observed

    def fail(self, **observed: Any) -> None:
        self.observed = observed

    def __enter__(self) -> Case:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            self.fail(error=f"{exc_type.__name__}: {exc}")
        record = {"case": self.name, "expect": self.expect, "pass": self.passed, **self.observed}
        RUN_RECORDS.append(record)
        with open(EVIDENCE, "a") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
        print(("PASS " if self.passed else "FAIL ") + self.name, flush=True)
        if not self.passed:
            print("     " + json.dumps(record, default=str)[:500], flush=True)


def entry_request(
    base: str,
    method: str,
    path: str,
    token: str | None = None,
    body: dict | None = None,
    headers: dict | None = None,
) -> requests.Response:
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    return _session.request(method, base + path, json=body, headers=h, timeout=60)


# --- Keycloak authorization-code + S256 PKCE login (headless) ---------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def login(username: str) -> str:
    """One real code+PKCE login; returns the access token."""
    verifier = _b64url(pysecrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = pysecrets.token_urlsafe(16)
    session = requests.Session()
    session.trust_env = False
    auth_url = (
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/auth"
        f"?client_id={CLIENT}&response_type=code&redirect_uri={urllib.parse.quote(REDIRECT)}"
        f"&scope=openid%20email%20profile&state={state}&nonce={pysecrets.token_urlsafe(16)}"
        f"&code_challenge={challenge}&code_challenge_method=S256"
    )
    page = session.get(auth_url, timeout=15)
    page.raise_for_status()
    match = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if not match:
        raise SystemExit("keycloak login form not found")
    action = html.unescape(match.group(1)).replace("&amp;", "&")
    cookie_header = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    posted = session.post(
        action,
        data={"username": username, "password": PASSWORD, "credentialId": "", "login": "Sign in"},
        headers={"Cookie": cookie_header} if cookie_header else {},
        timeout=15,
        allow_redirects=False,
    )
    location = posted.headers.get("Location", "")
    if not location:
        raise SystemExit(f"login for {username} did not redirect (status {posted.status_code})")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        raise SystemExit(f"login error for {username}: {query['error']}")
    code = query["code"][0]
    token_resp = session.post(
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": CLIENT,
            "code_verifier": verifier,
        },
        timeout=15,
    )
    token_resp.raise_for_status()
    return str(token_resp.json()["access_token"])


# --- entry process per combination ------------------------------------------

# Mirrors cmd_authz_env/cmd_entry: the authorizer's and ontology proxy's native
# env. Present for every spawn so the four combinations differ ONLY in the
# route-group gates.
BASE_ENV = {
    "NO_PROXY": "127.0.0.1,localhost",
    "no_proxy": "127.0.0.1,localhost",
    "HTTP_PROXY": "",
    "HTTPS_PROXY": "",
    "http_proxy": "",
    "https_proxy": "",
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "AWS_ENDPOINT_URL_DYNAMODB": EXTENDDB,
    "JWKS_ISSUER": f"{KEYCLOAK}/realms/{REALM}",
    "JWKS_URI": f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/certs",
    "CLIENT_ID": "coa-local-api",
    "GROUP_CLAIM_NAME": "groups",
    "RESOURCE_ROLE_MAPPINGS_TABLE_NAME": "vs-onto-engine-local-rrm",
    "ROLES_TABLE_NAME": "vs-onto-engine-local-roles",
    "NAMESPACES_TABLE_NAME": "vs-onto-engine-local-namespaces",
    "RRM_TABLE_NAME": "vs-onto-engine-local-rrm",
    "IDEMPOTENCY_TABLE": "vs-onto-engine-local-idempotency",
    "ONTOLOGY_ENGINE_ENDPOINT": ENGINE,
    "ALLOWED_ORIGIN": "http://127.0.0.1:5173",
    "ROLES_CACHE_TTL_SECONDS": "1",
    "LOG_LEVEL": "INFO",
}

# Mirrors the script's CP_ENV block.
CP_ENV = {
    "CONTROL_PLANE_ROUTES": "1",
    "NAMESPACES_TABLE": "vs-onto-engine-local-namespaces",
    "ROLES_TABLE": "vs-onto-engine-local-roles",
    "RESOURCE_ROLE_MAPPINGS_TABLE": "vs-onto-engine-local-rrm",
    "DATAZONE_DOMAIN_ID": "coa-local-domain",
    "PROJECT_ACCESS_ROLE_ARN_SSM": "/coa-local/namespace/project-access-role-arn",
    "NNI_PROJECT_ACCESS_ROLE_ARN": "arn:aws:iam::000000000000:role/coa-local-project-access",
    "RESOURCE_PREFIX": "vs-onto-engine-local-",
    "AWS_ENDPOINT_URL_DATAZONE": "http://127.0.0.1:8338",
    "AWS_ENDPOINT_URL_SSM": "http://127.0.0.1:8338",
    "NNI_COMPAT_PORT": "8338",
}

# The sources handler's module-level env (task 3.2 wires the same values in
# the start script). SCAN_QUEUE_URL stays unset: record-only scan enqueue.
SOURCES_ENV = {
    "SOURCES_ROUTES": "1",
    "SOURCES_TABLE": "vs-onto-engine-local-sources",
    "SOURCE_SCAN_JOBS_TABLE": "vs-onto-engine-local-source-scan-jobs",
    "NAMESPACES_TABLE": "vs-onto-engine-local-namespaces",
    "IDEMPOTENCY_TABLE": "vs-onto-engine-local-idempotency",
    "BUCKET_NAME": "coa-ontology-artifacts-local",
    "AWS_ENDPOINT_URL_SECRETS_MANAGER": NO_SECRETS,
    "AWS_ENDPOINT_URL_STS": NO_SECRETS,
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def spawn_entry(
    port: int, cp: bool, sources: bool, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.Popen[Any], str]:
    """One entry process for one combination; caller terminates it."""
    env = {**os.environ, **BASE_ENV, "API_ENTRY_HOST": "127.0.0.1", "API_ENTRY_PORT": str(port)}
    if cp:
        env.update(CP_ENV)
    if sources:
        env.update(SOURCES_ENV)
    if extra_env:
        env.update(extra_env)
    base = f"http://127.0.0.1:{port}"
    fd, log_name = tempfile.mkstemp(prefix="vsjdbc-entry-", suffix=".log")
    os.close(fd)
    log_path = Path(log_name)
    with log_path.open("wb") as log:
        # The child inherits the fd; closing the parent-side handle keeps the
        # process logging while this function returns.
        proc = subprocess.Popen([sys.executable, str(ENTRY_SCRIPT)], env=env, stdout=log, stderr=log)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"entry exited early ({proc.returncode}):\n{log_path.read_text(errors='replace')[-2000:]}")
        try:
            if _session.get(base + "/ping", timeout=2).status_code == 200:
                return proc, base
        except Exception:
            pass
        time.sleep(0.3)
    proc.terminate()
    raise SystemExit(f"entry not ready in time:\n{log_path.read_text(errors='replace')[-2000:]}")


# --- the matrix --------------------------------------------------------------


def run_both_off(base: str, token: str) -> None:
    with Case("A1-both-off-sources-post-403", "POST .../sources -> 403 Missing Authentication Token") as case:
        r = entry_request(base, "POST", SOURCES_PATH, token, body={})
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message") == MISSING_TOKEN
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("A2-both-off-namespaces-get-403", "GET /namespaces -> 403 Missing Authentication Token") as case:
        r = entry_request(base, "GET", "/namespaces", token)
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message") == MISSING_TOKEN
        ) else case.fail(status=r.status_code, body=r.text[:200])


def run_cp_only(base: str, token: str) -> None:
    with Case("B1-cp-only-namespaces-list-200", "GET /namespaces -> 200 native namespaces list") as case:
        r = entry_request(base, "GET", "/namespaces", token)
        payload = r.json()
        case.ok(status=r.status_code, count=len(payload.get("namespaces", []))) if (
            r.status_code == 200 and isinstance(payload.get("namespaces"), list)
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("B2-cp-only-sources-post-403", "POST .../sources unbound -> 403 Missing Authentication Token") as case:
        r = entry_request(base, "POST", SOURCES_PATH, token, body={})
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message") == MISSING_TOKEN
        ) else case.fail(status=r.status_code, body=r.text[:200])


def run_sources_only(base: str, token: str) -> None:
    with Case("C1-sources-only-list-200", "GET .../sources -> 200 native items list") as case:
        r = entry_request(base, "GET", SOURCES_PATH, token)
        payload = r.json()
        case.ok(status=r.status_code, itemCount=len(payload.get("items", []))) if (
            r.status_code == 200 and isinstance(payload.get("items"), list)
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("C2-sources-only-namespaces-403", "GET /namespaces unbound -> 403 Missing Authentication Token") as case:
        r = entry_request(base, "GET", "/namespaces", token)
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message") == MISSING_TOKEN
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("C3-sources-only-preflight-200", "OPTIONS .../sources -> 200 with POST advertised") as case:
        r = entry_request(
            base,
            "OPTIONS",
            SOURCES_PATH,
            headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST"},
        )
        methods = r.headers.get("Access-Control-Allow-Methods", "")
        case.ok(status=r.status_code, allowMethods=methods) if (
            r.status_code == 200 and "POST" in methods
        ) else case.fail(status=r.status_code, allowMethods=methods)


def run_both_on(base: str, token: str) -> None:
    with Case("D1-both-on-namespaces-list-200", "GET /namespaces -> 200 with both groups bound") as case:
        r = entry_request(base, "GET", "/namespaces", token)
        payload = r.json()
        case.ok(status=r.status_code, count=len(payload.get("namespaces", []))) if (
            r.status_code == 200 and isinstance(payload.get("namespaces"), list)
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("D2-both-on-sources-list-200", "GET .../sources -> 200 native items list") as case:
        r = entry_request(base, "GET", SOURCES_PATH, token)
        payload = r.json()
        case.ok(status=r.status_code, itemCount=len(payload.get("items", []))) if (
            r.status_code == 200 and isinstance(payload.get("items"), list)
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("D3-both-on-create-native-400", "POST .../sources bogus sourceType -> 400 native error body") as case:
        r = entry_request(base, "POST", SOURCES_PATH, token, body={"sourceType": "BOGUS"})
        body = r.json()
        case.ok(status=r.status_code, error=body.get("error", "")[:80]) if (
            r.status_code == 400 and "error" in body
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with Case("D4-both-on-list-after-reject", "GET .../sources still 200 native contract after the 400") as case:
        r = entry_request(base, "GET", SOURCES_PATH, token)
        payload = r.json()
        case.ok(status=r.status_code, itemCount=len(payload.get("items", []))) if (
            r.status_code == 200 and isinstance(payload.get("items"), list)
        ) else case.fail(status=r.status_code, body=r.text[:200])


def run_unauthorized(base: str, _token: str) -> None:
    """Task 3.3: authenticated principals without manageSource on NS_A.

    The secrets chain points at a closed port (SOURCES_ENV) for every spawn:
    any credentials resolution or database connection attempt would surface
    as a 5xx, so the explicit-deny 403s below are themselves the evidence
    that the authorizer stopped the request before the handler ran.
    """
    outsider = login(OUTSIDER)
    cross = login(CROSS)

    def explicit_deny(r: requests.Response) -> bool:
        return r.status_code == 403 and r.json().get("message", "").startswith(EXPLICIT_DENY_PREFIX)

    with Case(
        "E1-outsider-create-deny", "outsider POST .../sources -> 403 explicit deny (no handler side effects)"
    ) as case:
        r = entry_request(base, "POST", SOURCES_PATH, outsider, body={"sourceType": "DATABASE"})
        case.ok(status=r.status_code, body=r.json()) if explicit_deny(r) else case.fail(
            status=r.status_code, body=r.text[:200]
        )

    with Case("E2-outsider-rescan-deny", "outsider POST .../rescan -> 403 explicit deny") as case:
        r = entry_request(base, "POST", DENY_RESCAN_PATH, outsider, body={})
        case.ok(status=r.status_code, body=r.json()) if explicit_deny(r) else case.fail(
            status=r.status_code, body=r.text[:200]
        )

    with Case("E3-outsider-delete-deny", "outsider DELETE .../sources/{id} -> 403 explicit deny") as case:
        r = entry_request(base, "DELETE", DENY_DELETE_PATH, outsider)
        case.ok(status=r.status_code, body=r.json()) if explicit_deny(r) else case.fail(
            status=r.status_code, body=r.text[:200]
        )

    with Case(
        "E4-cross-namespace-create-deny",
        "cross (data-steward on B) POST create on A -> 403 explicit deny",
    ) as case:
        r = entry_request(base, "POST", SOURCES_PATH, cross, body={"sourceType": "DATABASE"})
        case.ok(status=r.status_code, body=r.json()) if explicit_deny(r) else case.fail(
            status=r.status_code, body=r.text[:200]
        )


COMBOS: list[tuple[str, bool, bool]] = [
    ("both-off", False, False),
    ("cp-only", True, False),
    ("sources-only", False, True),
    ("both-on", True, True),
    ("unauthorized", True, True),
]

RUNNERS = {
    "both-off": run_both_off,
    "cp-only": run_cp_only,
    "sources-only": run_sources_only,
    "both-on": run_both_on,
    "unauthorized": run_unauthorized,
}


# --- vs-jdbc-source-local task 4.3: scan behaviors through the local worker --

GOOD_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01"
BAD_PASSWORD_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-badpass-L0cal01"
# Native create binds one secret ARN per host/port/engine per namespace, so the
# unreachable-host case carries its own (real-password) fixture secret instead
# of sharing the healthy sources' one — sharing would be a native 400.
UNREACHABLE_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-unreach-L0cal01"
SECRETS_BASE = os.getenv("VS_ONTO_ENGINE_SECRETS_BASE", "http://127.0.0.1:8339")
DATAZONE_BASE = os.getenv("VS_ONTO_ENGINE_DATAZONE_BASE", "http://127.0.0.1:8340")
DDB_ENDPOINT = os.getenv("VS_ONTO_ENGINE_DDB_ENDPOINT", "http://127.0.0.1:18080")
WORKER_TIMEOUT_SECONDS = 180
PC_INSURANCE_TABLES = {"Claim", "Claim_Amount", "Policy", "Policy_Amount", "Premium"}
SYSTEM_SCHEMA_PREFIXES = ("pg_catalog.", "information_schema.")
TERMINAL_JOB_STATUSES = {"COMPLETED", "FAILED"}

# Overrides for the scan-behaviors combo's entry spawn: creation resolves the
# credential binding (real secrets endpoint), and the sources handler's table
# routes read discovered tables through the datazone asset endpoint. These win
# over SOURCES_ENV's deliberately-closed-port values and CP_ENV's 8338 datazone.
SCAN_ENV = {
    "AWS_ENDPOINT_URL_SECRETS_MANAGER": SECRETS_BASE,
    "AWS_ENDPOINT_URL_STS": SECRETS_BASE,
    "AWS_ENDPOINT_URL_DATAZONE": DATAZONE_BASE,
    "RESOURCE_PREFIX": "vs-onto-engine-local-",
    "SMUS_DOMAIN_ID": "coa-local-domain",
}


def _jdbc_body(name: str, *, port: int, secret_arn: str, table_filter: str | None) -> dict[str, Any]:
    config: dict[str, Any] = {
        "engine": "POSTGRESQL",
        "host": "127.0.0.1",
        "port": port,
        "databaseName": "pc_insurance",
        "credentialSecretArn": secret_arn,
    }
    if table_filter:
        config["tableFilter"] = table_filter
    return {
        "sourceType": "DATABASE",
        "databaseSource": {
            "name": name,
            "jdbcConfiguration": config,
            "metadataEnrichmentEnabled": False,
        },
    }


def _scan_job_row(table: Any, source_id: str) -> dict[str, Any] | None:
    """Newest scan-job row for a source (PK=SRC#<id>, newest SK wins)."""
    from boto3.dynamodb.conditions import Key  # noqa: PLC0415 — local to the scan section

    rows = table.query(KeyConditionExpression=Key("PK").eq(f"SRC#{source_id}")).get("Items", [])
    if not rows:
        return None
    return max(rows, key=lambda item: str(item.get("SK", "")))


def run_scan_behaviors(base: str, token: str) -> None:
    """Task 4.3: filter / system-schema exclusion / unreachable / auth failure.

    Creation runs through the native create route with the REAL secrets
    endpoint (binding resolution is part of create), then the local scan worker
    — spawned via the start script's ``scan-worker`` command, exactly as an
    operator runs it — drains the four scan jobs. Outcomes are asserted
    through GetSource and ListSourceTables, never by touching the tables the
    worker writes behind the API's back.
    """
    import boto3  # noqa: PLC0415 — local to the scan section

    scan_jobs = boto3.resource(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url=DDB_ENDPOINT,
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    ).Table("vs-onto-engine-local-source-scan-jobs")

    created: dict[str, str] = {}
    scan_bodies = {
        "filtered": _jdbc_body("vsjdbc-case-filtered", port=15432, secret_arn=GOOD_SECRET_ARN, table_filter="Claim*"),
        "unfiltered": _jdbc_body("vsjdbc-case-unfiltered", port=15432, secret_arn=GOOD_SECRET_ARN, table_filter=None),
        "unreachable": _jdbc_body(
            "vsjdbc-case-unreachable", port=19999, secret_arn=UNREACHABLE_SECRET_ARN, table_filter=None
        ),
        "bad-auth": _jdbc_body(
            "vsjdbc-case-badauth", port=15432, secret_arn=BAD_PASSWORD_SECRET_ARN, table_filter=None
        ),
    }
    for key, label in (
        ("filtered", "F1-create-filtered-202"),
        ("unfiltered", "F2-create-unfiltered-202"),
        ("unreachable", "F3-create-unreachable-202"),
        ("bad-auth", "F4-create-bad-auth-202"),
    ):
        with Case(label, f"POST .../sources ({key}) -> 202 with a sourceId and a scanJobId") as case:
            r = entry_request(base, "POST", SOURCES_PATH, token, body=scan_bodies[key])
            payload = r.json()
            passed = r.status_code == 202 and payload.get("sourceId") and payload.get("scanJobId")
            if passed:
                created[key] = str(payload["sourceId"])
            case.ok(status=r.status_code, sourceId=payload.get("sourceId")) if passed else case.fail(
                status=r.status_code, body=r.text[:300]
            )
    if len(created) < 4:
        return  # the create cases above already recorded the failure

    with Case("F5-worker-drains-jobs", "local scan worker drives all four jobs to a terminal status") as case:
        fd, log_name = tempfile.mkstemp(prefix="vsjdbc-worker-", suffix=".log")
        os.close(fd)
        worker_log = Path(log_name)
        with worker_log.open("wb") as log:
            worker = subprocess.Popen(["bash", str(SCAN_WORKER_SCRIPT), "scan-worker"], stdout=log, stderr=log)
            statuses: dict[str, str] = {}
            try:
                deadline = time.monotonic() + WORKER_TIMEOUT_SECONDS
                while time.monotonic() < deadline:
                    statuses = {}
                    for key, source_id in created.items():
                        row = _scan_job_row(scan_jobs, source_id)
                        statuses[key] = str(row.get("status", "")) if row else ""
                    if statuses and all(s in TERMINAL_JOB_STATUSES for s in statuses.values()):
                        break
                    time.sleep(2)
            finally:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
        drained = all(s in TERMINAL_JOB_STATUSES for s in statuses.values())
        case.ok(statuses=statuses) if drained else case.fail(
            statuses=statuses, log=worker_log.read_text(errors="replace")[-1500:]
        )
    if not drained:
        return

    # F6: the filtered source only recorded the tables the glob matches.
    with Case("F6-filtered-tables", "filtered source: PENDING_REVIEW, ListTables == the Claim* matches only") as case:
        get_r = entry_request(base, "GET", f"{SOURCES_PATH}/{created['filtered']}", token)
        list_r = entry_request(base, "GET", f"{SOURCES_PATH}/{created['filtered']}/tables", token)
        items = list_r.json().get("items", []) if list_r.status_code == 200 else []
        names = {str(item.get("name", "")) for item in items}
        ids = [str(item.get("tableId", "")) for item in items]
        passed = (
            get_r.status_code == 200
            and get_r.json().get("status") == "PENDING_REVIEW"
            and list_r.status_code == 200
            and names == {"Claim", "Claim_Amount"}
            and not any(i.startswith(SYSTEM_SCHEMA_PREFIXES) for i in ids)
        )
        case.ok(status=get_r.json().get("status"), names=sorted(names)) if passed else case.fail(
            getStatus=get_r.status_code, listStatus=list_r.status_code, names=sorted(names), ids=ids
        )

    # F7: the unfiltered source lists exactly the acceptance tables, and no
    # system schema (pg_catalog / information_schema) is ever recorded.
    with Case(
        "F7-system-schemas-excluded", "unfiltered source: exactly the pc_insurance tables, no system schemas"
    ) as case:
        list_r = entry_request(base, "GET", f"{SOURCES_PATH}/{created['unfiltered']}/tables", token)
        items = list_r.json().get("items", []) if list_r.status_code == 200 else []
        names = {str(item.get("name", "")) for item in items}
        ids = [str(item.get("tableId", "")) for item in items]
        passed = (
            list_r.status_code == 200
            and names == PC_INSURANCE_TABLES
            and not any(i.startswith(SYSTEM_SCHEMA_PREFIXES) for i in ids)
        )
        case.ok(names=sorted(names)) if passed else case.fail(
            listStatus=list_r.status_code, names=sorted(names), ids=ids
        )

    # F8/F9: unreachable host and wrong-password secret both mark the scan job
    # FAILED with the handler's client-safe message on the scan-job record.
    for key, label in (
        ("unreachable", "F8-unreachable-scan-failed"),
        ("bad-auth", "F9-bad-auth-scan-failed"),
    ):
        with Case(label, f"{key} source: SCAN_FAILED with a client-safe scan-job errorMessage") as case:
            get_r = entry_request(base, "GET", f"{SOURCES_PATH}/{created[key]}", token)
            row = _scan_job_row(scan_jobs, created[key]) or {}
            message = str(row.get("errorMessage", ""))
            passed = (
                get_r.status_code == 200
                and get_r.json().get("status") == "SCAN_FAILED"
                and str(row.get("status", "")) == "FAILED"
                and bool(message)
            )
            case.ok(sourceStatus=get_r.json().get("status"), jobStatus=row.get("status")) if passed else case.fail(
                getStatus=get_r.status_code, jobStatus=row.get("status"), message=message[:120]
            )

    run_review_cases(base, token, created["unfiltered"])


def _concurrent_spawn(extra: dict[str, str] | None = None) -> tuple[subprocess.Popen[Any], str]:
    """Spawn an entry while another entry may still hold the fixed compat port.

    The in-process namespace-compat listener binds ``NNI_COMPAT_PORT`` (8338),
    so a second concurrent entry moves it — together with the SSM URL pointed
    at it — to a fresh loopback port. Review state lives in ExtendDB and the
    datazone assets table, not in that listener, so this changes no observable
    data-path behavior.
    """
    compat_port = _free_port()
    compat_env = {"NNI_COMPAT_PORT": str(compat_port), "AWS_ENDPOINT_URL_SSM": f"http://127.0.0.1:{compat_port}"}
    return spawn_entry(_free_port(), cp=True, sources=True, extra_env={**SCAN_ENV, **compat_env, **(extra or {})})


def run_review_cases(base: str, token: str, source_id: str) -> None:
    """Task 5.1: detail, metadata update, review, restart, cross-namespace, domain.

    Runs against the freshly scanned unfiltered source. Every assertion goes
    through the API; the restart case spins a brand-new entry process to prove
    the review state survives an entry restart, and the isolation cases prove
    both the namespace authorization boundary (Cedar explicit deny) and the
    DataZone domain boundary (a foreign SMUS domain sees no assets).
    """
    table_id = "public.Claim"
    detail_path = f"{SOURCES_PATH}/{source_id}/tables/{table_id}"

    with Case("G1-table-detail-readable", "GET table detail -> 200, PENDING_REVIEW with columns") as case:
        r = entry_request(base, "GET", detail_path, token)
        body = r.json() if r.status_code == 200 else {}
        passed = r.status_code == 200 and body.get("reviewStatus") == "PENDING_REVIEW" and bool(body.get("columns"))
        case.ok(columns=len(body.get("columns", []))) if passed else case.fail(status=r.status_code, body=r.text[:200])

    with Case(
        "G2-metadata-update-persists", "PATCH metadata overrides the description, reviewStatus unchanged"
    ) as case:
        patch_r = entry_request(
            base,
            "PATCH",
            f"{detail_path}/metadata",
            token,
            body={"overrides": {"description": "vsjdbc-case-updated-description"}},
        )
        r = entry_request(base, "GET", detail_path, token)
        body = r.json() if r.status_code == 200 else {}
        description = (body.get("businessMetadata") or {}).get("description", "")
        passed = (
            patch_r.status_code == 200
            and body.get("reviewStatus") == "PENDING_REVIEW"
            and description == "vsjdbc-case-updated-description"
        )
        case.ok(reviewStatus=body.get("reviewStatus")) if passed else case.fail(
            patchStatus=patch_r.status_code, getStatus=r.status_code, description=description
        )

    with Case("G3-review-approved-counts", "PUT review APPROVED -> counted in tablesApproved, detail flips") as case:
        review_r = entry_request(base, "PUT", f"{detail_path}/review", token, body={"decision": "APPROVED"})
        r = entry_request(base, "GET", f"{SOURCES_PATH}/{source_id}", token)
        details = (r.json().get("databaseDetails") or {}) if r.status_code == 200 else {}
        detail = entry_request(base, "GET", detail_path, token).json()
        passed = (
            review_r.status_code == 200
            and review_r.json().get("reviewStatus") == "APPROVED"
            and int(details.get("tablesApproved") or 0) == 1
            and detail.get("reviewStatus") == "APPROVED"
        )
        case.ok(tablesApproved=details.get("tablesApproved")) if passed else case.fail(
            reviewStatus=review_r.status_code,
            tablesApproved=details.get("tablesApproved"),
            detail=detail.get("reviewStatus"),
        )

    with Case("G4-restart-reads-back", "a brand-new entry process reads the same review state") as case:
        proc, restart_base = _concurrent_spawn()
        try:
            r = entry_request(restart_base, "GET", detail_path, token)
            body = r.json() if r.status_code == 200 else {}
            description = (body.get("businessMetadata") or {}).get("description", "")
            get_r = entry_request(restart_base, "GET", f"{SOURCES_PATH}/{source_id}", token)
            details = (get_r.json().get("databaseDetails") or {}) if get_r.status_code == 200 else {}
            passed = (
                r.status_code == 200
                and body.get("reviewStatus") == "APPROVED"
                and description == "vsjdbc-case-updated-description"
                and int(details.get("tablesApproved") or 0) == 1
            )
            case.ok(reviewStatus=body.get("reviewStatus")) if passed else case.fail(
                getStatus=r.status_code, reviewStatus=body.get("reviewStatus"), description=description
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    cross_token = login(CROSS)
    with Case(
        "G5-cross-namespace-denied", "steward of another namespace: explicit-deny 403 on every table operation"
    ) as case:
        outcomes = {}
        for method, path, body in (
            ("GET", f"{SOURCES_PATH}/{source_id}/tables", None),
            ("GET", detail_path, None),
            ("PATCH", f"{detail_path}/metadata", {"overrides": {"description": "cross"}}),
            ("PUT", f"{detail_path}/review", {"decision": "APPROVED"}),
        ):
            r = entry_request(base, method, path, cross_token, body=body)
            outcomes[f"{method} {path.rsplit('/', 1)[-1]}"] = r.status_code
        passed = all(code == 403 for code in outcomes.values())
        case.ok(statuses=outcomes) if passed else case.fail(statuses=outcomes)

    with Case(
        "G6-foreign-domain-isolated", "entry with another SMUS domain sees no tables (list empty, detail 404)"
    ) as case:
        foreign_env = {"SMUS_DOMAIN_ID": "vsjdbc-foreign-domain"}
        proc, foreign_base = _concurrent_spawn(foreign_env)
        try:
            list_r = entry_request(foreign_base, "GET", f"{SOURCES_PATH}/{source_id}/tables", token)
            detail_r = entry_request(foreign_base, "GET", detail_path, token)
            passed = list_r.status_code == 200 and list_r.json().get("items") == [] and detail_r.status_code == 404
            case.ok(detailStatus=detail_r.status_code) if passed else case.fail(
                listStatus=list_r.status_code, detailStatus=detail_r.status_code, listBody=list_r.text[:200]
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    token = login(STEWARD)
    print(f"token minted for {STEWARD}", flush=True)
    for name, cp, sources in COMBOS:
        proc, base = spawn_entry(_free_port(), cp=cp, sources=sources)
        try:
            print(f"--- combo {name} (cp={cp} sources={sources}) at {base}", flush=True)
            RUNNERS[name](base, token)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    # Task 4.3: its own entry with the REAL secrets/datazone endpoints —
    # create must resolve the credential binding, and the table routes read
    # discovered tables through the datazone asset endpoint.
    proc, base = spawn_entry(_free_port(), cp=True, sources=True, extra_env=SCAN_ENV)
    try:
        print(f"--- combo scan-behaviors (cp=True sources=True) at {base}", flush=True)
        run_scan_behaviors(base, token)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    failures = sum(1 for record in RUN_RECORDS if not record.get("pass"))
    if failures:
        print(f"FAIL: {failures} case(s) failed; evidence -> {EVIDENCE}", file=sys.stderr)
        return 1
    print(f"all {len(RUN_RECORDS)} route-group cases passed; evidence -> {EVIDENCE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
