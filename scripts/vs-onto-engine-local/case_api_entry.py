# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Task 1.3 acceptance cases: the ApiGatewayEventAdapter entry, end to end.

Runs against the REAL assembly started by ``vs-onto-engine-local.sh up|engine|entry``
(native authorizer + native API proxy in the entry process, native Engine on
:8001, Keycloak on :8081, ExtendDB on :18080) and mints real tokens through the
Keycloak authorization-code + S256 PKCE flow with the dedicated
``coa-ontology-entry`` client — nothing bypasses the realm configuration.

Cases (tasks.md 1.3):
  C01 unauthenticated request               -> 403 explicit deny
  C02 allowed read through OIDC+Cedar       -> 200, engine body passthrough
  C03 no-role principal                     -> 403 (Cedar deny)
  C04 cross-domain role scope               -> 403 (resource-role scope mismatch)
  C05 ARCHIVED domain mutation guard        -> 403 on POST, 200 on GET, restored
  C06 authorization dependency outage       -> 403 while ExtendDB is down, 200 after
  C07 control-plane route on this API       -> 403 Missing Authentication Token
  C08 authorizer-unmapped proxy route       -> 403 explicit deny (fail closed)
  C09 engine error passthrough              -> 404/422 bodies unchanged
  C10 clientToken replay + mismatch         -> same receipt replayed; 409 on mismatch
  C11 write receipt lost by the client      -> query confirms, retry replays
  C12 principal boundary                    -> proxy 400 guard vs engine 422 principal gate
  C13 query alias forwarding                -> camelCase params renamed, engine binds them

Evidence: ~/.coa-vs-onto-engine-local/evidence/api-cases.jsonl (one JSON line per
case, no tokens, no bearer strings).
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import boto3
import requests
from botocore.config import Config
from coa_common.idempotency import record_key

STATE_DIR = Path(os.getenv("COA_VS_ONTO_ENGINE_STATE", str(Path.home() / ".coa-vs-onto-engine-local")))
EVIDENCE = STATE_DIR / "evidence" / "api-cases.jsonl"
ENTRY = os.getenv("ENTRY_URL", "http://127.0.0.1:8337")
ENGINE = "http://127.0.0.1:8001"
KEYCLOAK = os.getenv("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
CLIENT = "coa-ontology-entry"
REDIRECT = "http://127.0.0.1:8337/callback"
PASSWORD = os.environ["COA_ONTO_LOCAL_TEST_PASSWORD"]

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
NS_C = "55555555-5555-4555-8555-555555555555"
EXTENDDB = os.getenv("VS_ONTO_ENGINE_DDB_ENDPOINT", "http://127.0.0.1:18080")
NAMESPACES_TABLE = "vs-onto-engine-local-namespaces"
FOUN_KEY = "dublin-core"
FOUN_URI = "http://purl.org/dc/terms/"

_session = requests.Session()
_session.trust_env = False


class Case:
    """One acceptance case: run, capture, append evidence."""

    def __init__(self, name: str, expect: str):
        self.name = name
        self.expect = expect
        self.observed: dict = {}
        self.passed = False

    def ok(self, **observed) -> None:
        self.passed = True
        self.observed = observed

    def fail(self, **observed) -> None:
        self.observed = observed

    def __enter__(self) -> Case:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            self.fail(error=f"{exc_type.__name__}: {exc}")
        record = {"case": self.name, "expect": self.expect, "pass": self.passed, **self.observed}
        with open(EVIDENCE, "a") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
        print(("PASS " if self.passed else "FAIL ") + self.name, flush=True)
        if not self.passed:
            print("     " + json.dumps(record, default=str)[:500], flush=True)


def entry_request(
    method: str, path: str, token: str | None = None, body: dict | None = None, headers: dict | None = None
) -> requests.Response:
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    return _session.request(method, ENTRY + path, json=body, headers=h, timeout=60)


# --- Keycloak authorization-code + S256 PKCE login (headless) ---------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def login(username: str) -> str:
    """One real code+PKCE login; returns the access token."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(16)
    session = requests.Session()
    session.trust_env = False
    auth_url = (
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/auth"
        f"?client_id={CLIENT}&response_type=code&redirect_uri={urllib.parse.quote(REDIRECT)}"
        f"&scope=openid%20email%20profile&state={state}&nonce={secrets.token_urlsafe(16)}"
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


def _job_id(payload: dict) -> str | None:
    result = payload.get("result") or {}
    return result.get("jobId") or result.get("job_id")


def send_and_abort(method: str, path: str, token: str, body: dict) -> None:
    """Send one request and close the socket before reading any response byte.

    This is the write whose receipt the caller never observes — the server side
    (entry -> proxy -> idempotency record -> engine) completes on its own.
    """
    payload = json.dumps(body).encode()
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:8337\r\n"
        f"Authorization: Bearer {token}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode() + payload
    with socket.create_connection(("127.0.0.1", 8337), timeout=5) as sock:
        sock.sendall(req)
    # no read: the receipt is lost from this client's point of view


def ddb_client() -> Any:
    return boto3.client(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url=EXTENDDB,
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
        config=Config(retries={"max_attempts": 2}),
    )


def set_namespace_status(status: str) -> None:
    client = ddb_client()
    item = client.get_item(TableName=NAMESPACES_TABLE, Key={"PK": {"S": f"NS#{NS_A}"}, "SK": {"S": "METADATA"}})["Item"]
    item["status"]["S"] = status
    item["updatedAt"]["S"] = "case-update"
    client.put_item(TableName=NAMESPACES_TABLE, Item=item)


def wait_extenddb(seconds: int = 60) -> None:
    client = ddb_client()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            client.list_tables(Limit=1)
            return
        except Exception:
            time.sleep(1)
    raise SystemExit("ExtendDB did not come back in time")


def wait_entry(seconds: int = 60) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if _session.get(ENTRY + "/ping", timeout=3).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise SystemExit("entry did not come back in time")


def main() -> int:
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    steward_token = login("onto-steward")
    cross_token = login("onto-cross")
    outsider_token = login("onto-outsider")
    print("tokens minted for onto-steward/onto-cross/onto-outsider", flush=True)

    # C01 unauthenticated -> 403 explicit deny
    with Case("C01-unauthenticated-explicit-deny", "403 with API Gateway explicit-deny body") as case:
        r = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions")
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message", "").startswith("User is not authorized")
        ) else case.fail(status=r.status_code, body=r.text[:200])

    # C02 allowed read: OIDC + Cedar + role tables all green
    with Case("C02-allowed-read", "steward GET versions on A -> 200 engine body") as case:
        r = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", steward_token)
        case.ok(status=r.status_code, contentType=r.headers.get("Content-Type"), body=r.text[:120]) if (
            r.status_code == 200
        ) else case.fail(status=r.status_code, body=r.text[:300])

    # C03 no-role principal: authenticated but no grant -> Cedar deny
    with Case("C03-unauthorized-principal-deny", "outsider GET versions on A -> 403 explicit deny") as case:
        r = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", outsider_token)
        case.ok(status=r.status_code) if r.status_code == 403 else case.fail(status=r.status_code, body=r.text[:200])

    # C04 cross-domain: cross holds data-steward ONLY on B; steward ONLY on A/C.
    # Both directions of cross-namespace access are denied (task 1.4).
    with Case("C04-cross-domain-deny", "cross->A 403; cross->B 200; steward->B 403 (both directions)") as case:
        denied = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", cross_token)
        allowed = entry_request("GET", f"/namespaces/{NS_B}/ontology/versions", cross_token)
        reverse = entry_request("GET", f"/namespaces/{NS_B}/ontology/versions", steward_token)
        case.ok(crossToA=denied.status_code, crossToB=allowed.status_code, stewardToB=reverse.status_code) if (
            denied.status_code == 403 and allowed.status_code == 200 and reverse.status_code == 403
        ) else case.fail(crossToA=denied.status_code, crossToB=allowed.status_code, stewardToB=reverse.status_code)

    # C04b namespace id tampering: native event ordering is authorizer FIRST
    # (REQUEST authorizer before integration), so a malformed namespaceId is a
    # Cedar deny on the unmapped resource id — the proxy's 400 UUID guard only
    # fires for principals Cedar allows on it.
    with Case(
        "C04b-malformed-namespace-id", "GET /namespaces/not-a-uuid/... -> 403 Cedar deny (authorizer first)"
    ) as case:
        r = entry_request("GET", "/namespaces/not-a-uuid/ontology/versions", steward_token)
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message", "").startswith("User is not authorized")
        ) else case.fail(status=r.status_code, body=r.text[:200])

    # C05 ARCHIVED domain: mutation denied, read still allowed; then restore
    with Case("C05-archived-domain-guard", "A=ARCHIVED: POST load -> 403, GET versions -> 200, restore ACTIVE") as case:
        set_namespace_status("ARCHIVED")
        try:
            denied = entry_request(
                "POST", f"/namespaces/{NS_A}/ontology/foundational/{FOUN_KEY}/load", steward_token, body={}
            )
            allowed = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", steward_token)
            case.ok(deniedStatus=denied.status_code, allowedStatus=allowed.status_code) if (
                denied.status_code == 403 and allowed.status_code == 200
            ) else case.fail(deniedStatus=denied.status_code, allowedStatus=allowed.status_code)
        finally:
            set_namespace_status("ACTIVE")

    # C06 authorization dependency outage: role tables unreachable -> fail closed
    with Case("C06-role-table-outage-fails-closed", "ExtendDB down -> 403; recovered -> 200") as case:
        subprocess.run(["docker", "stop", "vs-console01-extenddb"], check=True, capture_output=True)
        try:
            outage = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", steward_token)
        finally:
            subprocess.run(["docker", "start", "vs-console01-extenddb"], check=True, capture_output=True)
        wait_extenddb()
        # The in-process role cache (TTL 60s) may still hold the steward; wait
        # it out so the recovery observation is a fresh resolution.
        time.sleep(61)
        recovered = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", steward_token)
        case.ok(outageStatus=outage.status_code, recoveredStatus=recovered.status_code) if (
            outage.status_code == 403 and recovered.status_code == 200
        ) else case.fail(outageStatus=outage.status_code, recoveredStatus=recovered.status_code)

    # C07 a control-plane API route is not served by this API
    with Case("C07-control-plane-route-unmapped", "GET /roles -> 403 Missing Authentication Token") as case:
        r = entry_request("GET", "/roles", steward_token)
        body = r.json()
        case.ok(status=r.status_code, body=body) if (
            r.status_code == 403 and body.get("message") == "Missing Authentication Token"
        ) else case.fail(status=r.status_code, body=r.text[:200])

    # C08 proxy route the authorizer does not map -> fail-closed denyAll
    with Case("C08-authorizer-unmapped-proxy-route", "GET embeddings -> 403 explicit deny") as case:
        r = entry_request("GET", f"/namespaces/{NS_C}/embeddings", steward_token)
        body = r.json()
        case.ok(status=r.status_code) if (
            r.status_code == 403 and body.get("message", "").startswith("User is not authorized")
        ) else case.fail(status=r.status_code, body=r.text[:200])

    # C09 engine error passthrough: bodies unchanged, status preserved
    # (version ids are integers in the Smithy contract; a non-integer reaches
    # FastAPI's validator as 422, an unknown integer is the engine's 404)
    with Case("C09-engine-error-passthrough", "unknown version -> engine 404; unknown key -> engine 404") as case:
        r404 = entry_request("GET", f"/namespaces/{NS_C}/ontology/versions/999", steward_token)
        r404b = entry_request(
            "POST", f"/namespaces/{NS_C}/ontology/foundational/no-such-key/load", steward_token, body={}
        )
        case.ok(status1=r404.status_code, body1=r404.text[:120], status2=r404b.status_code, body2=r404b.text[:120]) if (
            r404.status_code == 404 and r404b.status_code == 404
        ) else case.fail(status1=r404.status_code, status2=r404b.status_code)

    # C10 clientToken idempotency: replay returns the same receipt; a body
    # mismatch under the same token is a 409.
    with Case(
        "C10-clientToken-replay-and-mismatch", "same token+body -> same jobId; same token new body -> 409"
    ) as case:
        tok = secrets.token_urlsafe(12)
        first = entry_request(
            "POST",
            f"/namespaces/{NS_C}/ontology/foundational/{FOUN_KEY}/load",
            steward_token,
            body={"clientToken": tok},
        )
        replay = entry_request(
            "POST",
            f"/namespaces/{NS_C}/ontology/foundational/{FOUN_KEY}/load",
            steward_token,
            body={"clientToken": tok},
        )
        mismatch = entry_request(
            "POST",
            f"/namespaces/{NS_C}/ontology/foundational/{FOUN_KEY}/load",
            steward_token,
            body={"clientToken": tok, "extra": 1},
        )
        first_job = _job_id(first.json())
        replay_job = _job_id(replay.json())
        case.ok(
            firstStatus=first.status_code,
            replayStatus=replay.status_code,
            mismatchStatus=mismatch.status_code,
            replayed=first_job == replay_job,
            firstJob=first_job,
        ) if (
            first.status_code == 202
            and replay.status_code == 202
            and first_job == replay_job
            and mismatch.status_code == 409
        ) else case.fail(
            firstStatus=first.status_code, replayStatus=replay.status_code, mismatchStatus=mismatch.status_code
        )

    # C11 write whose receipt the client never saw: query confirms, retry replays
    with Case(
        "C11-ambiguous-write-query-and-retry", "aborted write -> poll job readable; retry replays same receipt"
    ) as case:
        tok = secrets.token_urlsafe(12)
        t0 = int(time.time()) - 1
        send_and_abort(
            "POST", f"/namespaces/{NS_C}/ontology/foundational/{FOUN_KEY}/load", steward_token, {"clientToken": tok}
        )
        time.sleep(2)  # let the entry finish claim+forward+complete server-side
        t1 = int(time.time())
        retry = entry_request(
            "POST",
            f"/namespaces/{NS_C}/ontology/foundational/{FOUN_KEY}/load",
            steward_token,
            body={"clientToken": tok},
        )
        retry_job = _job_id(retry.json())
        # native query-after path: poll the ingest job the receipt names
        poll = entry_request(
            "GET",
            f"/namespaces/{NS_C}/ontologies/{urllib.parse.quote(FOUN_URI, safe='')}/ingest-status/{retry_job}",
            steward_token,
        )
        # idempotency record: COMPLETED, and its created_at predates the retry
        # (the retry replayed the ABORTED attempt's write, it did not re-create)
        key = record_key(
            operation="LoadFoundationalOntology", principal="onto-steward@example.com", scope=NS_C, token=tok
        )
        record = ddb_client().get_item(TableName="vs-onto-engine-local-idempotency", Key={"PK": {"S": key}}).get("Item")
        completed = record is not None and record.get("status", {}).get("S") == "COMPLETED"
        body_match = record is not None and record.get("body", {}).get("S", "").find(retry_job) >= 0
        created_at = int(record.get("created_at", {}).get("N", "0")) if record else 0
        time_ok = t0 <= created_at < t1
        replayed = completed and body_match and time_ok
        poll_body = poll.json() if poll.status_code == 200 else {}
        polled = poll_body.get("status") or (poll_body.get("result") or {}).get("status") or ""
        case.ok(
            retryStatus=retry.status_code,
            jobStatus=poll.status_code,
            polledState=polled,
            idempotencyRecord=replayed,
            jobId=retry_job,
        ) if (
            retry.status_code == 202
            and retry_job
            and poll.status_code == 200
            and str(polled).lower() in ("completed", "failed", "embeddings_sync", "running", "pending")
            and replayed
        ) else case.fail(
            retryStatus=retry.status_code,
            pollStatus=poll.status_code,
            pollBody=poll.text[:200],
            record=json.dumps(record or {}, default=str)[:300],
            checks={
                "completed": completed,
                "bodyMatch": body_match,
                "timeOk": time_ok,
                "t0": t0,
                "t1": t1,
                "createdAt": created_at,
            },
        )

    # C12 principal boundary: the proxy's pre-forward guard vs the engine's
    # principal gate (only reachable on the trusted network).
    with Case(
        "C12-principal-boundary", "unnamed DELETE via entry -> 400 proxy guard; direct engine WITH header -> 422"
    ) as case:
        via_entry = entry_request("DELETE", f"/namespaces/{NS_C}/ontologies", steward_token)
        direct = _session.request(
            "DELETE",
            f"{ENGINE}/ontologies?namespace={NS_C}",
            headers={"X-Coa-Principal": "onto-steward@example.com"},
            timeout=30,
        )
        case.ok(
            entryStatus=via_entry.status_code,
            entryBody=via_entry.json().get("message"),
            engineStatus=direct.status_code,
        ) if (
            via_entry.status_code == 400
            and "name the ontology to delete" in via_entry.json().get("message", "")
            and direct.status_code == 422
        ) else case.fail(
            entryStatus=via_entry.status_code, engineStatus=direct.status_code, engineBody=direct.text[:200]
        )

    # C13 camelCase query aliases: the proxy renames them, the engine binds them
    # (/schema is the canonical DescribeSchema route; the legacy /graph/schema
    # alias is authorizer-unmapped and denied in C08-style fail-closed fashion)
    with Case(
        "C13-query-alias-forwarding", "schema?maxResults=5&includeProperties=false -> 200 bounded schema"
    ) as case:
        r = entry_request("GET", f"/namespaces/{NS_C}/schema?maxResults=5&includeProperties=false", steward_token)
        body = r.json() if r.status_code == 200 else {}
        classes = body.get("classes") or []
        case.ok(status=r.status_code, classCount=len(classes)) if (
            r.status_code == 200 and isinstance(classes, list)
        ) else case.fail(status=r.status_code, body=r.text[:200])

    with open(EVIDENCE) as f:
        failures = sum(1 for line in f if json.loads(line).get("pass") is False)
    print(f"done: evidence in {EVIDENCE}; failures={failures}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
