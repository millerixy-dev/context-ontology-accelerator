# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Task 3.1 verification: route-group matrix for the sources API.

Spawns ``deploy/vs-onto-engine-local/api_entry.py`` once per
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
ENTRY_SCRIPT = REPO_ROOT / "deploy" / "vs-onto-engine-local" / "api_entry.py"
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


def spawn_entry(port: int, cp: bool, sources: bool) -> tuple[subprocess.Popen[Any], str]:
    """One entry process for one combination; caller terminates it."""
    env = {**os.environ, **BASE_ENV, "API_ENTRY_HOST": "127.0.0.1", "API_ENTRY_PORT": str(port)}
    if cp:
        env.update(CP_ENV)
    if sources:
        env.update(SOURCES_ENV)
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

    failures = sum(1 for record in RUN_RECORDS if not record.get("pass"))
    if failures:
        print(f"FAIL: {failures} case(s) failed; evidence -> {EVIDENCE}", file=sys.stderr)
        return 1
    print(f"all {len(RUN_RECORDS)} route-group cases passed; evidence -> {EVIDENCE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
