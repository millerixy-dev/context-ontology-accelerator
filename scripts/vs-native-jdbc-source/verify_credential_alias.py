# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Browser acceptance for vs-jdbc-credential-alias task 3.2.

Drives the native console wizard on 127.0.0.1:5173 with the Steward's real
Keycloak login, leaves the ``Credential secret ARN`` field BLANK, submits the
JDBC source, and verifies the self-hosted entry completes the credential from
the local credentials file: the scan reaches PENDING_REVIEW with 5 real tables
and the source detail displays the short credential name (no AWS ARN prefix).

Run with the full self-hosted assembly up, including
``VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1`` on the entry:

    set -a; source deploy/macos/vs-onto-engine-local/.env; set +a
    uv run --no-sync --with "playwright==1.61.0" python \\
        scripts/vs-native-jdbc-source/verify_credential_alias.py
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-native-jdbc-source"))

import verify_ui_jdbc_source as v61  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

CONSOLE = v61.CONSOLE
API_ORIGIN = v61.API_ORIGIN
NS_A = v61.NS_A
STEWARD = v61.STEWARD
SHORT_NAME = "vsjdbc/pc-insurance-pcapp-L0cal01"
STEPS: list[dict[str, Any]] = []


def step(name: str, ok: bool, **detail: Any) -> None:
    STEPS.append({"step": name, "ok": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(20_000)
        v61.EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

        v61.login_through_keycloak(page, STEWARD)
        step("login-steward", True, user=STEWARD)

        page.goto(f"{CONSOLE}/namespaces/{NS_A}/sources/connect")
        expect(page.get_by_text("Source type").first).to_be_visible()
        page.get_by_role("radio", name=re.compile("JDBC database")).check()
        page.get_by_role("button", name="Next").click()

        name = f"vsjdbc-alias-ui-{random.randrange(16**8):08x}"
        page.get_by_placeholder("My JDBC Database").fill(name)
        v61.pick_select_option(page, "Select an engine", "PostgreSQL")
        page.get_by_placeholder("db.example.com").fill("127.0.0.1")
        page.locator('input[inputmode="numeric"]').fill("15432")
        page.get_by_placeholder("my_database").fill("pc_insurance")
        arn_input = page.get_by_placeholder("arn:aws:secretsmanager:...")
        expect(arn_input).to_have_value("")
        shot_form = v61.shot(page, "alias-01-blank-form")

        page.get_by_role("button", name="Next").click()
        enrichment = page.get_by_role("checkbox", name=re.compile("Enable AI metadata enrichment", re.I))
        expect(enrichment).to_be_checked()
        enrichment.uncheck()
        page.get_by_role("button", name="Next").click()
        expect(page.get_by_text(re.compile("Review and connect", re.I)).first).to_be_visible()

        with page.expect_response(
            lambda r: (
                r.request.method == "POST"
                and r.url.startswith(f"{API_ORIGIN}/namespaces/{NS_A}/sources")
                and urlparse(r.url).path.rstrip("/").endswith("/sources")
            ),
            timeout=30_000,
        ) as response_info:
            page.get_by_role("button", name=re.compile("Connect source")).click()
        create = response_info.value
        source_id = str((create.json() or {}).get("sourceId") or "")
        step(
            "ui-blank-credential-submit",
            create.status == 202 and bool(source_id),
            status=create.status,
            sourceId=source_id,
        )

        page.wait_for_url(re.compile(f"/sources/{source_id}$"), timeout=30_000)
        deadline = time.monotonic() + 180
        detail: dict[str, Any] = {}
        while time.monotonic() < deadline:
            detail = v61.page_fetch(page, "GET", f"/namespaces/{NS_A}/sources/{source_id}")
            body = detail.get("body") or {}
            discovered = (body.get("databaseDetails") or {}).get("tablesDiscovered")
            if body.get("status") == "PENDING_REVIEW" and discovered:
                break
            if body.get("status") in {"SCAN_FAILED", "FAILED"}:
                break
            time.sleep(1)
        body = detail.get("body") or {}
        discovered = (body.get("databaseDetails") or {}).get("tablesDiscovered")
        step(
            "ui-blank-credential-scan-completed",
            body.get("status") == "PENDING_REVIEW" and int(discovered or 0) == 5,
            status=body.get("status"),
            tablesDiscovered=discovered,
        )

        stored = ((body.get("databaseDetails") or {}).get("jdbcConfiguration") or {}).get("credentialSecretArn")
        step(
            "ui-detail-shows-short-name-not-arn",
            stored == SHORT_NAME and "arn:aws" not in str(stored),
            credentialSecretArn=stored,
        )
        page.reload()
        page.get_by_role("tab", name="Settings").click()
        expect(page.get_by_text("Secrets Manager", exact=True).first).to_be_visible(timeout=30_000)
        step("ui-settings-no-aws-arn", "arn:aws" not in page.content())
        shot_detail = v61.shot(page, "alias-02-detail-short-name")

        manifest = {
            "sourceId": source_id,
            "name": name,
            "credentialSecretArn": stored,
            "tablesDiscovered": discovered,
            "screenshots": [shot_form, shot_detail],
            "steps": STEPS,
        }
        path = v61.EVIDENCE_DIR / "verify-credential-alias.json"
        path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"manifest: {path}", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
