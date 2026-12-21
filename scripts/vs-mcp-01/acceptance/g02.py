# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G02 acceptance driver: dead credentials on one connection after success.

After a successful authorized read on one keep-alive connection, the same
connection submits eight dead credentials in sequence:

1. missing Authorization header;
2. duplicated Authorization headers;
3. an actually expired access token (Keycloak ``accessTokenLifespan`` briefly
   set to 1s by the admin API, restored afterwards);
4. a token from an untrusted issuer (locally signed injection; source noted);
5. a validly signed token for the wrong audience (real ``coa-local-web`` token);
6. a token whose signature does not verify (real access token, signature
   tampered);
7. an ID Token presented as a Bearer credential;
8. validly signed web-client credentials whose ``azp`` is not permitted on the
   MCP route (the web client temporarily receives the API audience mapper,
   removed after the run).

Every dead credential must return HTTP 401 with the Bearer challenge and
``AUTHENTICATION_REQUIRED``, must not inherit the previous identity, must not
produce any binding read or any Fuseki request, and the final valid token must
restore normal access on the same connection.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-02/acceptance"))

from login_user import login_as  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
AUDIT = OUT / "audit.jsonl"
MCP = "http://127.0.0.1:8901/mcp"
FUSEKI_CONTAINER = "vs-auth01-g5-fuseki-online"
RETAIL = "11111111-1111-4111-8111-111111111111"
BASE = "http://127.0.0.1:8081"
REALM = "coa-local-test"
ADMIN_PASSWORD = __import__("os").environ["COA_VSAUTH02_ADMIN_PASSWORD"]
TEST_PASSWORD = __import__("os").environ["COA_VSAUTH02_TEST_PASSWORD"]
INJECTION_NOTE = "locally-signed injection (self-generated RSA key, real issuer/kid headers)"


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def audit_lines() -> int:
    return len(AUDIT.read_text(encoding="utf-8").splitlines())


def fuseki_post_count() -> int:
    output = subprocess.run(["docker", "logs", FUSEKI_CONTAINER], capture_output=True, text=True, check=False)
    return sum(
        1 for line in (output.stdout + output.stderr).splitlines() if "POST http://127.0.0.1:13033/coa/query" in line
    )


def admin_token() -> str:
    response = httpx.post(
        f"{BASE}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": ADMIN_PASSWORD},
        timeout=10,
    )
    return str(response.json()["access_token"])


def admin_json(method: str, path: str, payload: Any | None = None) -> Any:
    headers = {"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"}
    response = httpx.request(method, f"{BASE}/admin/realms/{path}", headers=headers, json=payload, timeout=10)
    response.raise_for_status()
    return response.json() if response.content else None


def set_lifespan(seconds: int) -> None:
    admin_json("PUT", REALM, {"accessTokenLifespan": seconds})


def add_web_audience_mapper() -> str:
    """Give the web client the API audience so its azp becomes the sole defect."""
    client = [c for c in admin_json("GET", f"{REALM}/clients") if c["clientId"] == "coa-local-web"][0]
    mapper = {
        "name": "g02-audience-injection",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {"included.client.audience": "coa-local-api", "access.token.with.idtoken": "false"},
    }
    created = httpx.post(
        f"{BASE}/admin/realms/{REALM}/clients/{client['id']}/protocol-mappers/models",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json=mapper,
        timeout=10,
    )
    created.raise_for_status()
    return str(client["id"])


def remove_web_audience_mapper(client_id: str) -> None:
    mappers = admin_json("GET", f"{REALM}/clients/{client_id}/protocol-mappers/models")
    for mapper in mappers:
        if mapper.get("name") == "g02-audience-injection":
            admin_json("DELETE", f"{REALM}/clients/{client_id}/protocol-mappers/models/{mapper['id']}")
            return


def tampered_signature(token: str) -> str:
    """Flip the last character of the signature segment; claims stay intact."""
    return token[:-2] + ("A" if token[-2] != "A" else "B")


def self_signed_wrong_issuer() -> str:
    """Sign a token with a local key but present the real issuer and kid."""
    jwks = httpx.get(f"{BASE}/realms/{REALM}/protocol/openid-connect/certs", timeout=10).json()
    kid = jwks["keys"][0]["kid"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    claims = {
        "iss": f"{BASE}/realms/ghost-realm",
        "sub": "ghost-subject",
        "aud": "coa-local-api",
        "azp": "coa-local-mcp",
        "exp": now + 300,
        "coa_token_use": "access",
    }
    return str(jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid}))


def dead_credentials(valid_token: str, id_token: str) -> list[tuple[str, Any]]:
    """The eight dead credentials with their expected rejection detail prefix."""
    return [
        ("missing-header", None),
        ("duplicate-headers", [("Authorization", f"Bearer {valid_token}"), ("Authorization", f"Bearer {valid_token}")]),
        ("expired-token", None),  # filled after the lifespan trick
        ("wrong-issuer", self_signed_wrong_issuer()),
        ("wrong-audience", login_as("alice", TEST_PASSWORD, client="coa-local-web").access_token),
        ("tampered-signature", tampered_signature(valid_token)),
        ("id-token-as-bearer", id_token),
        ("web-credentials-azp", None),  # filled after the audience mapper trick
    ]


def main() -> None:
    log("logging in alice (real form login)")
    tokens = login_as("alice", TEST_PASSWORD)
    audit_offset = audit_lines()
    fuseki_before = fuseki_post_count()

    client = httpx.Client(timeout=15)
    headers_ok = {"Authorization": f"Bearer {tokens.access_token}", "Accept": "application/json, text/event-stream"}

    log("phase 1: one successful read on the connection")
    response = client.post(
        MCP,
        headers=headers_ok,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}},
        },
    )
    assert response.status_code == 200 and response.json()["result"]["isError"] is False, response.text[:300]
    success_correlation = response.headers.get("x-coa-correlation-id", "")
    log(f"success correlation={success_correlation[:8]}")

    # Build the two credentials that need extra IdP configuration.
    log("phase 2: brief 1s token lifespan for a real expired token")
    set_lifespan(1)
    try:
        expired = login_as("alice", TEST_PASSWORD).access_token
        time.sleep(2.5)
    finally:
        set_lifespan(300)

    log("phase 3: audience mapper injection for the web-credentials case")
    web_client_id = add_web_audience_mapper()
    try:
        web_azp_token = login_as("alice", TEST_PASSWORD, client="coa-local-web").access_token
    finally:
        remove_web_audience_mapper(web_client_id)

    cases = dead_credentials(tokens.access_token, tokens.id_token)
    cases[2] = ("expired-token", expired)
    cases[7] = ("web-credentials-azp", web_azp_token)

    log("phase 4: eight dead credentials on the same connection")
    sources = {
        "missing-header": "no credential presented",
        "duplicate-headers": "two Authorization headers on one request",
        "expired-token": "real keycloak issuance, admin-set 1s lifespan",
        "wrong-issuer": INJECTION_NOTE,
        "wrong-audience": "real keycloak issuance (web client, no API audience mapper)",
        "tampered-signature": "tampered valid token (signature segment flipped)",
        "id-token-as-bearer": "real keycloak issuance (ID token replayed as Bearer)",
        "web-credentials-azp": "real keycloak issuance (temporary API audience mapper, removed after run)",
    }
    results: list[dict[str, Any]] = []
    for name, credential in cases:
        source = sources[name]
        if name == "missing-header":
            headers: list[tuple[str, str]] = [("Accept", "application/json, text/event-stream")]
        elif name == "duplicate-headers":
            headers = [("Accept", "application/json, text/event-stream"), *credential]
        else:
            headers = [("Authorization", f"Bearer {credential}"), ("Accept", "application/json, text/event-stream")]
        response = client.post(
            MCP,
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 50,
                "method": "tools/call",
                "params": {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}},
            },
        )
        body = response.json()
        correlation = response.headers.get("x-coa-correlation-id", "")
        entry = {
            "case": name,
            "http_status": response.status_code,
            "www_authenticate": response.headers.get("www-authenticate", ""),
            "code": body.get("code"),
            "correlation_id": correlation,
            "source": source,
        }
        assert response.status_code == 401, entry
        assert entry["www_authenticate"] == "Bearer", entry
        assert entry["code"] == "AUTHENTICATION_REQUIRED", entry
        assert correlation and correlation != success_correlation, entry  # no identity inheritance
        results.append(entry)

    log("phase 5: valid credentials restore access on the same connection")
    response = client.post(
        MCP,
        headers=headers_ok,
        json={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "describe_schema", "arguments": {"namespaceId": RETAIL}},
        },
    )
    assert response.status_code == 200 and response.json()["result"]["isError"] is False, response.text[:300]

    # Evidence: every dead credential maps to one authentication-failed audit
    # record; Fuseki saw exactly two posts (phase 1 + phase 5); no graph read
    # happened for any dead credential.
    new_audit = [json.loads(line) for line in AUDIT.read_text(encoding="utf-8").splitlines()[audit_offset:]]
    by_correlation: dict[str, list[dict[str, Any]]] = {}
    for record in new_audit:
        by_correlation.setdefault(record["correlation_id"], []).append(record)
    for entry in results:
        records = by_correlation.get(entry["correlation_id"], [])
        assert len(records) == 1, (entry, records)
        assert records[0]["reject_layer"] == "authentication-failed", (entry, records[0])
        assert records[0]["principal_alias"] == "" and records[0]["namespace_id"] == "", (entry, records[0])
    fuseki_delta = fuseki_post_count() - fuseki_before
    assert fuseki_delta == 2, f"expected exactly 2 Fuseki posts (success+restore), saw {fuseki_delta}"

    summary = {
        "g": "G02",
        "cases": results,
        "restore_ok": True,
        "fuseki_posts": fuseki_delta,
        "audit_correlations_matched": len(results),
    }
    (OUT / "g02-evidence.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in results) + "\n", encoding="utf-8"
    )
    (OUT / "g02-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"G02 PASS: 8 dead credentials rejected 401 with zero reads; restore OK; Fuseki posts={fuseki_delta}")
    log(f"evidence: {OUT / 'g02-evidence.jsonl'}")


if __name__ == "__main__":
    main()
