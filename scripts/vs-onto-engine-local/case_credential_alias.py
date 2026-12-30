# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Acceptance cases for vs-jdbc-credential-alias (task 3.1).

Drives the real entry on :8337 with the steward's Keycloak token. Default mode
expects ``CREDENTIAL_ALIAS=1``: blank and short references are completed, a full
ARN is passed through, unknown references fail closed with 400, and details
collapse the stored ARN back to the short name. ``--closed`` expects the native
behavior with the switch off: blank is rejected by the native contract while a
full ARN still creates a source.
"""

from __future__ import annotations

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
ARN_OK = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01"
ARN_BADPASS = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-badpass-L0cal01"
NAME_OK = "vsjdbc/pc-insurance-pcapp-L0cal01"
NAME_BADPASS = "vsjdbc/pc-insurance-badpass-L0cal01"

RESULTS: list[dict] = []


def check(name: str, ok: bool, **detail) -> None:
    RESULTS.append({"case": name, "pass": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)


def create(token: str, credential: str | None) -> requests.Response:
    config: dict = {
        "engine": "POSTGRESQL",
        "host": "127.0.0.1",
        "port": 15432,
        "databaseName": "pc_insurance",
    }
    if credential is not None:
        config["credentialSecretArn"] = credential
    body = {
        "sourceType": "DATABASE",
        "databaseSource": {
            "name": f"vsjdbc-alias-{random.randrange(16**8):08x}",
            "metadataEnrichmentEnabled": False,
            "jdbcConfiguration": config,
        },
    }
    return cs.entry_request(ENTRY, "POST", cs.SOURCES_PATH, token, body=body)


def detail(token: str, source_id: str) -> dict:
    resp = cs.entry_request(ENTRY, "GET", f"{cs.SOURCES_PATH}/{source_id}", token)
    return resp.json() if resp.status_code == 200 else {}


def stored_arn(body: dict) -> str | None:
    return ((body.get("databaseDetails") or {}).get("jdbcConfiguration") or {}).get("credentialSecretArn")


def run_closed(token: str) -> None:
    blank = create(token, "")
    check(
        "closed-blank-rejected-by-native",
        blank.status_code == 400,
        status=blank.status_code,
        body=blank.text[:300],
    )
    full = create(token, ARN_OK)
    check("closed-full-arn-accepted", full.status_code == 202, status=full.status_code, body=full.text[:300])
    if full.status_code == 202:
        sid = str(full.json().get("sourceId") or "")
        check(
            "closed-detail-keeps-full-arn",
            stored_arn(detail(token, sid)) == ARN_OK,
            sourceId=sid,
        )


def run_open(token: str) -> None:
    blank = create(token, "")
    check("blank-completed", blank.status_code == 202, status=blank.status_code, body=blank.text[:300])
    if blank.status_code == 202:
        sid = str(blank.json().get("sourceId") or "")
        check("blank-detail-collapsed-to-short-name", stored_arn(detail(token, sid)) == NAME_OK, sourceId=sid)
        deadline = time.monotonic() + 120
        scanned = {}
        while time.monotonic() < deadline:
            scanned = detail(token, sid)
            discovered = (scanned.get("databaseDetails") or {}).get("tablesDiscovered")
            if scanned.get("status") == "PENDING_REVIEW" and discovered:
                break
            if scanned.get("status") in {"SCAN_FAILED", "FAILED"}:
                break
            time.sleep(1)
        discovered = (scanned.get("databaseDetails") or {}).get("tablesDiscovered")
        check(
            "blank-completed-credential-scans-real-schema",
            scanned.get("status") == "PENDING_REVIEW" and int(discovered or 0) == 5,
            status=scanned.get("status"),
            tablesDiscovered=discovered,
        )

    short = create(token, NAME_OK)
    check("short-name-completed", short.status_code == 202, status=short.status_code, body=short.text[:300])
    if short.status_code == 202:
        check("short-detail-collapsed", stored_arn(detail(token, str(short.json().get("sourceId") or ""))) == NAME_OK)

    full = create(token, ARN_BADPASS)
    check("full-arn-passed-through", full.status_code == 202, status=full.status_code, body=full.text[:300])
    if full.status_code == 202:
        check(
            "full-arn-detail-collapsed",
            stored_arn(detail(token, str(full.json().get("sourceId") or ""))) == NAME_BADPASS,
        )

    unknown = create(token, "bogus/name")
    check(
        "unknown-reference-400",
        unknown.status_code == 400 and "Unknown credential reference" in unknown.text,
        status=unknown.status_code,
        body=unknown.text[:300],
    )


def main() -> int:
    closed = "--closed" in sys.argv
    token = cs.login(cs.STEWARD)
    (run_closed if closed else run_open)(token)
    failures = sum(1 for r in RESULTS if not r["pass"])
    print(f"credential-alias {'closed' if closed else 'open'} done: failures={failures}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
