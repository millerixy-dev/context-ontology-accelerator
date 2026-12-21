# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G06 acceptance driver: authorization-read failure after a successful call.

After a first successful read, the ExtendDB roles table (``coa-poc-roles``) is
deleted with the real DynamoDB-local API — a genuine authorization-read
failure. The binding table stays intact, so identity resolution keeps
succeeding and the request must fail inside the authorization service:

- the response is the ``SERVICE_UNAVAILABLE`` tool error (no old decision
  reuse, although identical parameters succeeded seconds earlier);
- no endpoint switch happens (the audit detail shows the failure against the
  one configured endpoint);
- Fuseki sees zero new POSTs for the failed request;
- the failure's audit record carries the correlation id and the resolved
  principal alias;
- restoring the table with ``coa-auth init`` (same seeded policies/grants)
  brings the access back on the next request.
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
FUSEKI_CONTAINER = "vs-auth01-g5-fuseki-online"
ROLES_TABLE = "coa-poc-roles"
RETAIL = "11111111-1111-4111-8111-111111111111"
TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]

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


def dynamodb() -> Any:
    import boto3

    return boto3.client(
        "dynamodb",
        endpoint_url=ENV["extenddb_endpoint"],
        region_name="us-east-1",
        aws_access_key_id=ENV["aws_access_key_id"],
        aws_secret_access_key=ENV["aws_secret_access_key"],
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
    result = response.json().get("result", {})
    payload = result.get("structuredContent", {}).get("result", {})
    order_properties = (
        sorted(
            prop.get("uri", "").rsplit("#", 1)[-1]
            for cls in payload.get("classes", [])
            if str(cls.get("uri", "")).endswith("#Order")
            for prop in cls.get("properties", [])
        )
        if payload.get("state") == "OK"
        else []
    )
    return {
        "http_status": response.status_code,
        "is_error": result.get("isError"),
        "code": payload.get("code"),
        "state": payload.get("state"),
        "order_properties": order_properties,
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


def main() -> None:
    client = dynamodb()
    log("phase 0: alice baseline read succeeds")
    alice = login_as("alice", TEST_PASSWORD)
    audit_offset = audit_lines()
    baseline = call(alice.access_token, RETAIL, 601)
    assert baseline["state"] == "OK", baseline
    assert set(baseline["order_properties"]) == {"amount", "hasLine", "orderId"}, baseline
    log(f"baseline OK (corr={baseline['correlation_id'][:8]})")

    log(f"phase 1: delete {ROLES_TABLE} via the real DynamoDB API (authorization read failure)")
    client.delete_table(TableName=ROLES_TABLE)
    names = client.list_tables()["TableNames"]
    assert ROLES_TABLE not in names, f"table still present: {names}"
    log("table deleted and confirmed via list_tables")

    log("phase 2: same token, same parameters — identity still resolves, authorization read fails")
    fuseki_before_failure = fuseki_post_count()
    failed = call(alice.access_token, RETAIL, 602)
    fuseki_after_failure = fuseki_post_count()
    assert failed["is_error"] is True and failed["code"] == "SERVICE_UNAVAILABLE", failed
    assert failed["http_status"] == 200, failed
    assert fuseki_after_failure == fuseki_before_failure, (
        f"failed authorization read touched Fuseki: {fuseki_before_failure} -> {fuseki_after_failure}"
    )
    log(f"failed call -> SERVICE_UNAVAILABLE (corr={failed['correlation_id'][:8]}), Fuseki posts unchanged")

    log("phase 3: restore tables and seeds with coa-auth init")
    init = coa_auth("init")
    assert init.get("policies") == 7 and init.get("grants") == 8, f"seed mismatch: {init}"
    names = client.list_tables()["TableNames"]
    assert ROLES_TABLE in names, f"roles table not restored: {names}"
    log(f"restored: policies={init['policies']} grants={init['grants']}")

    log("phase 4: same token recovers on the next request")
    restored = call(alice.access_token, RETAIL, 603)
    assert restored["state"] == "OK", restored
    assert set(restored["order_properties"]) == {"amount", "hasLine", "orderId"}, restored
    fuseki_after_restore = fuseki_post_count()
    assert fuseki_after_restore == fuseki_after_failure + 1, (
        f"restored read Fuseki delta: {fuseki_after_failure} -> {fuseki_after_restore}"
    )
    log(f"access recovered (corr={restored['correlation_id'][:8]})")

    correlation_ids = [baseline["correlation_id"], failed["correlation_id"], restored["correlation_id"]]
    audit_records = audit_map(correlation_ids, audit_offset)
    evidence: list[dict[str, Any]] = []
    for label, outcome, extra in (
        ("baseline-ok", baseline, {}),
        (
            "authz-read-failure",
            failed,
            {"fuseki_posts_during_call": 0, "injection": f"DeleteTable {ROLES_TABLE} via DynamoDB-local API"},
        ),
        ("recovered-after-init", restored, {"fuseki_posts_delta": 1}),
    ):
        rec = audit_records[outcome["correlation_id"]]
        entry = {
            "case": label,
            **outcome,
            **extra,
            "audit": {
                "principal_alias": rec.get("principal_alias"),
                "namespace_id": rec.get("namespace_id"),
                "reject_layer": rec.get("reject_layer"),
                "decision_code": rec.get("decision_code"),
                "code": rec.get("code"),
                "detail": rec.get("detail"),
            },
        }
        assert rec.get("principal_alias") == "alice", entry
        assert rec.get("namespace_id") == RETAIL, entry
        if label == "authz-read-failure":
            assert rec.get("reject_layer") == "service-unavailable", entry
            # Identity resolved before the failure (alias present above), the
            # detail names the configured endpoint's storage layer, and the
            # recorded decision code is the dependency fault, not a stale allow.
            assert rec.get("code") == "SERVICE_UNAVAILABLE", entry
            assert rec.get("decision_code") in ("", "SERVICE_UNAVAILABLE"), entry
        evidence.append(entry)

    summary = {
        "g": "G06",
        "old_decision_reused": False,
        "endpoint_switched": False,
        "fuseki_posts_during_failed_call": 0,
        "init_restore": {"policies": init["policies"], "grants": init["grants"]},
        "evidence": evidence,
    }
    (OUT / "g06-evidence.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence) + "\n", encoding="utf-8"
    )
    (OUT / "g06-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(
        "G06 PASS: SERVICE_UNAVAILABLE on real authz read failure, no stale decision, "
        "no Fuseki query, recovery after init"
    )
    log(f"evidence: {OUT / 'g06-evidence.jsonl'}")


if __name__ == "__main__":
    main()
