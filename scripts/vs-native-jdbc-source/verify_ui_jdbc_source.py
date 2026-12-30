# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Browser acceptance for vs-jdbc-source-local task 6.1.

Drives the UNMODIFIED native console (vite dev server on 127.0.0.1:5173, no
localProfile) end to end: one data-steward logs in through the loopback
Keycloak realm, creates a JDBC source for the assembly's PostgreSQL container,
waits for the local scan worker to discover the schema, reviews the discovered
tables through the source-detail UI, and triggers ontology induction for that
source. Evidence goes to the local evidence directory (screenshots plus a JSON
manifest).

Proven by the manifest checks:

* the proposal's ``datasource_ids`` is exactly the created source's UUID — no
  ``-mock`` fixture id appears anywhere in the proposal metadata;
* the proposal's owl:Class labels are exactly the five reviewed tables
  (``Claim``, ``Claim_Amount``, ``Policy``, ``Policy_Amount``, ``Premium``) —
  the same 1:1 set the PostgreSQL container serves, not the 12-table fixture
  set;
* screenshots of the form, the review, the induction modal, and the proposal
  page land in the evidence directory.

Two deliberate boundaries, both recorded in the manifest:

* Review stays table-level. The local assembly approves individual tables on a
  PENDING_REVIEW source (design.md Decision 4: the native bulk-review queue is
  not part of this change), so the source never reaches APPROVED. The native
  OntologyPage source selector lists APPROVED/COMPLETED sources only, so the
  modal cannot offer this source; the script opens the modal, records whether
  the source is listed (expected: no), then issues the SAME authenticated
  ``POST /namespaces/{ns}/induce`` request the native button issues, from the
  logged-in page session against the same entry the console calls. The
  request rides the native authorizer (``manageOntology``) and the native
  engine; only the click is replaced.
* The catalog endpoint is started by this script on the port the engine
  reads: ``VS_ONTO_ENGINE_CATALOG_PORT`` (8341) when the assembly's
  ``VS_ONTO_ENGINE_DATA_CATALOG=1`` is set, otherwise the engine's native
  default ``http://localhost:8003``. An existing catalog listener on that
  port is reused. The engine, vite and the user's other processes are never
  started, stopped or reconfigured by this script.

Run (from the repo root, after ``bash scripts/vs-onto-engine-local.sh up``
plus the ``secrets`` / ``datazone`` endpoints and the ``engine`` + console):

    set -a; source deploy/macos/vs-onto-engine-local/.env; set +a
    uv run --no-sync --with "playwright==1.61.0" python \\
        scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py

Requires Playwright's chromium (cached chromium-1228 matches 1.61.0 — no
download). The script spawns its own entry (:8337), data catalog (:8003) and
scan worker, and terminates exactly those processes on exit.
"""

from __future__ import annotations

import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

# Reuses the API-case helpers: Keycloak code+PKCE login, the entry spawn env
# blocks (BASE_ENV/CP_ENV/SOURCES_ENV/SCAN_ENV) and the fixed fixture ids.
# Importing requires COA_ONTO_LOCAL_TEST_PASSWORD (module-level constant).
ENV_FILE = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / ".env"


def _load_env_file() -> None:
    """Copy missing COA_* vars from the deployment env file into os.environ.

    Same convention as the launch script, which sources this file itself.
    Values are never printed or written anywhere.
    """
    missing = [k for k in ("COA_ONTO_LOCAL_TEST_PASSWORD",) if not os.environ.get(k)]
    if not missing or not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text().splitlines():
        key, _, value = line.partition("=")
        if key in missing and value:
            os.environ[key] = value
            missing.remove(key)
        if not missing:
            break


_load_env_file()

import case_sources_api as cs  # noqa: E402
import rdflib  # noqa: E402
from playwright.sync_api import Page, TimeoutError, expect, sync_playwright  # noqa: E402
from rdflib import OWL, RDF, RDFS  # noqa: E402

NS_A = cs.NS_A
STEWARD = cs.STEWARD
APPROVED_TABLES = sorted(cs.PC_INSURANCE_TABLES)
SECRET_ARN = os.getenv(
    "COA_VSJDBC_SECRET_ARN",
    "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01",
)
CONSOLE = os.getenv("COA_VSJDBC_CONSOLE_URL", "http://127.0.0.1:5173")
API_ORIGIN = os.getenv("COA_VSJDBC_API_ORIGIN", "http://127.0.0.1:8337")
ENTRY_PORT = urlparse(API_ORIGIN).port or 8337
# The engine reads DATA_CATALOG_URL at startup: 8341 when the assembly's
# data-catalog switch is on, else its native default :8003 (main.py:212).
# The script's catalog instance listens on that port so the untouched engine
# finds it; COA_VSJDBC_CATALOG_PORT can override for ad-hoc runs.
_DEFAULT_CATALOG_PORT = "8341" if os.getenv("VS_ONTO_ENGINE_DATA_CATALOG") == "1" else "8003"
CATALOG_PORT = int(os.getenv("COA_VSJDBC_CATALOG_PORT", _DEFAULT_CATALOG_PORT))
EVIDENCE_DIR = Path(
    os.getenv(
        "COA_VSJDBC_EVIDENCE_DIR",
        str(Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "browser"),
    )
)
SCAN_TIMEOUT_S = 240
INDUCTION_TIMEOUT_S = 300
INDUCED_PREFIX = f"http://coa.amazon.com/namespace/{NS_A}/ontology/induced#"

STEPS: list[dict[str, Any]] = []


def step(name: str, ok: bool, **detail: Any) -> None:
    """Record one step outcome and stop the run on failure."""
    STEPS.append({"step": name, "ok": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {detail}"), flush=True)
    if not ok:
        raise SystemExit(1)


def _tcp_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def preflight() -> None:
    """Fail fast, naming the exact start command for anything missing."""
    required = {
        8081: "bash scripts/vs-onto-engine-local.sh up  (Keycloak)",
        18080: "bash scripts/vs-onto-engine-local.sh up  (ExtendDB)",
        15432: "bash scripts/vs-onto-engine-local.sh up  (jdbc-postgres)",
        8339: "bash scripts/vs-onto-engine-local.sh secrets",
        8340: "bash scripts/vs-onto-engine-local.sh datazone",
        8001: "bash scripts/vs-onto-engine-local.sh engine",
        5173: "pnpm --filter coa-web-app dev -- --host 127.0.0.1",
    }
    down = [f"  :{port} — {hint}" for port, hint in required.items() if not _tcp_open(port)]
    if down:
        raise SystemExit("services not running:\n" + "\n".join(down))


def _spawn_script(command: str, extra_env: dict[str, str] | None = None) -> tuple[subprocess.Popen[Any], Path]:
    """Run one launch-script command in the background; caller terminates it.

    ``start_new_session`` puts the bash script and its uv/python children in
    their own process group, so ``_terminate_group`` below can stop the whole
    tree — a plain ``terminate()`` on the bash wrapper leaves the workers
    running as orphans, and several orphaned workers polling the same job
    table each ran one scan (duplicated table assets).
    """
    fd, log_name = tempfile.mkstemp(prefix=f"vsjdbc-{command}-", suffix=".log")
    os.close(fd)
    log_path = Path(log_name)
    env = {**os.environ, **(extra_env or {})}
    proc = subprocess.Popen(
        ["bash", str(REPO_ROOT / "scripts" / "vs-onto-engine-local.sh"), command],
        cwd=REPO_ROOT,
        env=env,
        stdout=log_path.open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc, log_path


def _terminate_group(proc: subprocess.Popen[Any]) -> None:
    """SIGTERM the spawn's process group, then SIGKILL anything left.

    A process spawned WITHOUT ``start_new_session`` (``cs.spawn_entry``'s
    direct python child) shares THIS script's process group — ``killpg`` on
    it would SIGTERM the script itself. Terminate such a child directly.
    """
    try:
        proc_group = os.getpgid(proc.pid)
        own_group = os.getpgid(0)
    except ProcessLookupError:
        proc.terminate()
        return
    if proc_group == own_group:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        return
    try:
        os.killpg(proc_group, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc_group, signal.SIGKILL)


ProcHandle = subprocess.Popen[Any]
Procs = tuple[ProcHandle | None, ProcHandle | None, ProcHandle | None, bool]


def spawn_support_processes() -> Procs:
    """Entry (:8337), data catalog (:8003), scan worker — all owned here.

    Returns the three process handles plus whether the entry was reused. An
    entry already on the API origin comes back as None so the caller will not
    terminate it. A reused entry is not disturbed: the console targets that
    port, so any running operator entry is the one the browser talks to — the
    reuse flag keeps that assumption visible in the evidence, and the
    in-page cross-origin probe in the flow flags a reused entry that cannot
    serve the sources routes.
    """
    entry_reused = _tcp_open(ENTRY_PORT)
    entry_proc: subprocess.Popen[Any] | None = None
    if entry_reused:
        print(f"reusing entry already listening on :{ENTRY_PORT}", flush=True)
    else:
        entry_proc, _ = cs.spawn_entry(ENTRY_PORT, cp=True, sources=True, extra_env=cs.SCAN_ENV)

    catalog_proc: subprocess.Popen[Any] | None = None
    worker_proc: subprocess.Popen[Any] | None = None
    if _tcp_open(CATALOG_PORT):
        print(f"reusing data catalog already listening on :{CATALOG_PORT}", flush=True)
    else:
        catalog_proc, catalog_log = _spawn_script("data-catalog", {"VS_ONTO_ENGINE_CATALOG_PORT": str(CATALOG_PORT)})
        probe = f"http://127.0.0.1:{CATALOG_PORT}/api/v1/catalogs/00000000-0000-4000-8000-000000000000"
        deadline = time.monotonic() + 30
        catalog_ready = False
        while time.monotonic() < deadline:
            if catalog_proc.poll() is not None:
                raise SystemExit(
                    f"data catalog exited early ({catalog_proc.returncode}):\n"
                    f"{catalog_log.read_text(errors='replace')[-2000:]}"
                )
            try:
                resp = cs._session.get(probe, timeout=3)
                # 404 (unknown id) proves the listener, ExtendDB and the datazone
                # path are wired; the probe id is deliberately not a real source.
                catalog_ready = resp.status_code == 404
                break
            except requests.RequestException:
                time.sleep(0.5)
        if not catalog_ready:
            raise SystemExit(f"data catalog not ready:\n{catalog_log.read_text(errors='replace')[-2000:]}")

    worker_proc, worker_log = _spawn_script("scan-worker")
    time.sleep(2)
    if worker_proc.poll() is not None:
        raise SystemExit(
            f"scan worker exited early ({worker_proc.returncode}):\n{worker_log.read_text(errors='replace')[-2000:]}"
        )
    return entry_proc, catalog_proc, worker_proc, entry_reused


# --- browser helpers (mirror tests/vs-native-jdbc-source/helpers.ts) --------


def page_id_token(page: Page) -> str:
    """The console session's OIDC id token — what the console's apiClient sends."""
    return page.evaluate(
        """() => {
            let idToken = '';
            for (const store of [window.sessionStorage, window.localStorage]) {
                for (const key of Object.keys(store)) {
                    try {
                        const user = JSON.parse(store.getItem(key) ?? 'null');
                        if (user && typeof user.id_token === 'string') idToken = user.id_token;
                    } catch { /* not an OIDC key */ }
                }
            }
            return idToken;
        }"""
    )


def page_fetch(page: Page, method: str, path: str, payload: dict | None = None) -> dict:
    """One authenticated console-API call from inside the page session."""
    return page.evaluate(
        """async ({method, origin, path, token, payload}) => {
            const headers = { Authorization: `Bearer ${token}` };
            if (payload) headers['Content-Type'] = 'application/json';
            const resp = await fetch(`${origin}${path}`, {
                method, headers, body: payload ? JSON.stringify(payload) : undefined,
            });
            const text = await resp.text();
            let body;
            try { body = JSON.parse(text); } catch { body = text.slice(0, 500); }
            return { status: resp.status, body };
        }""",
        {"method": method, "origin": API_ORIGIN, "path": path, "token": page_id_token(page), "payload": payload},
    )


def shot(page: Page, name: str) -> str:
    """Full-page screenshot into the evidence directory; returns the path."""
    path = EVIDENCE_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return path.name


def login_through_keycloak(page: Page, username: str) -> None:
    """The real Keycloak form, as the native console presents it."""
    if "/login" not in page.url:
        page.goto(f"{CONSOLE}/login")
    sign_in = page.get_by_role("button", name=re.compile("sign in", re.I)).first
    sign_in.wait_for(state="visible")
    sign_in.click()
    page.wait_for_url(re.compile("realms/coa-local-test"))
    page.get_by_role("textbox", name=re.compile("username|user name", re.I)).fill(username)
    page.get_by_role("textbox", name=re.compile("password", re.I)).fill(os.environ["COA_ONTO_LOCAL_TEST_PASSWORD"])
    page.get_by_role("button", name=re.compile("sign in|log in", re.I)).click()
    # Landed anywhere but the login/ authenticate screens means the session is in.
    page.wait_for_url(re.compile(r"^(?!.*(\/login|\/authenticate)).*$"), timeout=30_000)


def pick_select_option(page: Page, placeholder: str, option: str) -> None:
    page.get_by_text(placeholder).click()
    page.get_by_role("option", name=option).click()


# --- the flow ---------------------------------------------------------------


def run_browser_flow(entry_reused: bool) -> dict[str, Any]:
    """Create → scan → review → induce, all from the logged-in page session."""
    results: dict[str, Any] = {"entryReused": entry_reused}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(20_000)
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

        login_through_keycloak(page, STEWARD)
        step("login-steward", True, user=STEWARD)

        # Cross-origin probe from the real page session: the console calls
        # :8337 from :5173, so this exercises the same CORS preflight the
        # wizard's POST needs — failing here pinpoints entry/CORS trouble
        # before the wizard runs.
        probe = page_fetch(page, "GET", f"/namespaces/{NS_A}/sources")
        step(
            "page-cross-origin-read",
            probe["status"] == 200,
            status=probe["status"],
            body=probe["body"] if probe["status"] != 200 else None,
        )

        # Network diagnostics, dumped only on failure so a green run stays
        # quiet: every request touching /sources, requests that failed below
        # the HTTP layer (CORS preflight, connection refused), page errors.
        traffic: list[str] = []
        failed_requests: list[str] = []
        page_errors: list[str] = []

        def _note_traffic(r: Any) -> None:
            if "/sources" in r.url:
                traffic.append(f"{r.request.method} {r.status} {urlparse(r.url).path}")

        page.on("response", _note_traffic)
        page.on("requestfailed", lambda r: failed_requests.append(f"{r.method} {urlparse(r.url).path} :: {r.failure}"))
        page.on("console", lambda m: page_errors.append(m.text[:300]) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(f"pageerror: {e}"))

        # Create through the native wizard (same selectors as the V01 spec).
        # wait_for_response (not a response listener + time.sleep loop): sync
        # Playwright only dispatches events inside its own API calls, so a
        # sleep-based wait never sees the create response arrive.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}/sources/connect")
        expect(page.get_by_text("Source type").first).to_be_visible()
        page.get_by_role("radio", name=re.compile("JDBC database")).check()
        page.get_by_role("button", name="Next").click()

        source_name = f"vsjdbc-ui-{random.randrange(16**8):08x}"
        page.get_by_placeholder("My JDBC Database").fill(source_name)
        pick_select_option(page, "Select an engine", "PostgreSQL")
        page.get_by_placeholder("db.example.com").fill("127.0.0.1")
        page.locator('input[inputmode="numeric"]').fill("15432")
        page.get_by_placeholder("my_database").fill("pc_insurance")
        page.get_by_placeholder("arn:aws:secretsmanager:...").fill(SECRET_ARN)
        results["screenshot_form"] = shot(page, "v61-01-form")

        page.get_by_role("button", name="Next").click()
        enrichment = page.get_by_role("checkbox", name=re.compile("Enable AI metadata enrichment", re.I))
        expect(enrichment).to_be_checked()
        enrichment.uncheck()
        expect(enrichment).not_to_be_checked()
        page.get_by_role("button", name="Next").click()

        expect(page.get_by_text(re.compile("Review and connect", re.I)).first).to_be_visible()
        results["screenshot_review"] = shot(page, "v61-02-review")
        try:
            # expect_response must wrap the click so the event can not slip
            # between registering the wait and submitting.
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
        except TimeoutError as exc:
            results["screenshot_after_connect"] = shot(page, "v61-02b-after-connect")
            step(
                "ui-create-jdbc-source",
                False,
                error="console never issued POST /namespaces/{ns}/sources",
                detail=str(exc),
                traffic=traffic[-20:],
                failedRequests=failed_requests[-10:],
                pageErrors=page_errors[-10:],
            )
        create_body = create.json()
        source_id = str(create_body.get("sourceId") or "")
        step(
            "ui-create-jdbc-source",
            create.status == 202 and bool(source_id),
            status=create.status,
            sourceId=source_id,
            sourceName=source_name,
        )
        results["sourceId"] = source_id
        results["name"] = source_name

        page.wait_for_url(re.compile(f"/sources/{source_id}$"), timeout=30_000)

        # Wait for the local scan worker to advance the source to review.
        detail: dict = {}
        deadline = time.monotonic() + SCAN_TIMEOUT_S
        while time.monotonic() < deadline:
            detail = page_fetch(page, "GET", f"/namespaces/{NS_A}/sources/{source_id}")["body"]
            status = str(detail.get("status") or "")
            if status == "PENDING_REVIEW":
                break
            if status in {"SCAN_FAILED", "FAILED"}:
                step("scan-completed", False, status=status, detail=detail)
            time.sleep(2)
        discovered = int(((detail.get("databaseDetails") or {}).get("tablesDiscovered")) or 0)
        step(
            "scan-completed-pending-review",
            detail.get("status") == "PENDING_REVIEW" and discovered == len(APPROVED_TABLES),
            status=detail.get("status"),
            tablesDiscovered=discovered,
        )

        # The detail page mounted at create time; it does not auto-refresh
        # when the background scan lands, so reload before reading rows.
        page.reload()
        page.wait_for_load_state()
        print(f"progress: {time.strftime('%H:%M:%S')} reloaded detail page", flush=True)

        # Review every discovered table through the detail page's checkboxes.
        try:
            for table in APPROVED_TABLES:
                print(f"progress: {time.strftime('%H:%M:%S')} reviewing {table}", flush=True)
                # Match the full cell text, not a \b table-name regex: Cloudscape
                # puts no separator between cells in textContent, so "public.Claim"
                # + "public" becomes "public.Claimpublic" and \bClaim\b fails.
                row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=f"public.{table}", exact=True))
                expect(row).to_be_visible(timeout=30_000)
                row.get_by_role("checkbox").check()
        except Exception:
            # The rows the page actually rendered are the diagnostic — dump
            # them plus a screenshot before the failure escapes.
            shot(page, "v61-03b-review-failure")
            rendered_rows = [
                " | ".join(cell.strip() for cell in row.all_inner_texts())[:200]
                for row in page.get_by_role("row").all()
            ]
            print(f"review rows rendered: {rendered_rows}", flush=True)
            print(f"page url: {page.url}", flush=True)
            raise
        results["screenshot_selected"] = shot(page, "v61-03-selected")
        page.get_by_role("button", name="Approve selected").click()
        print(f"progress: {time.strftime('%H:%M:%S')} approved tables via detail page", flush=True)

        deadline = time.monotonic() + 60
        approved = -1
        while time.monotonic() < deadline:
            detail = page_fetch(page, "GET", f"/namespaces/{NS_A}/sources/{source_id}")["body"]
            approved = int(((detail.get("databaseDetails") or {}).get("tablesApproved")) or 0)
            if approved == len(APPROVED_TABLES):
                break
            time.sleep(2)
        step("ui-review-all-tables-approved", approved == len(APPROVED_TABLES), tablesApproved=approved)
        page.reload()
        page.wait_for_load_state()
        results["screenshot_approved"] = shot(page, "v61-04-approved")
        results["approvedTables"] = APPROVED_TABLES

        # The native induction modal documents the selector boundary: only
        # APPROVED/COMPLETED sources are offered, and this one is PENDING_REVIEW.
        page.goto(f"{CONSOLE}/namespaces/{NS_A}/ontology")
        page.get_by_role("button", name="Start induction").click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        modal_listed = False
        try:
            page.get_by_text("Select data sources").click()
            expect(page.get_by_role("option", name=source_name)).to_be_visible(timeout=2_000)
            modal_listed = True
        except Exception:
            modal_listed = False
        finally:
            page.keyboard.press("Escape")
        results["inductionModalListedSource"] = modal_listed
        results["screenshot_induction_modal"] = shot(page, "v61-05-induction-modal")
        step(
            "induction-modal-boundary-recorded",
            True,
            modalListedSource=modal_listed,
            note="PENDING_REVIEW sources are not offered by the native selector; see manifest",
        )
        try:
            dialog.get_by_role("button", name="Cancel").click()
        except Exception:
            page.keyboard.press("Escape")

        # Trigger induction with the same request the native button issues.
        induced = page_fetch(
            page,
            "POST",
            f"/namespaces/{NS_A}/induce",
            {
                "datasource_ids": [source_id],
                "ontology_uri_prefix": INDUCED_PREFIX,
                "namespace": NS_A,
                "strategy": "table_to_ontology",
            },
        )
        job = induced.get("body") or {}
        job_id = str(job.get("job_id") or "")
        step(
            "induce-request-accepted",
            induced["status"] in (200, 202) and bool(job_id),
            status=induced["status"],
            jobId=job_id,
            error=job.get("error"),
        )
        results["jobId"] = job_id
        print(f"progress: {time.strftime('%H:%M:%S')} induction job accepted id={job_id}", flush=True)

        report: dict = {}
        deadline = time.monotonic() + INDUCTION_TIMEOUT_S
        polls = 0
        while time.monotonic() < deadline:
            polled = page_fetch(page, "GET", f"/namespaces/{NS_A}/induce/jobs/{job_id}")["body"]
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
            time.sleep(2)
        step(
            "induction-completed",
            report.get("status") == "completed",
            reportKeys=sorted(k for k in report if k != "report"),
        )

        proposal = page_fetch(page, "GET", f"/namespaces/{NS_A}/proposals/{job_id}")["body"]
        turtle = proposal.get("ontology_turtle")
        if not turtle and proposal.get("ontology_url"):
            turtle = cs._session.get(str(proposal["ontology_url"]), timeout=30).text
        step("proposal-readable", bool(turtle), proposalId=str(proposal.get("proposal_id") or ""))
        results["proposalId"] = str(proposal.get("proposal_id") or "")

        # The 1:1 check: induced classes ↔ approved tables, by physical name.
        graph = rdflib.Graph().parse(data=str(turtle), format="turtle")
        labels = set()
        for subject in graph.subjects(RDF.type, OWL.Class):
            if str(subject).startswith(INDUCED_PREFIX):
                label = graph.value(subject, RDFS.label)
                labels.add(str(label) if label is not None else str(subject).rsplit("#", 1)[-1])
        metadata = proposal.get("metadata") or {}
        datasource_ids = [str(d) for d in (metadata.get("datasource_ids") or [])]
        results["proposalClassLabels"] = sorted(labels)
        results["proposalMetadata"] = {
            "datasource_ids": datasource_ids,
            "tables_processed": metadata.get("tables_processed"),
            "novel_tables_count": metadata.get("novel_tables_count"),
            "induction_strategy": metadata.get("induction_strategy"),
        }
        step(
            "proposal-classes-match-approved-tables-1to1",
            labels == set(APPROVED_TABLES),
            classes=sorted(labels),
            approved=APPROVED_TABLES,
        )
        step(
            "proposal-reads-real-source-not-fixture",
            datasource_ids == [source_id]
            and metadata.get("tables_processed") == len(APPROVED_TABLES)
            and metadata.get("novel_tables_count") == len(APPROVED_TABLES)
            and all("mock" not in d.lower() for d in datasource_ids),
            datasource_ids=datasource_ids,
            tablesProcessed=metadata.get("tables_processed"),
        )

        page.goto(f"{CONSOLE}/namespaces/{NS_A}/ontology/proposals/{job_id}")
        page.wait_for_load_state()
        first_class = sorted(labels)[0]
        expect(page.get_by_text(first_class).first).to_be_visible(timeout=30_000)
        results["screenshot_proposal"] = shot(page, "v61-06-proposal")
        step("proposal-page-renders-classes", True, firstClass=first_class)

        browser.close()
    return results


def _finish(exit_code: int) -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {
        "case": "6.1 verify_ui_jdbc_source",
        "change": "vs-jdbc-source-local",
        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "namespace": NS_A,
        "user": STEWARD,
        "apiOrigin": API_ORIGIN,
        "catalogPort": CATALOG_PORT,
        "steps": STEPS,
        "passed": all(s["ok"] for s in STEPS) and exit_code == 0,
    }
    merged = {**manifest, **{k: v for k, v in _finish_results.items()}}
    path = EVIDENCE_DIR / "verify-ui-jdbc-source.json"
    path.write_text(json.dumps(merged, indent=2, default=str) + "\n")
    print(f"manifest: {path}", flush=True)
    return exit_code


_finish_results: dict[str, Any] = {}


def _note_signal(signum: int, _frame: Any) -> None:
    """Surface caught signals: a silent SIGTERM death is indistinguishable
    from a crash otherwise, and this still writes the manifest via main()."""
    print(f"signal: {signum} caught", flush=True)
    raise SystemExit(128 + signum)


for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(_sig, _note_signal)


def main() -> int:
    preflight()
    entry_proc, catalog_proc, worker_proc, entry_reused = spawn_support_processes()
    try:
        _finish_results.update(run_browser_flow(entry_reused))
        return _finish(0)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        return _finish(code)
    finally:
        for proc in (worker_proc, catalog_proc, entry_proc):
            if proc is None:
                continue
            _terminate_group(proc)


if __name__ == "__main__":
    sys.exit(main())
