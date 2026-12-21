# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G04 acceptance driver: revocation first-read with index convergence evidence.

Bob's access to retail comes solely from the group grant
``Group:retail-stewards → data-steward → Namespace:<RETAIL>``. With Bob's
token kept valid throughout:

1. baseline read succeeds;
2. the grant is revoked in a separate ``coa-auth`` process and the write is
   confirmed by its output (``removed``), after which Bob retries immediately
   — no polling — and the FIRST retry is denied with zero graph queries;
3. the wall-clock between write confirmation and the denial response is
   recorded as an upper bound of the index convergence time;
4. re-granting the same role restores access on the next request;
5. every response's correlation id matches exactly one audit record, and the
   Fuseki container log grows only for the reads that were allowed.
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
GRANT_ARGS = (
    "--principal-type",
    "Group",
    "--principal-id",
    "retail-stewards",
    "--role",
    "data-steward",
    "--resource-type",
    "Namespace",
    "--resource-id",
    RETAIL,
)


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
        "ontology_version": payload.get("ontologyVersion"),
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
    log("phase 0: bob baseline — group-granted access works")
    bob = login_as("bob", TEST_PASSWORD)
    audit_offset = audit_lines()
    baseline = call(bob.access_token, RETAIL, 401)
    assert baseline["state"] == "OK", baseline
    assert set(baseline["order_properties"]) == {"amount", "hasLine", "orderId"}, baseline
    log(f"baseline OK (corr={baseline['correlation_id'][:8]}), order props verified")

    grants_before = coa_auth("grants", "--principal-type", "Group", "--principal-id", "retail-stewards")
    log(f"grants before revoke: {grants_before}")

    log("phase 1: revoke the only group grant in a separate process (write confirmed)")
    revoked = coa_auth("revoke", *GRANT_ARGS)
    assert revoked.get("removed"), f"revoke not confirmed: {revoked}"
    confirm_at = time.time()
    log(f"revoke confirmed: {revoked}")

    log("phase 2: immediate first retry with the same valid token (no polling)")
    fuseki_before_retry = fuseki_post_count()
    denied = call(bob.access_token, RETAIL, 402)
    denied_at = time.time()
    convergence_upper_bound_s = round(denied_at - confirm_at, 3)
    assert denied["state"] is None and denied["code"] == "NAMESPACE_UNAVAILABLE", denied
    fuseki_after_retry = fuseki_post_count()
    assert fuseki_after_retry == fuseki_before_retry, (
        f"denied first read touched Fuseki: {fuseki_before_retry} -> {fuseki_after_retry}"
    )
    log(
        f"first retry DENIED (corr={denied['correlation_id'][:8]}), Fuseki posts unchanged, "
        f"convergence upper bound {convergence_upper_bound_s}s"
    )

    log("phase 3: re-grant restores access on the next request")
    granted = coa_auth("grant", *GRANT_ARGS)
    log(f"re-grant confirmed: {json.dumps(granted)[:120]}")
    restored = call(bob.access_token, RETAIL, 403)
    assert restored["state"] == "OK", restored
    assert set(restored["order_properties"]) == {"amount", "hasLine", "orderId"}, restored
    fuseki_after_restore = fuseki_post_count()
    assert fuseki_after_restore == fuseki_after_retry + 1, (
        f"restored read Fuseki delta: {fuseki_after_retry} -> {fuseki_after_restore}"
    )
    log(f"access restored (corr={restored['correlation_id'][:8]})")

    grants_after = coa_auth("grants", "--principal-type", "Group", "--principal-id", "retail-stewards")
    log(f"grants after re-grant: {grants_after}")

    evidence_items = [
        ("baseline-ok", baseline, None),
        (
            "first-retry-denied",
            denied,
            {"convergence_upper_bound_s": convergence_upper_bound_s, "fuseki_posts_during_call": 0},
        ),
        ("restored-after-re-grant", restored, {"fuseki_posts_delta": 1}),
    ]
    correlation_ids = [item[1]["correlation_id"] for item in evidence_items]
    audit_records = audit_map(correlation_ids, audit_offset)
    evidence: list[dict[str, Any]] = []
    for label, outcome, extra in evidence_items:
        rec = audit_records[outcome["correlation_id"]]
        entry = {
            "case": label,
            **outcome,
            **(extra or {}),
            "audit": {
                "principal_alias": rec.get("principal_alias"),
                "namespace_id": rec.get("namespace_id"),
                "decision_code": rec.get("decision_code"),
                "reject_layer": rec.get("reject_layer"),
                "base_reads": rec.get("base_reads"),
                "probe_calls": rec.get("probe_calls"),
            },
        }
        assert rec.get("principal_alias") == "bob", entry
        assert rec.get("namespace_id") == RETAIL, entry
        if label == "first-retry-denied":
            assert rec.get("reject_layer") == "cedar-denied", entry
            assert rec.get("probe_calls") in (None, 0), entry
        evidence.append(entry)

    summary = {
        "g": "G04",
        "token_kept_valid": True,
        "revoke_write_confirmed": True,
        "first_retry_denied": True,
        "fuseki_posts_during_denied_read": 0,
        "convergence_upper_bound_s": convergence_upper_bound_s,
        "grants_before": grants_before,
        "grants_after": grants_after,
        "evidence": evidence,
    }
    (OUT / "g04-evidence.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence) + "\n", encoding="utf-8"
    )
    (OUT / "g04-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(
        f"G04 PASS: first retry denied with zero graph queries, convergence <= {convergence_upper_bound_s}s, "
        f"access restored after re-grant"
    )
    log(f"evidence: {OUT / 'g04-evidence.jsonl'}")


if __name__ == "__main__":
    main()
