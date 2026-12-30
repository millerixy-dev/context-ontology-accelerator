# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Acceptance cases for vs-jdbc-bulk-review (Approve source / Reject source).

Drives the real entry on :8337 with a Keycloak steward token, the local scan
worker and the local bulk review worker. Default mode expects
``VS_ONTO_ENGINE_BULK_REVIEW=1`` (loopback SQS-compatible queue configured);
``--closed`` expects the native 500 ``REVIEW_QUEUE_URL not configured`` behavior.
Evidence is appended as JSONL under ``~/.coa-vs-onto-engine-local/evidence/``.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

ENV_FILE = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / ".env"
if not os.environ.get("COA_ONTO_LOCAL_TEST_PASSWORD") and ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        key, _, value = line.partition("=")
        if key == "COA_ONTO_LOCAL_TEST_PASSWORD" and value:
            os.environ[key] = value
            break

import case_sources_api as cs  # noqa: E402

ENTRY = os.getenv("COA_VSJDBC_ENTRY_URL", "http://127.0.0.1:8337")
CATALOG = os.getenv("COA_VSJDBC_CATALOG_URL", "http://127.0.0.1:8341")
TABLES = {"Claim", "Claim_Amount", "Policy", "Policy_Amount", "Premium"}
EVIDENCE = Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "e2e-bulk-review.jsonl"

RESULTS: list[dict] = []


def check(name: str, ok: bool, **detail) -> None:
    row = {"case": name, "pass": ok, **detail}
    RESULTS.append(row)
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)


def create(token: str) -> str:
    body = {
        "sourceType": "DATABASE",
        "databaseSource": {
            "name": f"vsjdbc-bulk-{random.randrange(16**8):08x}",
            "metadataEnrichmentEnabled": False,
            "jdbcConfiguration": {
                "engine": "POSTGRESQL",
                "host": "127.0.0.1",
                "port": 15432,
                "databaseName": "pc_insurance",
            },
        },
    }
    resp = cs.entry_request(ENTRY, "POST", cs.SOURCES_PATH, token, body=body)
    assert resp.status_code == 202, resp.text[:300]
    return str(resp.json()["sourceId"])


def detail(token: str, source_id: str) -> dict:
    return cs.entry_request(ENTRY, "GET", f"{cs.SOURCES_PATH}/{source_id}", token).json()


def await_status(token: str, source_id: str, wanted: set[str], *, timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    current: dict = {}
    while time.monotonic() < deadline:
        current = detail(token, source_id)
        if current.get("status") in wanted:
            return current
        time.sleep(1)
    return current


def await_pending_review(token: str) -> tuple[str, dict]:
    sid = create(token)
    scanned = await_status(token, sid, {"PENDING_REVIEW", "SCAN_FAILED"})
    return sid, scanned


def action(token: str, source_id: str, decision: str) -> requests.Response:
    return cs.entry_request(ENTRY, "POST", f"{cs.SOURCES_PATH}/{source_id}/{decision}", token)


def run_open(token: str) -> None:
    sid, scanned = await_pending_review(token)
    discovered = int((scanned.get("databaseDetails") or {}).get("tablesDiscovered") or 0)
    check("open-scan-pending-review", scanned.get("status") == "PENDING_REVIEW" and discovered == 5, sourceId=sid)

    approve = action(token, sid, "approve")
    check(
        "open-approve-source-202",
        approve.status_code == 202 and approve.json().get("status") == "APPROVING",
        status=approve.status_code,
        body=approve.text[:300],
    )

    done = await_status(token, sid, {"APPROVED", "APPROVAL_FAILED"})
    approved = int((done.get("databaseDetails") or {}).get("tablesApproved") or 0)
    check(
        "open-approve-source-terminal-approved",
        done.get("status") == "APPROVED" and approved == 5,
        status=done.get("status"),
        tablesApproved=approved,
    )

    catalog = cs._session.get(f"{CATALOG}/api/v1/catalogs/{sid}", timeout=15)
    names: set[str] = set()
    statuses: set[str] = set()
    if catalog.status_code == 200:
        for db in catalog.json().get("databases", []):
            for table in db.get("tables", []):
                names.add(table["name"])
                statuses.add(table["businessMetadata"]["reviewStatus"])
    check(
        "open-catalog-has-5-approved-tables",
        catalog.status_code == 200 and names == TABLES and statuses == {"APPROVED"},
        status=catalog.status_code,
        names=sorted(names),
        statuses=sorted(statuses),
    )

    again = action(token, sid, "approve")
    check("open-approve-approved-409", again.status_code == 409, status=again.status_code, body=again.text[:300])

    rej_id, rej_scanned = await_pending_review(token)
    check("open-reject-scan-pending-review", rej_scanned.get("status") == "PENDING_REVIEW", sourceId=rej_id)
    reject = action(token, rej_id, "reject")
    check(
        "open-reject-source-202",
        reject.status_code == 202 and reject.json().get("status") == "REJECTING",
        status=reject.status_code,
        body=reject.text[:300],
    )
    rej_done = await_status(token, rej_id, {"REJECTED", "REJECTION_FAILED"})
    check("open-reject-source-terminal-rejected", rej_done.get("status") == "REJECTED", status=rej_done.get("status"))


def run_closed(token: str) -> None:
    sid, scanned = await_pending_review(token)
    check("closed-scan-pending-review", scanned.get("status") == "PENDING_REVIEW", sourceId=sid)
    approve = action(token, sid, "approve")
    check(
        "closed-approve-native-500",
        approve.status_code == 500 and "REVIEW_QUEUE_URL not configured" in approve.text,
        status=approve.status_code,
        body=approve.text[:300],
    )
    rolled = await_status(token, sid, {"APPROVAL_FAILED", "PENDING_REVIEW"})
    check("closed-approve-rolled-back", rolled.get("status") == "APPROVAL_FAILED", status=rolled.get("status"))


def main() -> int:
    closed = "--closed" in sys.argv
    token = cs.login(cs.STEWARD)
    (run_closed if closed else run_open)(token)
    run_rows = RESULTS
    failures = sum(1 for r in run_rows if not r["pass"])
    mode = "closed" if closed else "open"
    print(f"bulk-review {mode} done: failures={failures}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
