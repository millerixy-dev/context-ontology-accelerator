# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Browser acceptance for vs-local-inducible-source-projection task 3.2.

Drives the UNMODIFIED native console against the assembly entry running with
``INDUCIBLE_PROJECTION=1``: a fully table-approved source whose stored row is
still ``PENDING_REVIEW`` is expected to surface as ``APPROVED`` everywhere the
console consumes the list endpoint, while its detail keeps the stored status.
Proven by the manifest checks:

* the source list page (``SourceList.tsx``) shows the projected row with the
  ``Approved`` status label and the ``Approved (N)`` summary button counts it;
* the namespace page (``GetNamespace.tsx`` data-sources table) shows the raw
  ``APPROVED`` status for the same row;
* the source detail page (``SourceDetail.tsx``, the stored row) still shows
  ``Pending review``;
* the Induce Ontology dialog's ``Select data sources`` control offers the
  projected source — the native-boundary behavior verify_ui_jdbc_source
  recorded as absent for ``PENDING_REVIEW`` sources — and clicking Start
  induction in the dialog issues the native ``POST /namespaces/{ns}/induce``
  from the logged-in page session;
* the resulting proposal's ``owl:Class`` labels are exactly the approved
  tables ``data_catalog_endpoint.py`` serves for the source (1:1), and the
  proposal metadata names the real source UUID — no ``-mock`` fixture id.

The script starts nothing and stops nothing: the entry (with the projection
switch), the console dev server and the data catalog must already be running.

Run (from the repo root):

    set -a; source deploy/macos/vs-onto-engine-local/.env; set +a
    uv run --no-sync --with "playwright==1.61.0" python \\
        scripts/vs-native-jdbc-source/verify_inducible_projection.py

Requires Playwright's cached chromium (matches 1.61.0 — no download) and a
projected source to exist: run
``scripts/vs-onto-engine-local/case_inducible_projection.py`` (open mode) on
this entry first if none does.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import rdflib
import requests
from playwright.sync_api import expect
from rdflib import OWL, RDF, RDFS

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-native-jdbc-source"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

# v61 loads COA_ONTO_LOCAL_TEST_PASSWORD from the deployment env file at
# import and exports the console constants, the Keycloak login, page_fetch
# and the screenshot helper this script reuses.
import case_inducible_projection as proj  # noqa: E402
import case_sources_api as cs  # noqa: E402
import verify_ui_jdbc_source as v61  # noqa: E402

CONSOLE = v61.CONSOLE
API_ORIGIN = v61.API_ORIGIN
NS_A = v61.NS_A
STEWARD = v61.STEWARD
EVIDENCE_DIR = v61.EVIDENCE_DIR
CATALOG = proj.CATALOG
INDUCTION_TIMEOUT_S = v61.INDUCTION_TIMEOUT_S

STEPS: list[dict[str, Any]] = []
RESULTS: dict[str, Any] = {}


def step(name: str, ok: bool, **detail: Any) -> None:
    STEPS.append({"step": name, "ok": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)


def pick_projected_source(token: str) -> tuple[str, str, list[str]]:
    """A DATABASE source listed APPROVED whose stored row is PENDING_REVIEW.

    Returns (source_id, source_name, catalog_approved_tables). The catalog
    tables are the 1:1 ground truth the proposal classes are checked against.
    """
    r = cs.entry_request(API_ORIGIN, "GET", f"/namespaces/{NS_A}/sources?sourceType=DATABASE", token)
    assert r.status_code == 200, f"list failed: {r.status_code} {r.text[:200]}"
    for item in r.json().get("items", []):
        if item.get("status") != "APPROVED":
            continue
        sid = str(item["sourceId"])
        detail = cs.entry_request(API_ORIGIN, "GET", f"/namespaces/{NS_A}/sources/{sid}", token)
        assert detail.status_code == 200, f"detail failed: {detail.status_code}"
        if detail.json().get("status") != "PENDING_REVIEW":
            continue
        catalog = requests.get(f"{CATALOG}/api/v1/catalogs/{sid}", timeout=30)
        assert catalog.status_code == 200, f"catalog failed: {catalog.status_code} {catalog.text[:200]}"
        tables = sorted({t["name"] for db in catalog.json()["databases"] for t in db["tables"]})
        return sid, str(item.get("name") or sid), tables
    raise SystemExit(
        "no projected source found (list APPROVED + stored PENDING_REVIEW); "
        "run scripts/vs-onto-engine-local/case_inducible_projection.py on this entry first"
    )


def run_flow() -> dict[str, Any]:
    token = cs.login(STEWARD)
    sid, source_name, catalog_tables = pick_projected_source(token)
    RESULTS["sourceId"] = sid
    RESULTS["sourceName"] = source_name
    RESULTS["catalogApprovedTables"] = catalog_tables
    step(
        "api-projection-precheck",
        True,
        sourceId=sid,
        sourceName=source_name,
        catalogTables=catalog_tables,
    )

    with v61.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(20_000)
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

        v61.login_through_keycloak(page, STEWARD)
        step("login-steward", True, user=STEWARD)

        # Source list page: the projected row shows the Approved label and the
        # Approved (N) summary button counts it among the visible statuses.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}/sources")
        page.wait_for_load_state()
        page.get_by_placeholder("Find sources").fill(source_name)
        row = page.get_by_role("row").filter(has_text=source_name).first
        expect(row).to_be_visible(timeout=30_000)
        expect(row.get_by_text("Approved", exact=True)).to_be_visible()
        # The summary counts render as token links (aria snapshot: link
        # "Approved (9)"), not buttons.
        summary = page.get_by_role("link", name=re.compile(r"^Approved \(\d+\)$"))
        expect(summary).to_be_visible()
        summary_text = summary.text_content() or ""
        count_match = re.search(r"(\d+)", summary_text)
        approved_count = int(count_match.group(1)) if count_match else 0
        step("source-list-shows-approved-with-count", approved_count >= 1, approvedCount=approved_count)
        RESULTS["screenshot_source_list"] = v61.shot(page, "vind-01-source-list")

        # Namespace page data-sources table: the raw projected status string.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}")
        page.wait_for_load_state()
        ns_row = page.get_by_role("row").filter(has_text=source_name).first
        expect(ns_row).to_be_visible(timeout=30_000)
        expect(ns_row.get_by_text("APPROVED", exact=True)).to_be_visible()
        step("namespace-table-shows-approved", True)
        RESULTS["screenshot_namespace"] = v61.shot(page, "vind-02-namespace")

        # Source detail page: the stored row keeps PENDING_REVIEW.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}/sources/{sid}")
        page.wait_for_load_state()
        expect(page.get_by_text("Pending review", exact=True).first).to_be_visible(timeout=30_000)
        step("source-detail-stays-pending-review", True)
        RESULTS["screenshot_source_detail"] = v61.shot(page, "vind-03-detail-pending")

        # Ontology page: the Induce Ontology dialog offers the projected
        # source — the boundary verify_ui_jdbc_source recorded as closed for
        # PENDING_REVIEW rows — and Start induction runs the native flow.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}/ontology")
        page.wait_for_load_state()
        start = page.get_by_role("button", name="Start induction").first
        expect(start).to_be_visible(timeout=30_000)
        expect(start).to_be_enabled(timeout=30_000)
        start.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        dialog.get_by_text("Select data sources").click()
        option = page.get_by_role("option", name=source_name)
        expect(option).to_be_visible(timeout=15_000)
        step("induction-dialog-offers-projected-source", True, sourceName=source_name)
        RESULTS["screenshot_induction_modal"] = v61.shot(page, "vind-04-induction-modal")
        option.click()
        # Close the data-source dropdown by focusing the dialog heading.
        dialog.get_by_role("heading", name="Induce Ontology").click()
        # Deselect the pre-selected grounding ontologies: they route the run
        # through the native grounding reranker (Bedrock Converse per table),
        # which this assembly cannot serve; with none selected every concept
        # is treated as novel — the same shape the accepted runs produced.
        grounding_removed: list[str] = []
        while True:
            removes = dialog.get_by_role("button", name=re.compile(r"^Remove "))
            target = None
            for i in range(removes.count()):
                name = removes.nth(i).get_attribute("aria-label") or removes.nth(i).text_content() or ""
                if source_name not in name:
                    target = removes.nth(i)
                    break
            if target is None:
                break
            name = target.get_attribute("aria-label") or target.text_content() or ""
            grounding_removed.append(name.removeprefix("Remove "))
            target.click()
            expect(target).to_have_count(0, timeout=10_000)
        step(
            "grounding-deselected-for-local-run",
            bool(grounding_removed),
            removed=grounding_removed,
            note=(
                "Pre-selected induced ontologies trigger the native grounding reranker (Bedrock "
                "Converse), unavailable in this assembly; deselecting keeps the dialog flow native"
            ),
        )
        RESULTS["groundingRemoved"] = grounding_removed
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith(f"/namespaces/{NS_A}/induce"),
            timeout=60_000,
        ) as resp_info:
            dialog.get_by_role("button", name="Start induction").click()
        resp = resp_info.value
        induced = resp.json()
        job_id = str(induced.get("job_id") or "")
        step(
            "dialog-induce-request-accepted",
            resp.status in (200, 202) and bool(job_id),
            status=resp.status,
            jobId=job_id,
        )
        RESULTS["jobId"] = job_id
        print(f"progress: {time.strftime('%H:%M:%S')} induction job accepted id={job_id}", flush=True)

        report: dict = {}
        deadline = time.monotonic() + INDUCTION_TIMEOUT_S
        polls = 0
        while time.monotonic() < deadline:
            polled = v61.page_fetch(page, "GET", f"/namespaces/{NS_A}/induce/jobs/{job_id}")["body"]
            polls += 1
            if polls % 15 == 1:
                print(
                    f"progress: {time.strftime('%H:%M:%S')} induction poll #{polls} status={polled.get('status')}",
                    flush=True,
                )
            status = str(polled.get("status") or "")
            if status == "completed":
                report = polled
                break
            if status == "failed":
                step("induction-completed", False, status=status, error=polled.get("error"))
                break
            time.sleep(2)
        step(
            "induction-completed",
            report.get("status") == "completed",
            reportKeys=sorted(k for k in report if k != "report"),
        )

        proposal = v61.page_fetch(page, "GET", f"/namespaces/{NS_A}/proposals/{job_id}")["body"]
        turtle = proposal.get("ontology_turtle")
        if not turtle and proposal.get("ontology_url"):
            turtle = cs._session.get(str(proposal["ontology_url"]), timeout=30).text
        step("proposal-readable", bool(turtle), proposalId=str(proposal.get("proposal_id") or ""))
        RESULTS["proposalId"] = str(proposal.get("proposal_id") or "")

        # 1:1 by label over every owl:Class in the proposal: grounding may
        # reuse prior induced IRIs, so the subject prefix is not asserted.
        graph = rdflib.Graph().parse(data=str(turtle), format="turtle")
        labels = set()
        for subject in graph.subjects(RDF.type, OWL.Class):
            label = graph.value(subject, RDFS.label)
            labels.add(str(label) if label is not None else str(subject).rsplit("#", 1)[-1])
        metadata = proposal.get("metadata") or {}
        datasource_ids = [str(d) for d in (metadata.get("datasource_ids") or [])]
        RESULTS["proposalClassLabels"] = sorted(labels)
        RESULTS["proposalMetadata"] = {
            "datasource_ids": datasource_ids,
            "tables_processed": metadata.get("tables_processed"),
            "induction_strategy": metadata.get("induction_strategy"),
        }
        step(
            "proposal-classes-match-catalog-approved-tables-1to1",
            labels == set(catalog_tables),
            classes=sorted(labels),
            catalogTables=catalog_tables,
        )
        step(
            "proposal-reads-real-source-not-fixture",
            datasource_ids == [sid]
            and metadata.get("tables_processed") == len(catalog_tables)
            and all("mock" not in d.lower() for d in datasource_ids),
            datasource_ids=datasource_ids,
            tablesProcessed=metadata.get("tables_processed"),
        )

        page.goto(f"{CONSOLE}/namespaces/{NS_A}/ontology/proposals/{job_id}")
        page.wait_for_load_state()
        first_class = sorted(labels)[0]
        expect(page.get_by_text(first_class).first).to_be_visible(timeout=30_000)
        RESULTS["screenshot_proposal"] = v61.shot(page, "vind-05-proposal")
        step("proposal-page-renders-classes", True, firstClass=first_class)

        browser.close()
    return RESULTS


def finish(exit_code: int) -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {
        "case": "3.2 verify_inducible_projection",
        "change": "vs-local-inducible-source-projection",
        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "namespace": NS_A,
        "user": STEWARD,
        "apiOrigin": API_ORIGIN,
        "catalog": CATALOG,
        "steps": STEPS,
        "passed": all(s["ok"] for s in STEPS) and exit_code == 0,
    }
    merged = {**manifest, **RESULTS}
    path = EVIDENCE_DIR / "verify-inducible-projection.json"
    path.write_text(json.dumps(merged, indent=2, default=str) + "\n")
    print(f"manifest: {path}", flush=True)
    return exit_code


def main() -> int:
    code = 0
    try:
        run_flow()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:  # noqa: BLE001 — manifest records the failure
        step("unhandled-exception", False, error=f"{type(exc).__name__}: {exc}")
        code = 1
    return finish(code)


if __name__ == "__main__":
    sys.exit(main())
