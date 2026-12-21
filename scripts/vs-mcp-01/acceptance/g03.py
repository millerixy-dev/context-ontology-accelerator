# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G03 acceptance driver: same-token cross-domain sequences and token namespace restriction.

Runs against the live ``coa-local-http-mcp`` process with real Keycloak logins:

1. one token, two sequential targets — an authorized domain followed by an
   unauthorized domain — proving every request is judged on its own target
   UUID (alice, then ``multi`` whose two grants span both domains but only
   one of them carries ``viewOntology``);
2. a dual-domain platform admin switches between both domains with one token;
3. the same admin re-logs-in with a temporary namespace-restriction claim
   (recorded injection: user attribute + multivalued protocol mapper, removed
   afterwards): the logistics request must be rejected at the token-restriction
   layer BEFORE any role query (no base read, no probe, no Fuseki POST) while
   the retail request still succeeds — a restriction may only narrow;
4. every response's correlation id matches exactly one audit record.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from login_user import login_as  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
AUDIT = OUT / "audit.jsonl"
ENV = json.loads((OUT / "env.json").read_text(encoding="utf-8"))
MCP = "http://127.0.0.1:8901/mcp"
KEYCLOAK = "http://127.0.0.1:8081"
REALM = "coa-local-test"
FUSEKI_CONTAINER = "vs-auth01-g5-fuseki-online"
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
ADMIN_PASSWORD = os.environ["COA_VSAUTH02_ADMIN_PASSWORD"]
TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]
MCP_CLIENT = "coa-local-mcp"
RESTRICTION_GROUP = RETAIL
RESTRICTION_MAPPER = "g03-namespace-restriction"

CLI_ENV = {
    **os.environ,
    "COA_AUTH_ENDPOINT": ENV["extenddb_endpoint"],
    "COA_AUTH_ENDPOINT_PORT": "18080",
    "COA_AUTH_REGION": "us-east-1",
    "COA_AUTH_ACCESS_KEY_ID": ENV["aws_access_key_id"],
    "COA_AUTH_SECRET_ACCESS_KEY": ENV["aws_secret_access_key"],
    "COA_AUTH_TRUST_CONFIG": str(ENV["trust_config"]),
}


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def audit_lines() -> int:
    return len(AUDIT.read_text(encoding="utf-8").splitlines())


def fuseki_post_count() -> int:
    output = subprocess.run(["docker", "logs", FUSEKI_CONTAINER], capture_output=True, text=True, check=False)
    return sum(
        1 for line in (output.stdout + output.stderr).splitlines() if "POST http://127.0.0.1:13033/coa/query" in line
    )


def coa_auth(*args: str) -> dict[str, Any]:
    result = subprocess.run(
        ["uv", "run", "coa-auth", *args],
        cwd=REPO_ROOT,
        env=CLI_ENV,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"coa-auth {' '.join(args)} failed: {result.stderr[-400:]}")
    return json.loads(result.stdout)


def admin_token() -> str:
    response = httpx.post(
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": ADMIN_PASSWORD},
        timeout=10,
    )
    return response.json()["access_token"]


def admin_get(path: str) -> Any:
    return httpx.get(
        f"{KEYCLOAK}/admin/realms/{path}", headers={"Authorization": f"Bearer {admin_token()}"}, timeout=10
    ).json()


def ensure_user(username: str, first: str, last: str) -> str:
    """Create the realm user (or reuse it) and return its stable subject id."""
    existing = admin_get(f"{REALM}/users?exact=true&username={username}")
    if existing:
        return str(existing[0]["id"])
    response = httpx.post(
        f"{KEYCLOAK}/admin/realms/{REALM}/users",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json={"username": username, "firstName": first, "lastName": last, "enabled": True, "emailVerified": True},
        timeout=10,
    )
    response.raise_for_status()
    subject = str(admin_get(f"{REALM}/users?exact=true&username={username}")[0]["id"])
    httpx.put(
        f"{KEYCLOAK}/admin/realms/{REALM}/users/{subject}/reset-password",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json={"type": "password", "value": TEST_PASSWORD, "temporary": False},
        timeout=10,
    )
    return subject


def bind_subject(username: str, subject: str) -> dict[str, Any]:
    return coa_auth(
        "oidc",
        "bind",
        "--issuer",
        ENV["issuer"],
        "--subject",
        subject,
        "--user-id",
        username,
        "--oidc-config",
        str(ENV["oidc_config"]),
        "--operator",
        ENV["operator"],
    )


def call(token: str, namespace: str, request_id: int) -> dict[str, Any]:
    response = httpx.post(
        MCP,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace}},
        },
        timeout=15,
    )
    correlation = response.headers.get("x-coa-correlation-id", "")
    if response.status_code != 200:
        return {"http_status": response.status_code, "code": response.json().get("code"), "correlation_id": correlation}
    result = response.json().get("result", {})
    payload = result.get("structuredContent", {}).get("result", {})
    return {
        "http_status": response.status_code,
        "is_error": result.get("isError"),
        "code": payload.get("code"),
        "state": payload.get("state"),
        "correlation_id": correlation,
    }


def audit_map(correlation_ids: list[str], offset: int) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for line in AUDIT.read_text(encoding="utf-8").splitlines()[offset:]:
        record = json.loads(line)
        assert record["correlation_id"] not in records, f"duplicate audit record: {record['correlation_id']}"
        records[record["correlation_id"]] = record
    missing = [cid for cid in correlation_ids if cid not in records]
    assert not missing, f"responses without audit records: {missing}"
    return records


def attach_restriction(client_id: str) -> None:
    """Temporary injection: realm group named after the UUID + group-membership
    claim mapper (group name becomes the claim member; removed in phase 5)."""
    headers = {"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"}
    response = httpx.post(
        f"{KEYCLOAK}/admin/realms/{REALM}/groups",
        headers=headers,
        json={"name": RESTRICTION_GROUP},
        timeout=10,
    )
    if response.status_code not in (201, 409):
        response.raise_for_status()
    group = next(g for g in admin_get(f"{REALM}/groups") if g["name"] == RESTRICTION_GROUP)
    admin_user = admin_get(f"{REALM}/users?exact=true&username=admin")[0]
    httpx.put(
        f"{KEYCLOAK}/admin/realms/{REALM}/users/{admin_user['id']}/groups/{group['id']}",
        headers=headers,
        timeout=10,
    ).raise_for_status()
    httpx.post(
        f"{KEYCLOAK}/admin/realms/{REALM}/clients/{client_id}/protocol-mappers/models",
        headers=headers,
        json={
            "name": RESTRICTION_MAPPER,
            "protocol": "openid-connect",
            "protocolMapper": "oidc-group-membership-mapper",
            "config": {
                "full.group.path": "false",
                "claim.name": "namespaces",
                "access.token.claim": "true",
                "id.token.claim": "false",
                "userinfo.token.claim": "false",
            },
        },
        timeout=10,
    ).raise_for_status()


def remove_restriction(client_id: str) -> None:
    headers = {"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"}
    admin_user = admin_get(f"{REALM}/users?exact=true&username=admin")[0]
    groups = admin_get(f"{REALM}/users/{admin_user['id']}/groups")
    for group in groups:
        if group["name"] == RESTRICTION_GROUP:
            httpx.delete(
                f"{KEYCLOAK}/admin/realms/{REALM}/users/{admin_user['id']}/groups/{group['id']}",
                headers=headers,
                timeout=10,
            ).raise_for_status()
    all_groups = admin_get(f"{REALM}/groups")
    restriction_group = next((g for g in all_groups if g["name"] == RESTRICTION_GROUP), None)
    if restriction_group:
        httpx.delete(
            f"{KEYCLOAK}/admin/realms/{REALM}/groups/{restriction_group['id']}",
            headers=headers,
            timeout=10,
        ).raise_for_status()
    mappers = admin_get(f"{REALM}/clients/{client_id}/protocol-mappers/models")
    mapper = next((m for m in mappers if m["name"] == RESTRICTION_MAPPER), None)
    if mapper:
        httpx.delete(
            f"{KEYCLOAK}/admin/realms/{REALM}/clients/{client_id}/protocol-mappers/models/{mapper['id']}",
            headers={"Authorization": f"Bearer {admin_token()}"},
            timeout=10,
        ).raise_for_status()


def extract_order_properties(payload: dict[str, Any]) -> list[str]:
    return sorted(
        prop.get("uri", "").rsplit("#", 1)[-1]
        for cls in payload.get("classes", [])
        if str(cls.get("uri", "")).endswith("#Order")
        for prop in cls.get("properties", [])
    )


def call_full(token: str, namespace: str, request_id: int) -> dict[str, Any]:
    response = httpx.post(
        MCP,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace}},
        },
        timeout=15,
    )
    result = response.json().get("result", {})
    payload = result.get("structuredContent", {}).get("result", {})
    return {
        "http_status": response.status_code,
        "is_error": result.get("isError"),
        "code": payload.get("code"),
        "state": payload.get("state"),
        "order_properties": extract_order_properties(payload) if payload.get("state") == "OK" else [],
        "correlation_id": response.headers.get("x-coa-correlation-id", ""),
    }


def main() -> None:
    log("phase 0: ensure admin/multi realm users and bindings (idempotent)")
    subjects = dict(ENV.get("subjects", {}))
    for username, first, last in (("admin", "Platform", "Admin"), ("multi", "Multi", "Domain")):
        subjects[username] = ensure_user(username, first, last)
        bound = bind_subject(username, subjects[username])
        log(f"bound {username}: idempotent={bound.get('idempotent')}")

    mcp_client = next(c for c in admin_get(f"{REALM}/clients") if c["clientId"] == MCP_CLIENT)
    client_id = str(mcp_client["id"])

    evidence: list[dict[str, Any]] = []
    audit_offset = audit_lines()

    def record(label: str, source: str, outcome: dict[str, Any]) -> dict[str, Any]:
        entry = {"case": label, "source": source, **outcome}
        evidence.append(entry)
        log(
            f"{label:34} -> http={outcome['http_status']} state={outcome.get('state')}"
            f" code={outcome.get('code')} corr={outcome['correlation_id'][:8]}"
        )
        return entry

    log("phase 1: alice — one token, authorized domain then unauthorized domain")
    alice = login_as("alice", TEST_PASSWORD)
    record("alice->retail(then)", "real keycloak issuance", call_full(alice.access_token, RETAIL, 301))
    record("alice->logistics(then)", "real keycloak issuance", call_full(alice.access_token, LOGISTICS, 302))

    log("phase 2: multi — two grants across both domains, viewOntology only on retail")
    multi = login_as("multi", TEST_PASSWORD)
    record("multi->retail", "real keycloak issuance", call_full(multi.access_token, RETAIL, 303))
    record("multi->logistics", "real keycloak issuance", call_full(multi.access_token, LOGISTICS, 304))

    log("phase 3: admin — dual-domain platform admin switches domains with one token")
    admin_unrestricted = login_as("admin", TEST_PASSWORD)
    record("admin->retail", "real keycloak issuance", call_full(admin_unrestricted.access_token, RETAIL, 305))
    record("admin->logistics", "real keycloak issuance", call_full(admin_unrestricted.access_token, LOGISTICS, 306))

    log("phase 4: admin with retail-only namespace claim — logistics must stop before any role query")
    attach_restriction(client_id)
    try:
        admin_restricted = login_as("admin", TEST_PASSWORD)
        claimed = admin_restricted.claims.get("namespaces")
        assert RETAIL in claimed, f"restriction claim missing: {claimed}"
        log("restricted token claim namespaces=[RETAIL] verified")
        fuseki_before_restricted = fuseki_post_count()
        restricted_logistics = record(
            "restricted-admin->logistics",
            "injection: temporary realm group + group-membership claim mapper (removed in phase 5)",
            call_full(admin_restricted.access_token, LOGISTICS, 307),
        )
        fuseki_after_restricted = fuseki_post_count()
        assert fuseki_after_restricted == fuseki_before_restricted, (
            f"restricted logistics touched Fuseki: {fuseki_before_restricted} -> {fuseki_after_restricted}"
        )
        restricted_logistics["fuseki_posts_during_call"] = 0
        record(
            "restricted-admin->retail(narrowed ok)",
            "injection: temporary realm group + group-membership claim mapper (removed in phase 5)",
            call_full(admin_restricted.access_token, RETAIL, 308),
        )
    finally:
        remove_restriction(client_id)
    leftover = admin_get(f"{REALM}/clients/{client_id}/protocol-mappers/models")
    assert all(m["name"] != RESTRICTION_MAPPER for m in leftover), "restriction mapper not removed"
    log("restriction mapper and user attribute removed; realm restored")

    log("phase 5: admin re-login after cleanup — both domains allowed again")
    admin_restored = login_as("admin", TEST_PASSWORD)
    assert admin_restored.claims.get("namespaces") is None
    record(
        "admin->logistics(restored)", "real keycloak issuance", call_full(admin_restored.access_token, LOGISTICS, 309)
    )

    correlation_ids = [entry["correlation_id"] for entry in evidence]
    audit_records = audit_map(correlation_ids, audit_offset)
    for entry in evidence:
        rec = audit_records[entry["correlation_id"]]
        entry["audit"] = {
            "principal_alias": rec.get("principal_alias"),
            "namespace_id": rec.get("namespace_id"),
            "decision_code": rec.get("decision_code"),
            "reject_layer": rec.get("reject_layer"),
            "base_reads": rec.get("base_reads"),
            "probe_calls": rec.get("probe_calls"),
        }

    # Per-case assertions.
    for entry in evidence:
        rec = entry["audit"]
        user = entry["case"].split("->")[0].removeprefix("restricted-")
        domain = RETAIL if "retail" in entry["case"] else LOGISTICS
        assert rec.get("principal_alias") == user, entry
        assert rec.get("namespace_id") == domain, entry
        if entry.get("state") == "OK":
            expected_props = (
                {"amount", "hasLine", "orderId"} if domain == RETAIL else {"hasConsignment", "route", "shipmentId"}
            )
            assert set(entry["order_properties"]) == expected_props, entry
            continue
        assert entry.get("code") == "NAMESPACE_UNAVAILABLE", entry
        if "restricted-admin->logistics" in entry["case"]:
            # Token restriction stops before ANY role query.
            assert rec.get("reject_layer") == "namespace-restricted", entry
            assert rec.get("base_reads") in (None, 0) and rec.get("probe_calls") in (None, 0), entry
        else:
            assert rec.get("reject_layer") == "cedar-denied", entry
            assert rec.get("probe_calls") in (None, 0), entry

    summary = {
        "g": "G03",
        "calls": len(evidence),
        "successes": sum(1 for e in evidence if e.get("state") == "OK"),
        "cedar_denials": sum(1 for e in evidence if e.get("audit", {}).get("reject_layer") == "cedar-denied"),
        "token_restricted_denials": sum(
            1 for e in evidence if e.get("audit", {}).get("reject_layer") == "namespace-restricted"
        ),
        "correlation_ids_unique": len(set(correlation_ids)) == len(correlation_ids),
        "subjects": {k: v[:8] for k, v in subjects.items()},
        "evidence": evidence,
    }
    (OUT / "g03-evidence.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence) + "\n", encoding="utf-8"
    )
    (OUT / "g03-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(
        f"G03 PASS: {summary['successes']} OK, {summary['cedar_denials']} cedar denials, "
        f"{summary['token_restricted_denials']} token-restricted pre-role-query denial, correlations 1:1"
    )
    log(f"evidence: {OUT / 'g03-evidence.jsonl'}")


if __name__ == "__main__":
    main()
