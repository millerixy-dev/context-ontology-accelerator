# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Browser acceptance for vs-jdbc-bulk-review (Approve source button).

Creates a JDBC source with a blank credential through the entry, waits for the
5-table scan, then drives the native console's ``Approve source`` button and
verifies the self-hosted queue/worker completes the review without the
``REVIEW_QUEUE_URL not configured`` error banner.

Run with the full self-hosted assembly up, including
``VS_ONTO_ENGINE_BULK_REVIEW=1`` on the entry, ``sqs`` and
``bulk-review-worker`` running:

    set -a; source deploy/macos/vs-onto-engine-local/.env; set +a
    uv run --no-sync --with "playwright==1.61.0" python \\
        scripts/vs-native-jdbc-source/verify_bulk_review.py
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-native-jdbc-source"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

import case_bulk_review as bulk  # noqa: E402
import verify_ui_jdbc_source as v61  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

CONSOLE = v61.CONSOLE
NS_A = v61.NS_A
STEWARD = v61.STEWARD
STEPS: list[dict[str, Any]] = []


def step(name: str, ok: bool, **detail: Any) -> None:
    STEPS.append({"step": name, "ok": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> int:
    token = bulk.cs.login(STEWARD)
    source_id = bulk.create(token)
    scanned = bulk.await_status(token, source_id, {"PENDING_REVIEW", "SCAN_FAILED"})
    discovered = int((scanned.get("databaseDetails") or {}).get("tablesDiscovered") or 0)
    step("ui-source-pending-review", scanned.get("status") == "PENDING_REVIEW" and discovered == 5, sourceId=source_id)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(20_000)
        v61.EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

        v61.login_through_keycloak(page, STEWARD)
        step("login-steward", True, user=STEWARD)

        page.goto(f"{CONSOLE}/namespaces/{NS_A}/sources/{source_id}")
        expect(page.get_by_role("button", name="Approve source")).to_be_visible(timeout=30_000)
        shot_before = v61.shot(page, "bulk-01-before-approve")

        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.rstrip("/").endswith(f"/sources/{source_id}/approve"),
            timeout=30_000,
        ) as response_info:
            page.get_by_role("button", name="Approve source").click()
        approve = response_info.value
        step(
            "ui-approve-source-202",
            approve.status == 202 and approve.json().get("status") == "APPROVING",
            status=approve.status,
            body=approve.text()[:300],
        )

        expect(page.get_by_text("REVIEW_QUEUE_URL not configured")).to_have_count(0)
        step("ui-no-queue-error-banner", True)

        deadline = time.monotonic() + 120
        done: dict[str, Any] = {}
        while time.monotonic() < deadline:
            done = v61.page_fetch(page, "GET", f"/namespaces/{NS_A}/sources/{source_id}").get("body") or {}
            if done.get("status") in {"APPROVED", "APPROVAL_FAILED"}:
                break
            time.sleep(1)
        approved = int((done.get("databaseDetails") or {}).get("tablesApproved") or 0)
        step(
            "ui-approve-source-terminal-approved",
            done.get("status") == "APPROVED" and approved == 5,
            status=done.get("status"),
            tablesApproved=approved,
        )

        page.reload()
        expect(page.get_by_text("Approved", exact=True).first).to_be_visible(timeout=30_000)
        expect(page.get_by_text(re.compile(r"5\s*/\s*5")).first).to_be_visible(timeout=30_000)
        expect(page.get_by_text("REVIEW_QUEUE_URL not configured")).to_have_count(0)
        shot_after = v61.shot(page, "bulk-02-after-approve")
        step("ui-detail-reloads-approved-5-of-5", True)
        browser.close()

    manifest = {
        "sourceId": source_id,
        "status": done.get("status"),
        "tablesApproved": approved,
        "screenshots": [shot_before, shot_after],
        "steps": STEPS,
    }
    path = v61.EVIDENCE_DIR / "verify-bulk-review.json"
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"manifest: {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
