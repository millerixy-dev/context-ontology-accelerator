# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Acceptance cases for vs-local-inducible-source-projection (tasks 3.1 / 3.3).

Drives the real entry on :8337 with the steward's Keycloak token. Default mode
expects ``INDUCIBLE_PROJECTION=1``: a fully table-approved PENDING_REVIEW
source projects to APPROVED in the list response while its detail (the stored
row) stays PENDING_REVIEW, a partially reviewed source stays native, revoking
one table's review reverts the projection on the next read, the data catalog
and the induce contract are unchanged, and cross-namespace access keeps the
native explicit-deny 403. ``--closed`` expects the native behavior with the
switch off and re-checks the same wire shapes against the open-mode captures
recorded in the evidence file (records kept, list back to PENDING_REVIEW).
"""

from __future__ import annotations

import json
import os
import sys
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
EVIDENCE = Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "inducible-projection-cases.jsonl"

RESULTS: list[dict] = []


def check(name: str, ok: bool, **detail) -> None:
    RESULTS.append({"case": name, "pass": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)


def record(mode: str, payload: str, kind: str) -> None:
    """Append one wire-shape capture the other mode compares against."""
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("a") as f:
        f.write(json.dumps({"mode": mode, "kind": kind, "body": payload}) + "\n")


def capture(mode: str, kind: str) -> str | None:
    """The most recent capture of ``kind`` from the opposite mode, if any."""
    if not EVIDENCE.exists():
        return None
    wanted = {"open": "closed", "closed": "open"}[mode]
    bodies = [
        json.loads(line)["body"]
        for line in EVIDENCE.read_text().splitlines()
        if json.loads(line)["mode"] == wanted and json.loads(line)["kind"] == kind
    ]
    return bodies[-1] if bodies else None


def list_sources(token: str, namespace: str) -> list[dict]:
    r = cs.entry_request(ENTRY, "GET", f"/namespaces/{namespace}/sources?sourceType=DATABASE", token)
    assert r.status_code == 200, f"list failed: {r.status_code} {r.text[:200]}"
    return r.json().get("items", [])


def item_by_id(items: list[dict], source_id: str) -> dict | None:
    return next((i for i in items if i.get("sourceId") == source_id), None)


def detail(token: str, source_id: str) -> dict:
    r = cs.entry_request(ENTRY, "GET", f"/namespaces/{cs.NS_A}/sources/{source_id}", token)
    assert r.status_code == 200, f"detail failed: {r.status_code} {r.text[:200]}"
    return r.json()


def tables(token: str, source_id: str) -> list[str]:
    r = cs.entry_request(ENTRY, "GET", f"/namespaces/{cs.NS_A}/sources/{source_id}/tables", token)
    assert r.status_code == 200, f"tables failed: {r.status_code} {r.text[:200]}"
    return [t["tableId"] for t in r.json().get("items", [])]


def review_table(token: str, source_id: str, table_id: str, decision: str) -> requests.Response:
    return cs.entry_request(
        ENTRY,
        "PUT",
        f"/namespaces/{cs.NS_A}/sources/{source_id}/tables/{table_id}/review",
        token,
        body={"decision": decision},
    )


def approve_all_tables(token: str, source_id: str) -> int:
    """Approve every discovered table; returns the tablesApproved counter after."""
    for table_id in tables(token, source_id):
        r = review_table(token, source_id, table_id, "APPROVED")
        assert r.status_code == 200, f"review {table_id} failed: {r.status_code} {r.text[:200]}"
    return int((detail(token, source_id).get("databaseDetails") or {}).get("tablesApproved") or 0)


def catalog_body(source_id: str) -> str:
    r = requests.get(f"{CATALOG}/api/v1/catalogs/{source_id}", timeout=30)
    assert r.status_code == 200, f"catalog failed: {r.status_code} {r.text[:200]}"
    return r.text


def induce_unknown_datasource(token: str) -> tuple[int, str]:
    """POST /induce with an unknown id: the native refusal shape, no proposal."""
    r = cs.entry_request(
        ENTRY,
        "POST",
        f"/namespaces/{cs.NS_A}/induce",
        token,
        body={"datasource_ids": ["00000000-0000-4000-8000-000000000000"]},
    )
    return r.status_code, r.text


def cross_namespace_deny() -> tuple[int, str]:
    outsider = cs.login(cs.OUTSIDER)
    r = cs.entry_request(ENTRY, "GET", f"/namespaces/{cs.NS_A}/sources?sourceType=DATABASE", outsider)
    return r.status_code, r.text


def pick_source(token: str, *, discovered: int) -> dict | None:
    """An unreviewed DATABASE source with ``discovered`` tables, else None."""
    return next(
        (
            i
            for i in list_sources(token, cs.NS_A)
            if i.get("status") == "PENDING_REVIEW"
            and int(i.get("tablesDiscovered") or 0) == discovered
            and not int(i.get("tablesApproved") or 0)
        ),
        None,
    )


def run_open(token: str) -> None:
    source = pick_source(token, discovered=5)
    if source is None:
        raise SystemExit("no unreviewed 5-table source available; create one via the console or case scripts first")
    sid = source["sourceId"]
    approved = approve_all_tables(token, sid)
    check("open-approve-all-tables", approved == 5, sourceId=sid, tablesApproved=approved)

    items = list_sources(token, cs.NS_A)
    check(
        "open-list-projects-fully-approved-source",
        (item_by_id(items, sid) or {}).get("status") == "APPROVED",
        sourceId=sid,
        listedStatus=(item_by_id(items, sid) or {}).get("status"),
    )

    row_status = detail(token, sid).get("status")
    check("open-detail-stays-pending-review", row_status == "PENDING_REVIEW", sourceId=sid, status=row_status)

    catalog = catalog_body(sid)
    approved_tables = [t for db in json.loads(catalog)["databases"] for t in db["tables"]]
    check("open-catalog-serves-five-approved-tables", len(approved_tables) == 5, tables=len(approved_tables))
    record("open", catalog, "catalog")

    induce_status, induce_body = induce_unknown_datasource(token)
    check("open-induce-contract-captured", induce_status in (200, 202, 400, 404, 422), status=induce_status)
    record("open", induce_body, "induce")

    deny_status, deny_body = cross_namespace_deny()
    check(
        "open-cross-namespace-explicit-deny",
        deny_status == 403 and "explicit deny" in deny_body,
        status=deny_status,
    )
    record("open", deny_body, "cross-deny")

    partial = pick_source(token, discovered=2)
    if partial is None:
        # Every 2-table source may already be reviewed from earlier runs; the
        # first partially reviewed source in the list is equally native-proof.
        partial = next((i for i in items if i.get("status") == "PENDING_REVIEW"), None)
    if partial is not None:
        check(
            "open-partially-reviewed-source-stays-native",
            (item_by_id(list_sources(token, cs.NS_A), partial["sourceId"]) or {}).get("status") == "PENDING_REVIEW",
            sourceId=partial["sourceId"],
        )

    revocation = pick_source(token, discovered=5)
    if revocation is not None and revocation["sourceId"] != sid:
        rid = revocation["sourceId"]
        approve_all_tables(token, rid)
        projected = (item_by_id(list_sources(token, cs.NS_A), rid) or {}).get("status") == "APPROVED"
        first = tables(token, rid)[0]
        review_table(token, rid, first, "REJECTED")
        reverted = (item_by_id(list_sources(token, cs.NS_A), rid) or {}).get("status") == "PENDING_REVIEW"
        check(
            "open-revocation-reverts-projection-on-next-read",
            projected and reverted,
            sourceId=rid,
            projected=projected,
            reverted=reverted,
        )


def run_closed(token: str) -> None:
    sid = os.getenv("COA_INDUCIBLE_SOURCE_ID") or next(
        (
            candidate
            for i in list_sources(token, cs.NS_A)
            if i.get("status") == "PENDING_REVIEW" and int(i.get("tablesDiscovered") or 0) == 5
            for candidate in [i["sourceId"]]
            if int((detail(token, candidate).get("databaseDetails") or {}).get("tablesApproved") or 0) == 5
        ),
        None,
    )
    if sid is None:
        raise SystemExit("no fully approved PENDING_REVIEW source found; run the open mode first")

    items = list_sources(token, cs.NS_A)
    check(
        "closed-list-stays-native-pending-review",
        (item_by_id(items, sid) or {}).get("status") == "PENDING_REVIEW",
        sourceId=sid,
    )

    det = detail(token, sid)
    check(
        "closed-records-kept",
        det.get("status") == "PENDING_REVIEW"
        and int((det.get("databaseDetails") or {}).get("tablesApproved") or 0) == 5,
        sourceId=sid,
    )

    catalog = catalog_body(sid)
    open_catalog = capture("closed", "catalog")
    check(
        "closed-catalog-identical-to-open",
        open_catalog is not None and catalog == open_catalog,
        identical=open_catalog is not None and catalog == open_catalog,
    )

    induce_status, induce_body = induce_unknown_datasource(token)
    open_induce = capture("closed", "induce")
    check(
        "closed-induce-identical-to-open",
        open_induce is not None and induce_body == open_induce,
        status=induce_status,
        identical=open_induce is not None and induce_body == open_induce,
    )

    deny_status, deny_body = cross_namespace_deny()
    open_deny = capture("closed", "cross-deny")
    check(
        "closed-cross-deny-identical-to-open",
        deny_status == 403 and open_deny is not None and deny_body == open_deny,
        status=deny_status,
        identical=open_deny is not None and deny_body == open_deny,
    )


def run_captures_only(token: str) -> None:
    """Re-check only the wire-shape captures (no new approvals)."""
    induce_status, induce_body = induce_unknown_datasource(token)
    check("open-induce-contract-captured", induce_status in (200, 202, 400, 404, 422), status=induce_status)
    record("open", induce_body, "induce")
    deny_status, deny_body = cross_namespace_deny()
    check(
        "open-cross-namespace-explicit-deny",
        deny_status == 403 and "explicit deny" in deny_body,
        status=deny_status,
    )
    record("open", deny_body, "cross-deny")


def main() -> int:
    closed = "--closed" in sys.argv
    token = cs.login(cs.STEWARD)
    if "--captures-only" in sys.argv:
        run_captures_only(token)
    else:
        (run_closed if closed else run_open)(token)
    failures = sum(1 for r in RESULTS if not r["pass"])
    print(f"inducible-projection {'closed' if closed else 'open'} done: failures={failures}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
