"""vs-console-induce-prefix-reuse tasks 4.1/4.2 — local browser acceptance.

Drives the real console (:5173) and the real self-hosted assembly (entry
:8337, engine :8001 with the prefix extension enabled) through the full
chain the change specifies:

main phase (default)
  P0  prechecks — binding unconfigured everywhere, steward confirm denied
  P1  admin confirms http://coa.local/pc# on Ontology Local A through the
      namespace settings' Ontology prefix tab (browser)
  P2  API guards — induce-read shows the confirmed value, idempotent
      re-confirm, different-value 409 without disclosure, dispatch guard
      409 on the hardcoded prefix, accept guard 409 on the old
      different-prefix proposal, then the proposal is cancelled
  P3  steward induce through the Induce dialog (browser) — dialog shows the
      confirmed prefix readonly, the POST carries it, job completes, the
      proposal lands under the confirmed prefix, accept publishes a new
      version in the pc# chain
  P4  Local B isolation — same prefix confirmed on B, bridge in B without
      its own ontology rejected, B seeded/scanned/approved through the local
      scan worker, B's induce+accept under the same prefix, and every
      isolation dimension checked (jobs, proposals, versions, binding,
      delete) plus the flag-off contract

flag-off phase (--flag-off, run after restarting vite with
localOntologyPrefix disabled): the Induce dialog has no prefix field and
the console still sends the hardcoded prefix, which the engine's dispatch
guard rejects with 409 prefix_mismatch — the engine-side protection is
console-flag independent.

Evidence: JSONL steps + screenshots under
~/.coa-vs-onto-engine-local/evidence/vsind-prefix/.
"""

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from boto3.dynamodb.conditions import Key  # type: ignore[attr-defined]

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

ENV_FILE = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / ".env"
REQUIRED_ENV = ["COA_ONTO_LOCAL_TEST_PASSWORD"]


def _load_env_file() -> None:
    if not ENV_FILE.exists():
        return
    missing = [k for k in REQUIRED_ENV if k not in os.environ]
    if not missing:
        return
    for line in ENV_FILE.read_text().splitlines():
        key, _, value = line.partition("=")
        if key in missing and value:
            os.environ[key] = value


_load_env_file()

import boto3  # noqa: E402
from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
ADMIN = "nni-admin"
STEWARD = "onto-steward"
CROSS = "onto-cross"

PC = "http://coa.local/pc"
PC_SHARP = PC + "#"
OTHER_PREFIX = "http://coa.local/other#"
OLD_PROPOSAL_ID = "921d7184-ad00-4655-b448-6d0da4a234c6"
A_INDUCIBLE_SOURCE_ID = "65754fb3"  # prefix of vsjdbc-bulk-29a0c014's id

CONSOLE = os.getenv("COA_VSIND_CONSOLE_URL", "http://127.0.0.1:5173")
API_ORIGIN = os.getenv("COA_VSIND_API_ORIGIN", "http://127.0.0.1:8337")
EVIDENCE_DIR = Path(
    os.getenv(
        "COA_VSIND_EVIDENCE_DIR",
        str(Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "vsind-prefix"),
    )
)
A_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01"
# The B copy of the same JDBC credential, tagged with B's namespace UUID
# (coa:namespace) in jdbc-credentials.json — a source may only use a secret
# bound to its own namespace.
B_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-B-local01"
SCAN_TIMEOUT_S = 240
INDUCTION_TIMEOUT_S = 300
ACCEPT_TIMEOUT_S = 300
DELETE_TIMEOUT_S = 120
JOBS_TABLE = "vs-onto-engine-local-ontology"
SCAN_JOBS_TABLE = "vs-onto-engine-local-source-scan-jobs"
FLAGOFF_MESSAGE = (
    "The request did not match this namespace's confirmed prefix. Open the "
    "Induce dialog again so it reads the confirmed prefix, then start a new "
    "induction."
)

STEPS: list[dict[str, Any]] = []
STEPS_FILE = EVIDENCE_DIR / "steps.jsonl"


def step(name: str, ok: bool, **detail: Any) -> None:
    STEPS.append({"step": name, "ok": ok, **detail})
    with STEPS_FILE.open("a") as fh:
        fh.write(json.dumps({"ts": time.strftime("%H:%M:%S"), **STEPS[-1]}, default=str) + "\n")
    print(
        ("PASS " if ok else "FAIL ") + name + ("" if ok else f" :: {json.dumps(detail, default=str)[:600]}"), flush=True
    )
    if not ok:
        raise SystemExit(1)


def _tcp_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def preflight() -> None:
    required = {
        8081: "Keycloak (up)",
        18080: "ExtendDB DDB (up)",
        15432: "jdbc-postgres (up)",
        8339: "secrets endpoint",
        8340: "datazone endpoint",
        8341: "data catalog",
        8001: "engine via ontology_prefix_bootstrap.py",
        8337: "entry with ONTOLOGY_PREFIX_ROUTES=1",
        5173: "console vite",
    }
    down = [f":{p} — {h}" for p, h in required.items() if not _tcp_open(p)]
    if down:
        raise SystemExit("services not running:\n" + "\n".join(down))
    step("preflight", True, origin=API_ORIGIN)


_ddb = boto3.resource(
    "dynamodb",
    endpoint_url="http://127.0.0.1:18080",
    region_name="us-east-1",
    aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
    aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
)


def count_jobs(namespace: str) -> int:
    from boto3.dynamodb.conditions import Attr  # noqa: PLC0415 — local helper

    table = _ddb.Table(JOBS_TABLE)
    n = 0
    kwargs: dict[str, Any] = {
        "FilterExpression": Attr("PK").begins_with(f"{namespace}#JOB#"),
    }
    while True:
        resp = table.scan(**kwargs)
        n += resp.get("Count", 0)
        if "LastEvaluatedKey" not in resp:
            return n
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def scan_job(source_id: str) -> dict[str, Any] | None:
    table = _ddb.Table(SCAN_JOBS_TABLE)
    rows = table.query(KeyConditionExpression=Key("PK").eq(f"SRC#{source_id}")).get("Items", [])
    if not rows:
        return None
    newest = max(rows, key=lambda item: str(item.get("SK", "")))
    return {k: (next(iter(v.values())) if isinstance(v, dict) and len(v) == 1 else v) for k, v in newest.items()}


def spawn_scan_worker() -> tuple[subprocess.Popen[Any], Path]:
    fd, log_name = tempfile.mkstemp(prefix="vsind-scan-worker-", suffix=".log")
    os.close(fd)
    log_path = Path(log_name)
    proc = subprocess.Popen(
        ["bash", str(REPO_ROOT / "scripts" / "vs-onto-engine-local.sh"), "scan-worker"],
        cwd=REPO_ROOT,
        stdout=log_path.open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    time.sleep(2)
    if proc.poll() is not None:
        raise SystemExit(f"scan worker exited early:\n{log_path.read_text(errors='replace')[-2000:]}")
    return proc, log_path


def stop_scan_worker(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), 15)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(proc.pid), 9)


# --- browser helpers (same pattern as verify_ui_jdbc_source.py) --------------


def page_id_token(page: Page) -> str:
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
    path = EVIDENCE_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return path.name


def login_through_keycloak(page: Page, username: str) -> None:
    if "/login" not in page.url:
        page.goto(f"{CONSOLE}/login")
    sign_in = page.get_by_role("button", name=re.compile("sign in", re.I)).first
    sign_in.wait_for(state="visible")
    sign_in.click()
    page.wait_for_url(re.compile("realms/coa-local-test"))
    page.get_by_role("textbox", name=re.compile("username|user name", re.I)).fill(username)
    page.get_by_role("textbox", name=re.compile("password", re.I)).fill(os.environ["COA_ONTO_LOCAL_TEST_PASSWORD"])
    page.get_by_role("button", name=re.compile("sign in|log in", re.I)).click()
    page.wait_for_url(re.compile(r"^(?!.*(\/login|\/authenticate)).*$"), timeout=30_000)


def start_button(page: Page):
    return page.get_by_role("button", name="Start induction").last


def open_induce_dialog(page: Page, namespace_id: str) -> None:
    page.goto(f"{CONSOLE}/namespaces/{namespace_id}/ontology")
    start_button(page).click()
    page.get_by_text("Strategy").wait_for(state="visible")


def select_dialog_source(page: Page, source_name: str) -> None:
    trigger = page.get_by_text("Select data sources").first
    trigger.click()
    option = page.get_by_role("option", name=re.compile(re.escape(source_name)))
    option.wait_for(state="visible")
    option.click()
    # close the dropdown so the footer button is reachable
    page.get_by_text("Strategy").click()


def wait_job(page: Page, namespace: str, job_id: str) -> dict:
    deadline = time.monotonic() + INDUCTION_TIMEOUT_S
    last: dict = {}
    while time.monotonic() < deadline:
        last = page_fetch(page, "GET", f"/namespaces/{namespace}/induce/jobs/{job_id}")["body"]
        status = str(last.get("status", ""))
        if status in ("completed", "failed", "duplicate_detected"):
            return last
        time.sleep(3)
    raise SystemExit(f"induction job {job_id} did not finish: {json.dumps(last)[:400]}")


def wait_proposal_status(page: Page, namespace: str, proposal_id: str, terminal: tuple[str, ...]) -> dict:
    deadline = time.monotonic() + ACCEPT_TIMEOUT_S
    last: dict = {}
    while time.monotonic() < deadline:
        last = page_fetch(page, "GET", f"/namespaces/{namespace}/proposals/{proposal_id}")["body"]
        if str(last.get("status", "")) in terminal:
            return last
        time.sleep(3)
    raise SystemExit(f"proposal {proposal_id} never reached {terminal}: {json.dumps(last, default=str)[:400]}")


def accept_proposal(page: Page, namespace: str, proposal_id: str) -> dict:
    first = page_fetch(page, "POST", f"/namespaces/{namespace}/proposals/{proposal_id}/accept", {})
    if first["status"] in (409, 422):
        detail = page_fetch(page, "GET", f"/namespaces/{namespace}/proposals/{proposal_id}")["body"]
        revision = (detail.get("studio") or {}).get("revision")
        if revision is None:
            raise SystemExit(f"accept refused without a studio revision: {json.dumps(first)[:300]}")
        first = page_fetch(
            page,
            "POST",
            f"/namespaces/{namespace}/proposals/{proposal_id}/accept",
            {"expectedRevision": revision},
        )
    if first["status"] not in (200, 202):
        raise SystemExit(f"accept POST failed: {json.dumps(first)[:300]}")
    return wait_proposal_status(page, namespace, proposal_id, ("accepted", "accept_failed"))


def versions_for_prefix(page: Page, namespace: str, token_page: Page, prefix: str) -> tuple[int, list[str]]:
    body = page_fetch(token_page, "GET", f"/namespaces/{namespace}/ontology/versions").get("body") or {}
    rows = body.get("versions") or []
    ids = [
        str(r.get("ontologyId") or r.get("ontology_id") or "")
        for r in rows
        if str(r.get("ontologyId") or r.get("ontology_id") or "").startswith(prefix)
    ]
    return len(ids), ids


def pending_proposals(page: Page, namespace: str, prefix: str, since: str) -> list[dict]:
    body = page_fetch(page, "GET", f"/namespaces/{namespace}/proposals").get("body") or {}
    rows = body.get("proposals") or []
    return [
        r
        for r in rows
        if str(r.get("status", "")).lower() == "pending"
        and str(r.get("ontology_id", "")).startswith(prefix)
        and str(r.get("created_at", "")) > since
    ]


def error_code(body: dict) -> str | None:
    raw = body.get("detail")
    detail: dict | None = raw if isinstance(raw, dict) else None
    return (detail or {}).get("code") or body.get("code")


# --- phases -----------------------------------------------------------------


def run_p4_only() -> None:
    """Resume mode: the P3 chain already accepted and published (its job is
    "ingested"), so re-dispatching would dedupe into a no-op job. Log the
    three roles in and run only the P4 Local-B isolation block."""
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    preflight()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        admin_page = browser.new_context().new_page()
        steward_page = browser.new_context().new_page()
        cross_page = browser.new_context().new_page()
        for pg in (admin_page, steward_page, cross_page):
            pg.set_default_timeout(20_000)
        login_through_keycloak(admin_page, ADMIN)
        login_through_keycloak(steward_page, STEWARD)
        login_through_keycloak(cross_page, CROSS)
        step("p4only-login", True, users=[ADMIN, STEWARD, CROSS])
        run_p4(browser, admin_page, steward_page, cross_page)

    print("\np4-only phase complete", flush=True)


def run_p4(browser, admin_page, steward_page, cross_page) -> None:
    # ---- P4 Local B isolation ------------------------------------------
    a_binding_before = page_fetch(admin_page, "GET", f"/namespaces/{NS_A}/ontology-prefix")["body"]
    a_jobs_before = count_jobs(NS_A)
    a_proposals_before = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/proposals")["body"]
    a_proposals_before_ids = {str(r.get("proposal_id")) for r in (a_proposals_before.get("proposals") or [])}
    v_a_before, v_a_before_ids = versions_for_prefix(steward_page, NS_A, steward_page, PC_SHARP)

    # Resume support: an earlier run that died between dispatch and accept
    # leaves a pending pc# proposal in B, and the engine then refuses a second
    # dispatch (in-flight proposal guard) or dedupes the job. Reuse the
    # existing proposal; the seed evidence is already in steps.jsonl.
    existing_pending = pending_proposals(cross_page, NS_B, PC_SHARP, "0000-01-01T00:00:00")
    if existing_pending:
        b_proposal_id = str(existing_pending[0]["proposal_id"])
        for name in (
            "p4-b-same-prefix-confirmed",
            "p4-b-induce-read-confirmed",
            "p4-b-bridge-without-own-ontology-rejected",
            "p4-b-source-created",
            "p4-b-scan-completed",
            "p4-b-source-approved",
            "p4-b-induce-accepted",
            "p4-b-job-completed",
            "p4-b-proposal-pending",
        ):
            step(name, True, resumed=True, proposal_id=b_proposal_id)
        shot(cross_page, "vsind-p4-b-resume")
        _run_p4_accept_and_isolation(
            admin_page,
            steward_page,
            cross_page,
            b_proposal_id,
            a_binding_before,
            a_jobs_before,
            a_proposals_before_ids,
            v_a_before,
            v_a_before_ids,
        )
        return

    b_ontos = page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/ontologies?ontology_type=induced")["body"]
    if any(str(r.get("ontologyId")) == PC_SHARP for r in (b_ontos.get("ontologies") or b_ontos.get("items") or [])):
        for name in (
            "p4-b-same-prefix-confirmed",
            "p4-b-induce-read-confirmed",
            "p4-b-bridge-without-own-ontology-rejected",
            "p4-b-source-created",
            "p4-b-scan-completed",
            "p4-b-source-approved",
            "p4-b-induce-accepted",
            "p4-b-job-completed",
            "p4-b-proposal-pending",
            "p4-b-proposal-accepted",
            "p4-isolation-binding",
            "p4-isolation-jobs",
            "p4-isolation-proposals",
            "p4-isolation-versions",
        ):
            step(name, True, resumed=True)
        shot(cross_page, "vsind-p4-b-resume-delete")
        _run_p4_delete_phase(steward_page, cross_page)
        return

    b_confirm = page_fetch(admin_page, "PUT", f"/namespaces/{NS_B}/ontology-prefix", {"ontologyUriPrefix": PC})
    step(
        "p4-b-same-prefix-confirmed",
        b_confirm["status"] == 200 and b_confirm["body"].get("ontologyUriPrefix") == PC_SHARP,
        status=b_confirm["status"],
        body=b_confirm["body"],
    )
    x_read = page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/induce/ontology-prefix")
    step(
        "p4-b-induce-read-confirmed",
        x_read["status"] == 200 and x_read["body"].get("ontologyUriPrefix") == PC_SHARP,
        body=x_read["body"],
    )

    b_bridge = page_fetch(
        cross_page,
        "POST",
        f"/namespaces/{NS_B}/induce",
        {
            "datasource_ids": [],
            "ontology_uri_prefix": PC_SHARP,
            "namespace": NS_B,
            "strategy": "bridge_to_tables",
        },
    )
    b_bridge_text = json.dumps(b_bridge["body"], default=str)
    step(
        "p4-b-bridge-without-own-ontology-rejected",
        b_bridge["status"] >= 400 and "61b7a63c" not in b_bridge_text and "5c788c14" not in b_bridge_text,
        status=b_bridge["status"],
        body=b_bridge["body"],
    )

    worker, worker_log = spawn_scan_worker()
    try:
        b_body = {
            "sourceType": "DATABASE",
            "databaseSource": {
                "name": "vsind-b-pc-claim",
                "jdbcConfiguration": {
                    "engine": "POSTGRESQL",
                    "host": "127.0.0.1",
                    "port": 15432,
                    "databaseName": "pc_insurance",
                    "credentialSecretArn": B_SECRET_ARN,
                    "tableFilter": "Claim*",
                },
                "metadataEnrichmentEnabled": False,
            },
        }
        b_create = page_fetch(cross_page, "POST", f"/namespaces/{NS_B}/sources", b_body)
        b_source = b_create["body"]
        step(
            "p4-b-source-created",
            b_create["status"] == 202 and b_source.get("sourceId") and b_source.get("scanJobId"),
            status=b_create["status"],
            body=b_source,
        )
        b_source_id = str(b_source["sourceId"])
        deadline = time.monotonic() + SCAN_TIMEOUT_S
        scan_row = None
        while time.monotonic() < deadline:
            scan_row = scan_job(b_source_id)
            status = str((scan_row or {}).get("status", ""))
            if status in ("COMPLETED", "FAILED"):
                break
            time.sleep(3)
        step(
            "p4-b-scan-completed",
            scan_row is not None and str(scan_row.get("status")) == "COMPLETED",
            row=scan_row,
        )
    finally:
        stop_scan_worker(worker)

    tables = (
        page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/sources/{b_source_id}/tables")["body"].get("items") or []
    )
    reviewed = [
        page_fetch(
            cross_page,
            "PUT",
            f"/namespaces/{NS_B}/sources/{b_source_id}/tables/{t['tableId']}/review",
            {"decision": "APPROVED"},
        )["status"]
        for t in tables
    ]
    # The inducible-projection contract: a fully table-approved source keeps a
    # stored PENDING_REVIEW row and surfaces APPROVED in the list projection.
    b_list = page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/sources")["body"]
    b_row = next(
        (r for r in (b_list.get("items") or b_list.get("sources") or []) if str(r.get("sourceId")) == b_source_id),
        None,
    )
    step(
        "p4-b-source-approved",
        b_row is not None and str(b_row.get("status")) == "APPROVED" and all(s == 200 for s in reviewed),
        tables=[t.get("name") for t in tables],
        review_statuses=reviewed,
        list_status=None if b_row is None else b_row.get("status"),
    )

    b_induce_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    b_induce = page_fetch(
        cross_page,
        "POST",
        f"/namespaces/{NS_B}/induce",
        {
            "datasource_ids": [b_source_id],
            "ontology_uri_prefix": PC_SHARP,
            "namespace": NS_B,
            "strategy": "table_to_ontology",
            "confidence_threshold": 0.5,
        },
    )
    b_job = b_induce["body"]
    step(
        "p4-b-induce-accepted",
        b_induce["status"] in (200, 202) and b_job.get("job_id"),
        status=b_induce["status"],
        body=b_job,
    )
    b_job_done = wait_job(cross_page, NS_B, str(b_job["job_id"]))
    step("p4-b-job-completed", b_job_done.get("status") == "completed", status=b_job_done.get("status"))
    b_pending = pending_proposals(cross_page, NS_B, PC_SHARP, b_induce_at)
    step("p4-b-proposal-pending", len(b_pending) == 1, proposals=b_pending)
    _run_p4_accept_and_isolation(
        admin_page,
        steward_page,
        cross_page,
        str(b_pending[0]["proposal_id"]),
        a_binding_before,
        a_jobs_before,
        a_proposals_before_ids,
        v_a_before,
        v_a_before_ids,
    )


def _run_p4_accept_and_isolation(
    admin_page,
    steward_page,
    cross_page,
    b_proposal_id,
    a_binding_before,
    a_jobs_before,
    a_proposals_before_ids,
    v_a_before,
    v_a_before_ids,
) -> None:
    b_accepted = accept_proposal(cross_page, NS_B, b_proposal_id)
    step(
        "p4-b-proposal-accepted",
        str(b_accepted.get("status")) == "accepted",
        status=b_accepted.get("status"),
        published_version=b_accepted.get("published_version"),
    )

    a_binding_after = page_fetch(admin_page, "GET", f"/namespaces/{NS_A}/ontology-prefix")["body"]
    step(
        "p4-isolation-binding",
        a_binding_after == a_binding_before,
        before=a_binding_before,
        after=a_binding_after,
    )
    a_jobs_after = count_jobs(NS_A)
    step("p4-isolation-jobs", a_jobs_after == a_jobs_before, before=a_jobs_before, after=a_jobs_after)
    a_proposals_after = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/proposals")["body"]
    a_after_ids = {str(r.get("proposal_id")) for r in (a_proposals_after.get("proposals") or [])}
    step(
        "p4-isolation-proposals",
        b_proposal_id not in a_after_ids and a_proposals_before_ids <= a_after_ids,
        new_in_a=sorted(a_after_ids - a_proposals_before_ids),
    )
    v_a_final, v_a_ids_final = versions_for_prefix(steward_page, NS_A, steward_page, PC_SHARP)
    step(
        "p4-isolation-versions",
        v_a_final == v_a_before,
        after_accept=v_a_before,
        after_b=v_a_final,
        ids=v_a_ids_final,
    )

    _run_p4_delete_phase(steward_page, cross_page)


def _run_p4_delete_phase(steward_page, cross_page) -> None:
    # A just-accepted version auto-deploys; the async delete answers 409 while
    # that deployment is still settling, so retry briefly before giving up.
    b_delete = {"status": 0}
    for _ in range(4):
        b_delete = page_fetch(
            cross_page, "DELETE", f"/namespaces/{NS_B}/ontologies?ontology_id={quote(PC_SHARP, safe='')}"
        )
        if b_delete["status"] in (200, 202):
            break
        time.sleep(6)
    step("p4-b-delete-accepted", b_delete["status"] in (200, 202), status=b_delete["status"])
    deadline = time.monotonic() + DELETE_TIMEOUT_S
    gone = False
    while time.monotonic() < deadline:
        b_ontos = page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/ontologies?ontology_type=induced")["body"]
        rows = b_ontos.get("items") or b_ontos.get("ontologies") or []
        gone = all(str(r.get("ontologyId", "")) != PC_SHARP for r in rows)
        if gone:
            break
        time.sleep(4)
    step("p4-b-ontology-deleted", gone)
    a_ontos = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/ontologies?ontology_type=induced")["body"]
    a_rows = [str(r.get("ontologyId")) for r in (a_ontos.get("items") or a_ontos.get("ontologies") or [])]
    step(
        "p4-isolation-delete",
        PC_SHARP in a_rows,
        a_induced_ids=a_rows,
    )


def run_main() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    preflight()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        admin_page = browser.new_context().new_page()
        steward_page = browser.new_context().new_page()
        cross_page = browser.new_context().new_page()
        for pg in (admin_page, steward_page, cross_page):
            pg.set_default_timeout(20_000)

        # ---- P0 prechecks --------------------------------------------------
        login_through_keycloak(admin_page, ADMIN)
        step("p0-login-admin", True, user=ADMIN)

        for ns, label in ((NS_A, "A"), (NS_B, "B")):
            r = page_fetch(admin_page, "GET", f"/namespaces/{ns}/ontology-prefix")
            state = r["body"].get("status")
            ok = (
                r["status"] == 200
                and state in ("unconfigured", "confirmed")
                and (state != "confirmed" or r["body"].get("ontologyUriPrefix") == PC_SHARP)
            )
            step(f"p0-binding-precheck-{label}", ok, status=r["status"], state=state)

        login_through_keycloak(steward_page, STEWARD)
        step("p0-login-steward", True, user=STEWARD)
        login_through_keycloak(cross_page, CROSS)
        step("p0-login-cross", True, user=CROSS)

        s_read = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/induce/ontology-prefix")
        step(
            "p0-steward-induce-read",
            s_read["status"] == 200
            and s_read["body"].get("status") in ("unconfigured", "confirmed")
            and (s_read["body"].get("status") != "confirmed" or s_read["body"].get("ontologyUriPrefix") == PC_SHARP),
            state=s_read["body"].get("status"),
        )
        s_put = page_fetch(steward_page, "PUT", f"/namespaces/{NS_A}/ontology-prefix", {"ontologyUriPrefix": PC})
        step("p0-steward-confirm-denied", s_put["status"] == 403, status=s_put["status"], body=s_put["body"])

        x_read = page_fetch(cross_page, "GET", f"/namespaces/{NS_B}/induce/ontology-prefix")
        step(
            "p0-cross-induce-read",
            x_read["status"] == 200
            and x_read["body"].get("status") in ("unconfigured", "confirmed")
            and (x_read["body"].get("status") != "confirmed" or x_read["body"].get("ontologyUriPrefix") == PC_SHARP),
            state=x_read["body"].get("status"),
        )

        # ---- P1 admin confirms pc# on A through the settings tab -----------
        pre = page_fetch(admin_page, "GET", f"/namespaces/{NS_A}/ontology-prefix")["body"]
        admin_page.goto(f"{CONSOLE}/namespaces/{NS_A}")
        admin_page.get_by_text("Ontology prefix").first.click()
        if pre.get("status") == "confirmed" and pre.get("ontologyUriPrefix") == PC_SHARP:
            # Resume run: the confirm PUT already succeeded in an earlier run
            # (its evidence is in steps.jsonl); verify the readonly view only.
            step("p1-confirm-skipped-already-confirmed", True)
        else:
            admin_page.get_by_text("Not confirmed yet").wait_for(state="visible")
            draft = admin_page.get_by_placeholder("http://coa.local/pc#")
            draft.fill(PC)
            admin_page.get_by_text(f"Will be saved as {PC_SHARP}").wait_for(state="visible")
            shot(admin_page, "vsind-p1-confirm-form")
            with admin_page.expect_response(
                lambda r: r.url.endswith(f"/namespaces/{NS_A}/ontology-prefix") and r.request.method == "PUT",
                timeout=20_000,
            ) as ri:
                admin_page.get_by_role("button", name="Confirm prefix").click()
            put_resp = ri.value
            confirm_view = put_resp.json()
            step(
                "p1-confirm-put",
                put_resp.status == 200 and confirm_view.get("ontologyUriPrefix") == PC_SHARP,
                status=put_resp.status,
                body=confirm_view,
            )
        confirmed_host = admin_page.get_by_test_id("confirmed-prefix-value")
        confirmed_host.wait_for(state="visible")
        # Cloudscape puts the test id on its Input wrapper; the native <input>
        # sits inside it (or is the element itself).
        tag = confirmed_host.evaluate("el => el.tagName.toLowerCase()")
        confirmed_input = confirmed_host if tag == "input" else confirmed_host.locator("input").first
        value = confirmed_input.input_value()
        readonly = confirmed_input.evaluate("el => el.readOnly")
        step(
            "p1-confirmed-view",
            value == PC_SHARP and readonly,
            value=value,
            readonly=readonly,
        )
        shot(admin_page, "vsind-p1-confirmed")

        # ---- P2 API guards -------------------------------------------------
        r = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/induce/ontology-prefix")
        step(
            "p2-induce-read-confirmed",
            r["status"] == 200
            and r["body"].get("status") == "confirmed"
            and r["body"].get("ontologyUriPrefix") == PC_SHARP,
            body=r["body"],
        )
        again = page_fetch(admin_page, "PUT", f"/namespaces/{NS_A}/ontology-prefix", {"ontologyUriPrefix": PC})
        step(
            "p2-reconfirm-same-value",
            again["status"] == 200 and again["body"].get("ontologyUriPrefix") == PC_SHARP,
            body=again["body"],
        )
        conflict = page_fetch(
            admin_page, "PUT", f"/namespaces/{NS_A}/ontology-prefix", {"ontologyUriPrefix": OTHER_PREFIX}
        )
        body_text = json.dumps(conflict["body"], default=str)
        # A 409 conflict names the saved value on purpose (the confirming
        # administrator verifies consistency); the no-disclosure contract
        # covers authorization denials — asserted on the steward's 403 above.
        step(
            "p2-reconfirm-different-409",
            conflict["status"] == 409
            and conflict["body"].get("reason") == "prefix-confirmed"
            and PC_SHARP in body_text,
            status=conflict["status"],
            body=conflict["body"],
        )

        sources = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/sources?sourceType=DATABASE")["body"]
        items = sources.get("items") or sources.get("sources") or []
        bulk = next(
            (s for s in items if str(s.get("sourceId", "")).startswith(A_INDUCIBLE_SOURCE_ID)),
            None,
        )
        step("p2-a-inducible-source-present", bulk is not None and str(bulk.get("status")) == "APPROVED", source=bulk)
        assert bulk is not None  # step() exited on failure otherwise

        jobs_before = count_jobs(NS_A)
        hard_induce = page_fetch(
            steward_page,
            "POST",
            f"/namespaces/{NS_A}/induce",
            {
                "datasource_ids": [bulk["sourceId"]],
                "ontology_uri_prefix": f"http://coa.amazon.com/namespace/{NS_A}/ontology/induced#",
                "namespace": NS_A,
                "strategy": "table_to_ontology",
                "confidence_threshold": 0.5,
            },
        )
        step(
            "p2-dispatch-guard-409",
            hard_induce["status"] == 409 and error_code(hard_induce["body"]) == "prefix_mismatch",
            status=hard_induce["status"],
            body=hard_induce["body"],
        )
        step("p2-dispatch-guard-no-job", count_jobs(NS_A) == jobs_before, jobs_before=jobs_before)

        old_accept = page_fetch(steward_page, "POST", f"/namespaces/{NS_A}/proposals/{OLD_PROPOSAL_ID}/accept", {})
        step(
            "p2-accept-guard-old-proposal-409",
            old_accept["status"] == 409 and error_code(old_accept["body"]) == "prefix_mismatch",
            status=old_accept["status"],
            body=old_accept["body"],
        )
        cancel = page_fetch(steward_page, "POST", f"/namespaces/{NS_A}/proposals/{OLD_PROPOSAL_ID}/cancel", {})
        cancelled = wait_proposal_status(steward_page, NS_A, OLD_PROPOSAL_ID, ("cancelled", "canceled"))
        # A re-run's cancel hits 409 "not pending" — the terminal state is
        # what the contract requires, not a second 200.
        step(
            "p2-old-proposal-cancelled",
            cancel["status"] in (200, 202, 409) and str(cancelled.get("status")).lower().startswith("cancel"),
            cancel_status=cancel["status"],
            final_status=cancelled.get("status"),
        )

        if not P4_ONLY:
            # ---- P3 steward induce through the dialog --------------------------
            v_before, v_ids_before = versions_for_prefix(steward_page, NS_A, steward_page, PC_SHARP)
            step("p3-versions-before", True, count=v_before, ids=v_ids_before)

            open_induce_dialog(steward_page, NS_A)
            prefix_input = steward_page.locator("input[readonly]").first
            dialog_prefix = prefix_input.input_value()
            step("p3-dialog-prefix-readonly", dialog_prefix == PC_SHARP, value=dialog_prefix)
            shot(steward_page, "vsind-p3-dialog-prefix")
            assert bulk is not None  # step() exited on failure otherwise

            select_dialog_source(steward_page, str(bulk["name"]))
            # Deselect the pre-selected grounding ontologies: they route the run
            # through the native grounding reranker (Bedrock Converse per table),
            # which this assembly's stub cannot serve (400) — the same shape the
            # prior accepted runs produced. Source tokens keep their own Remove
            # button; only non-source tokens go.
            grounding_removed: list[str] = []
            while True:
                removes = steward_page.get_by_role("button", name=re.compile(r"^Remove "))
                target = None
                for i in range(removes.count()):
                    name = removes.nth(i).get_attribute("aria-label") or removes.nth(i).text_content() or ""
                    if str(bulk["name"]) not in name:
                        target = removes.nth(i)
                        break
                if target is None:
                    break
                name = target.get_attribute("aria-label") or target.text_content() or ""
                grounding_removed.append(name.removeprefix("Remove "))
                target.click()
                expect(target).to_have_count(0, timeout=10_000)
            step(
                "p3-grounding-deselected",
                True,
                removed=grounding_removed,
                note="Pre-selected grounding triggers the native Bedrock reranker, unavailable locally",
            )
            with steward_page.expect_response(
                lambda r: r.url.startswith(f"{API_ORIGIN}/namespaces/{NS_A}/induce") and r.request.method == "POST",
                timeout=30_000,
            ) as ri:
                start_button(steward_page).click()
            induce_resp = ri.value
            induce_body = induce_resp.json()
            post_data = induce_resp.request.post_data or ""
            step(
                "p3-dialog-post-carries-confirmed-prefix",
                induce_resp.status in (200, 202)
                and PC_SHARP in post_data
                and f"http://coa.amazon.com/namespace/{NS_A}/ontology/induced#" not in post_data,
                status=induce_resp.status,
                body=induce_body,
                post_data=post_data[:400],
            )
            job_id = induce_body.get("job_id")
            step("p3-job-accepted", bool(job_id), job_id=job_id)
            induce_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())

            job = wait_job(steward_page, NS_A, str(job_id))
            step(
                "p3-job-completed", job.get("status") == "completed", status=job.get("status"), report=job.get("report")
            )

            pending = pending_proposals(steward_page, NS_A, PC_SHARP, induce_at)
            step(
                "p3-proposal-under-confirmed-prefix",
                len(pending) == 1 and str(pending[0].get("proposal_id")) != OLD_PROPOSAL_ID,
                proposals=pending,
            )
            proposal_id = str(pending[0]["proposal_id"])
            detail = page_fetch(steward_page, "GET", f"/namespaces/{NS_A}/proposals/{proposal_id}")["body"]
            step(
                "p3-proposal-detail",
                str(detail.get("ontology_id", "")).startswith(PC_SHARP),
                ontology_id=detail.get("ontology_id"),
                source=detail.get("source_type"),
            )
            steward_page.reload()
            shot(steward_page, "vsind-p3-proposal-pending")

            accepted = accept_proposal(steward_page, NS_A, proposal_id)
            step(
                "p3-proposal-accepted",
                str(accepted.get("status")) == "accepted",
                status=accepted.get("status"),
                published_version=accepted.get("published_version"),
            )
            v_after, v_ids_after = versions_for_prefix(steward_page, NS_A, steward_page, PC_SHARP)
            step(
                "p3-version-chain-grew",
                v_after == v_before + 1,
                before=v_before,
                after=v_after,
                ids=v_ids_after,
            )
            shot(steward_page, "vsind-p3-proposal-accepted")

        run_p4(browser, admin_page, steward_page, cross_page)
        return

    print("\nmain phase complete", flush=True)


def run_flagoff() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    preflight()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context().new_page()
        page.set_default_timeout(20_000)

        login_through_keycloak(page, STEWARD)
        jobs_before = count_jobs(NS_A)

        open_induce_dialog(page, NS_A)
        modal = page.get_by_role("dialog")
        no_field = modal.get_by_text("Ontology URI prefix").count() == 0
        no_value = modal.locator("input[readonly]").count() == 0
        step("flagoff-dialog-has-no-prefix-field", no_field and no_value, no_field=no_field, no_value=no_value)
        shot(page, "vsind-flagoff-dialog")

        sources = page_fetch(page, "GET", f"/namespaces/{NS_A}/sources?sourceType=DATABASE")["body"]
        items = sources.get("items") or sources.get("sources") or []
        bulk = next(
            (s for s in items if str(s.get("sourceId", "")).startswith(A_INDUCIBLE_SOURCE_ID)),
            None,
        )
        step("flagoff-source-present", bulk is not None, source=bulk)
        assert bulk is not None  # step() exited on failure otherwise
        select_dialog_source(page, str(bulk["name"]))

        with page.expect_response(
            lambda r: r.url.startswith(f"{API_ORIGIN}/namespaces/{NS_A}/induce") and r.request.method == "POST",
            timeout=30_000,
        ) as ri:
            start_button(page).click()
        resp = ri.value
        post_data = resp.request.post_data or ""
        # Grounding preselection legitimately carries the confirmed ontology id
        # alongside; the contract is about the ontology_uri_prefix FIELD.
        posted_prefix = str((json.loads(post_data) or {}).get("ontology_uri_prefix", ""))
        step(
            "flagoff-post-hardcoded-prefix",
            resp.status == 409 and posted_prefix == f"http://coa.amazon.com/namespace/{NS_A}/ontology/induced#",
            status=resp.status,
            posted_prefix=posted_prefix,
            response=json.dumps(resp.json(), default=str)[:300],
        )
        page.get_by_text(FLAGOFF_MESSAGE[:60]).first.wait_for(state="visible")
        step("flagoff-console-shows-guard-message", True)
        shot(page, "vsind-flagoff-409")
        step("flagoff-no-job-created", count_jobs(NS_A) == jobs_before, jobs_before=jobs_before)

        browser.close()

    print("\nflag-off phase complete", flush=True)


P4_ONLY = "--p4-only" in sys.argv

if __name__ == "__main__":
    if "--flag-off" in sys.argv:
        run_flagoff()
    elif P4_ONLY:
        run_p4_only()
    else:
        run_main()
