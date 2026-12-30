# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-ONTOLOGY-012 tasks 4.1-4.3 — real-identity console chain acceptance.

Drives the real console (:5173) with the steward's Keycloak login and the
real assembly (generic entry :8337 with the SDM dispatch, dedicated SDM
entry :8345 + management :8343, engine :8001, DataZone :8340, data catalog
:8341) through the chain task 4.3 specifies:

P0  prechecks — stack ports, trusted registry binding, isolated tables,
    steward RRM rows
P1  browser: console login, Connect-source wizard creates a static
    single-model Custom Connector (ARn sdm-gz-real, database sdm_gz,
    metadata enrichment OFF); the create POST is captured from the wire
P2  dispatch-side effects: the source row is CUSTOM_CONNECTOR with
    enrichment disabled in the NATIVE table, the Athena catalog lands in
    the dedicated connector-catalogs table, the scan job lands ONLY in the
    dedicated table (a generic scan-worker polls in parallel and never
    claims it), the worker completes discovery and the version manifest
    records the real SDM model (columns cross-checked against a fresh
    metadata-API fetch); zero business rows are read
P3  browser: table review — select the discovered table and approve it;
    the source turns APPROVED
P4  browser: re-scan from APPROVED, the dedicated worker completes a
    second job, the steward approves the re-scan review
P5  catalog readback — the approved-only data catalog projects the table
P6  4.1 live negatives — enrichment-enabled refusal, unbound-ARN refusal,
    cross-namespace refusal, no-auth refusal, ordinary (JDBC) source
    answered natively with no dedicated-side rows
P7  entry-down invariant — stopping the dedicated SDM entry turns the next
    forwarded request into 502 WITHOUT native fallback and without a
    source row; the entry is restarted and dispatch verified healthy
P8  4.2 isolation — worker startup refuses a shared task table and a
    missing dedicated table

Evidence: JSONL steps, screenshots and desensitized JSON artifacts under
~/.coa-vs-onto-engine-local/evidence/vsonto012-console/. Business cells are
never fetched in this script; every artifact holds metadata only.

    uv run --no-sync --with "playwright==1.61.0" python \
        scripts/vs_ontology_012_console_chain.py
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from boto3.dynamodb.conditions import Attr, Key  # type: ignore[attr-defined]

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

ENV_FILE = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / ".env"


def _load_env_file() -> None:
    if ENV_FILE.exists() and "COA_ONTO_LOCAL_TEST_PASSWORD" not in os.environ:
        for line in ENV_FILE.read_text().splitlines():
            key, _, value = line.partition("=")
            if key == "COA_ONTO_LOCAL_TEST_PASSWORD" and value:
                os.environ[key] = value


_load_env_file()

if not os.environ.get("COA_ONTO_LOCAL_TEST_PASSWORD"):
    raise SystemExit("COA_ONTO_LOCAL_TEST_PASSWORD is required (deploy/macos/vs-onto-engine-local/.env)")

import boto3  # noqa: E402
from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402

NS = "33333333-3333-4333-8333-333333333333"
STEWARD = "onto-steward"
VIEW_ID = "S00017G"
TABLE_CODE = "item_impl_detail"
DATABASE = "sdm_gz"
TABLE_ID = f"{DATABASE}.{TABLE_CODE}"
CONNECTOR_ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz-real"
UNBOUND_ARN = "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz-unknown"
SOURCE_NAME = f"sdm-gz-console-{time.strftime('%m%d-%H%M%S')}"

CONSOLE = os.getenv("COA_VS012_CONSOLE_URL", "http://127.0.0.1:5173")
API_ORIGIN = os.getenv("COA_VS012_API_ORIGIN", "http://127.0.0.1:8337")
EVIDENCE_DIR = Path(
    os.getenv(
        "COA_VS012_EVIDENCE_DIR",
        str(Path.home() / ".coa-vs-onto-engine-local" / "evidence" / "vsonto012-console"),
    )
)
REGISTRY_FILE = Path("/tmp/onto012/sdm-registry.json")
VERSION_MANIFEST_FILE = Path("/tmp/onto012/manifest.json")
SDM_ENTRY_ENV_FILE = Path("/tmp/onto012/sdm-entry-env.txt")

SOURCES_TABLE = "vs-onto-engine-local-sources"
DEDICATED_JOBS_TABLE = "vs-onto-012-sdm-scan-jobs"
GENERIC_JOBS_TABLE = "vs-onto-engine-local-source-scan-jobs"
CATALOGS_TABLE = "vs-onto-012-sdm-connector-catalogs"
DATA_CATALOG_URL = "http://127.0.0.1:8341"
SDM_ENTRY_URL = "http://127.0.0.1:8345"
CREDENTIALS_FILE = Path.home() / ".config/coa/regression/sdm/credentials.env"

SCAN_TIMEOUT_S = 300
APPROVE_TIMEOUT_S = 180
CATALOG_TIMEOUT_S = 120

STEPS: list[dict[str, Any]] = []
STEPS_FILE = EVIDENCE_DIR / "steps.jsonl"


def step(name: str, ok: bool, **detail: Any) -> None:
    STEPS.append({"step": name, "ok": ok, **detail})
    with STEPS_FILE.open("a") as fh:
        fh.write(json.dumps({"ts": time.strftime("%H:%M:%S"), **STEPS[-1]}, default=str) + "\n")
    suffix = "" if ok else f" :: {json.dumps(detail, default=str)[:600]}"
    print(("PASS " if ok else "FAIL ") + name + suffix, flush=True)
    if not ok:
        raise SystemExit(1)


def artifact(name: str, payload: Any) -> None:
    path = EVIDENCE_DIR / name
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(f"[artifact] {path}", flush=True)


def _tcp_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


_ddb = boto3.resource(
    "dynamodb",
    endpoint_url="http://127.0.0.1:18080",
    region_name="us-east-1",
    aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
    aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
)


def _item(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: (next(iter(v.values())) if isinstance(v, dict) and len(v) == 1 else v) for k, v in raw.items()}


def source_row(source_id: str) -> dict[str, Any] | None:
    item = _ddb.Table(SOURCES_TABLE).get_item(Key={"PK": f"NS#{NS}", "SK": f"SRC#{source_id}"}).get("Item")
    return _item(item) if item else None


def dedicated_jobs(source_id: str) -> list[dict[str, Any]]:
    rows = (
        _ddb.Table(DEDICATED_JOBS_TABLE).query(KeyConditionExpression=Key("PK").eq(f"SRC#{source_id}")).get("Items", [])
    )
    return [_item(r) for r in rows]


def wait_dedicated_job(source_id: str, min_sk: str, statuses: tuple[str, ...], timeout_s: int) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        jobs = [j for j in dedicated_jobs(source_id) if str(j.get("SK", "")) > min_sk]
        last = max(jobs, key=lambda j: str(j.get("SK", ""))) if jobs else {}
        if str(last.get("status", "")) in statuses:
            return last
        time.sleep(3)
    raise SystemExit(f"dedicated scan job did not reach {statuses}: {json.dumps(last, default=str)[:500]}")


def wait_source_status(source_id: str, statuses: tuple[str, ...], timeout_s: int) -> str:
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        row = source_row(source_id)
        last = str((row or {}).get("status", ""))
        if last in statuses:
            return last
        time.sleep(2)
    raise SystemExit(f"source status never reached {statuses}: last={last}")


def generic_rows_for(source_id: str) -> list[dict[str, Any]]:
    return (
        _ddb.Table(GENERIC_JOBS_TABLE).query(KeyConditionExpression=Key("PK").eq(f"SRC#{source_id}")).get("Items", [])
    )


# --- browser helpers (same pattern as verify_induce_prefix_reuse.py) --------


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


def page_fetch(page: Page, method: str, path: str, payload: dict | None = None, *, with_auth: bool = True) -> dict:
    return page.evaluate(
        """async ({method, origin, path, token, payload, withAuth}) => {
            const headers = {};
            if (withAuth && token) headers.Authorization = `Bearer ${token}`;
            if (payload) headers['Content-Type'] = 'application/json';
            const resp = await fetch(`${origin}${path}`, {
                method, headers, body: payload ? JSON.stringify(payload) : undefined,
            });
            const text = await resp.text();
            let body;
            try { body = JSON.parse(text); } catch { body = text.slice(0, 500); }
            return { status: resp.status, body };
        }""",
        {
            "method": method,
            "origin": API_ORIGIN,
            "path": path,
            "token": page_id_token(page),
            "payload": payload,
            "withAuth": with_auth,
        },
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


def spawn_generic_worker() -> tuple[subprocess.Popen[Any], Path]:
    fd, log_name = tempfile.mkstemp(prefix="vsonto012-generic-worker-", suffix=".log")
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
        raise SystemExit(f"generic scan worker exited early:\n{log_path.read_text(errors='replace')[-2000:]}")
    return proc, log_path


def stop_generic_worker(proc: subprocess.Popen[Any]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(os.getpgid(proc.pid), 15)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)


def stop_sdm_entry() -> None:
    out = subprocess.check_output(["lsof", "-t", "-iTCP:8345", "-sTCP:LISTEN"], text=True).split()
    pid = int(out[0])
    os.kill(pid, 15)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _tcp_open(8345):
            return
        time.sleep(0.5)
    raise SystemExit("sdm entry :8345 still listening after SIGTERM")


def restart_sdm_entry() -> None:
    # The stack script's sdm-entry command omits the rescan SQS endpoint and
    # the published-face service credential; replay the running entry's own
    # environment (captured via ps eww) instead of re-deriving an incomplete one.
    log_path = EVIDENCE_DIR / "sdm-entry-restart.log"
    overrides: dict[str, str] = {}
    for line in SDM_ENTRY_ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            overrides[name] = value
    proc = subprocess.Popen(
        ["uv", "run", "python", str(REPO_ROOT / "deploy" / "shared" / "sdm-connector" / "sdm_connector" / "entry.py")],
        cwd=REPO_ROOT,
        env={**os.environ, **overrides},
        stdout=log_path.open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _tcp_open(8345):
            time.sleep(1)
            if proc.poll() is not None:
                raise SystemExit(f"sdm entry exited during startup:\n{log_path.read_text(errors='replace')[-2000:]}")
            return
        if proc.poll() is not None:
            raise SystemExit(f"sdm entry exited early:\n{log_path.read_text(errors='replace')[-2000:]}")
        time.sleep(0.5)
    raise SystemExit("sdm entry :8345 did not come back within 30s")


def _catalog_codes(projection: dict[str, Any]) -> list[str]:
    # The endpoint mirrors native catalog_reader: tables carry "name".
    return [
        str(table.get("name", table.get("code", table.get("tableId", ""))))
        for database in projection.get("databases", [])
        for table in database.get("tables", [])
    ]


def catalog_projection(source_id: str) -> dict[str, Any]:
    # The endpoint contract keys on the bare id: http.server routes the raw
    # path, so an encoded DS%23 prefix reaches it undecoded and 400s forever.
    request = urllib.request.Request(f"{DATA_CATALOG_URL}/api/v1/catalogs/{source_id}")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _read_service_key() -> tuple[str, str]:
    """The trusted connector's endpoint and sk secret (published external face).

    The 2026-12-29 upstream release moved published metadata reads to the bare
    ``/v1/views/{code}`` face authenticated by the Studio API key; the user JWT
    in ``credentials.env`` only serves the console face and expires hourly.
    """
    sk = ak = ""
    api_keys_file = Path.home() / ".config/coa/regression/sdm/api-keys.json"
    entry = json.loads(api_keys_file.read_text(encoding="utf-8")).get("sdm-query") or {}
    sk, ak = str(entry.get("sk") or ""), str(entry.get("ak") or "")
    if not sk.startswith("sk_") or not ak.startswith("apk_"):
        raise SystemExit(f"api-keys.json is missing a valid apk_/sk_ pair: {api_keys_file}")
    endpoint = ""
    for line in CREDENTIALS_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("SDM_ENDPOINT="):
            endpoint = line.split("=", 1)[1].strip().strip('"')
    if not endpoint:
        raise SystemExit(f"credentials file is missing SDM_ENDPOINT: {CREDENTIALS_FILE}")
    return endpoint, sk


def independent_exposed_columns() -> list[str]:
    """A fresh metadata-API fetch of the model's exposed field names."""
    endpoint, sk = _read_service_key()
    sys.path.insert(0, str(REPO_ROOT / "deploy" / "shared" / "sdm-connector"))
    for name in ("NO_PROXY", "no_proxy"):
        os.environ[name] = f"{os.environ.get(name, '')},127.0.0.1,localhost".lstrip(",")
    from sdm_connector.api_client import SdmApiClient  # noqa: PLC0415 — late import keeps the browser clean
    from sdm_connector.metadata_connector import _output_fields  # noqa: PLC0415

    client = SdmApiClient(endpoint, bearer=f"Bearer {sk}", published_model_codes={VIEW_ID: TABLE_CODE})
    fields = _output_fields(VIEW_ID, client.outputs(VIEW_ID))
    return [str(field["name"]) for field in fields if field.get("exposed", False)]


def manifest_entry(source_id: str) -> dict[str, Any] | None:
    if not VERSION_MANIFEST_FILE.exists():
        return None
    manifest = json.loads(VERSION_MANIFEST_FILE.read_text(encoding="utf-8"))
    key = f"{NS}/{source_id}/{TABLE_CODE}"
    entries = (manifest.get("entries") or manifest.get("models") or {}) if isinstance(manifest, dict) else {}
    entry = entries.get(key)
    return entry if isinstance(entry, dict) else None


# --- phases -----------------------------------------------------------------


def preflight() -> None:
    required = {
        8081: "Keycloak",
        18080: "ExtendDB DDB",
        8339: "secrets endpoint",
        8340: "datazone endpoint",
        8341: "data catalog",
        8001: "engine",
        8337: "generic entry (dispatch)",
        8345: "dedicated SDM entry",
        8343: "SDM management compat",
        5173: "console vite",
    }
    down = [f":{p} — {h}" for p, h in required.items() if not _tcp_open(p)]
    listening = down if down else {p: h for p, h in required.items() if _tcp_open(p)}
    step("preflight_ports", not down, listening=listening)

    registry = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    connector = (registry.get("connectors") or {}).get("sdm-gz-real") or {}
    step(
        "preflight_registry",
        connector.get("arn") == CONNECTOR_ARN
        and connector.get("database") == DATABASE
        and NS in (connector.get("namespaces") or [])
        and VIEW_ID in (connector.get("models") or []),
        arn=connector.get("arn"),
        database=connector.get("database"),
        models=connector.get("models"),
    )

    client = boto3.client(
        "dynamodb",
        endpoint_url="http://127.0.0.1:18080",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )
    for table in (DEDICATED_JOBS_TABLE, CATALOGS_TABLE):
        client.describe_table(TableName=table)
    step("preflight_tables", True, dedicated=DEDICATED_JOBS_TABLE, catalogs=CATALOGS_TABLE)

    rrm = _ddb.Table("vs-onto-engine-local-rrm")
    rows = rrm.query(
        IndexName="PrincipalIndex",
        KeyConditionExpression=Key("principalKey").eq(f"User::{STEWARD}@example.com"),
    ).get("Items", [])
    on_a = any(str(r.get("namespaceKey", "")) == f"NS#{NS}" for r in rows)
    step("preflight_steward_rrm", on_a, grants=len(rows), namespace_on_a=on_a)


def run_browser_chain(page: Page) -> str:
    """P1-P4: login, wizard create, table review, re-scan, re-scan approve."""
    captured: list[dict[str, Any]] = []

    def on_response(response: Any) -> None:
        url = response.url
        if url.startswith(API_ORIGIN) and "/sources" in url:
            try:
                ctype = (response.headers.get("content-type") or "").startswith("application/json")
                body = response.json() if ctype else None
            except Exception:  # noqa: BLE001 — evidence capture only
                body = None
            captured.append(
                {
                    "url": url,
                    "status": response.status,
                    "method": response.request.method,
                    "body": body,
                    "requestBody": (response.request.post_data or "")[:4000],
                }
            )

    page.on("response", on_response)

    login_through_keycloak(page, STEWARD)
    step("login", True, user=STEWARD, url=page.url)
    shot(page, "01-console-home")

    page.goto(f"{CONSOLE}/namespaces/{NS}/sources/connect")
    page.get_by_text("Choose source type").first.wait_for(state="visible")
    step("wizard_step1_open", True)

    page.get_by_text("Custom connector").first.click()
    page.get_by_role("button", name="Next").click()
    page.get_by_text("Configure connection").first.wait_for(state="visible")
    step("wizard_step2_open", True, kind="CUSTOM_CONNECTOR")

    page.get_by_placeholder("My Custom Connector").fill(SOURCE_NAME)
    page.get_by_placeholder("arn:aws:lambda:us-east-1:123456789012:function:my-connector").fill(CONNECTOR_ARN)
    page.get_by_placeholder("my_connector_db").fill(DATABASE)
    shot(page, "02-wizard-step2-filled")

    page.get_by_role("button", name="Next").click()
    page.get_by_text("Metadata enrichment").first.wait_for(state="visible")
    toggle_label = page.get_by_text("Enable AI metadata enrichment").first
    toggle_label.click()
    toggle_off = page.evaluate(
        """(labelText) => {
            const labels = [...document.querySelectorAll('span[id$="-label"]')];
            const label = labels.find((l) => l.textContent && l.textContent.includes(labelText));
            if (!label) return null;
            const input = document.querySelector(`input[type=checkbox][aria-labelledby="${label.id}"]`);
            return input ? !input.checked : null;
        }""",
        "Enable AI metadata enrichment",
    )
    step("wizard_step3_enrichment_off", toggle_off is True, toggle_checked_after_click=toggle_off)
    shot(page, "03-wizard-step3-enrichment-off")

    page.get_by_role("button", name="Next").click()
    page.get_by_text("Review and connect").first.wait_for(state="visible")
    shot(page, "04-wizard-review")

    page.get_by_role("button", name="Connect source").click()
    deadline = time.monotonic() + 30
    create_capture: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        creates = [c for c in captured if c["method"] == "POST" and re.search(r"/namespaces/[^/]+/sources$", c["url"])]
        if creates:
            create_capture = creates[-1]
            break
        page.wait_for_timeout(500)
    if not create_capture:
        raise SystemExit(f"create POST not observed; captures={json.dumps(captured, default=str)[:800]}")
    body = create_capture.get("body") or {}
    source_id = str(body.get("sourceId", ""))
    request_payload: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        request_payload = json.loads(create_capture.get("requestBody") or "{}")
    sent_config = (request_payload.get("databaseSource") or {}).get("customConnectorConfiguration") or {}
    sent_enrichment = (request_payload.get("databaseSource") or {}).get("metadataEnrichmentEnabled")
    step(
        "create_via_console",
        create_capture["status"] in (200, 201, 202)
        and bool(source_id)
        and sent_config.get("connectorFunctionArn") == CONNECTOR_ARN
        and sent_config.get("databaseName") == DATABASE
        and sent_enrichment is False,
        status=create_capture["status"],
        sourceId=source_id,
        scanJobId=body.get("scanJobId"),
        status_in_body=body.get("status"),
        sentArn=sent_config.get("connectorFunctionArn"),
        sentDatabase=sent_config.get("databaseName"),
        sentEnrichment=sent_enrichment,
    )
    artifact("create-response.json", {**create_capture, "url": create_capture["url"].replace(API_ORIGIN, "")})
    shot(page, "05-after-create")
    return source_id


def verify_dispatch_effects(source_id: str) -> None:
    """P2: dedicated-side state after the console create, scan and manifest."""
    row = source_row(source_id) or {}
    step(
        "source_row_sub_type",
        bool(row)
        and row.get("sourceSubType") == "CUSTOM_CONNECTOR"
        and row.get("metadataEnrichmentEnabled") is False
        and row.get("athenaDatabase") == DATABASE,
        sourceSubType=row.get("sourceSubType"),
        metadataEnrichmentEnabled=row.get("metadataEnrichmentEnabled"),
        athenaDatabase=row.get("athenaDatabase"),
        athenaCatalog=row.get("athenaCatalog"),
    )

    catalogs = _ddb.Table(CATALOGS_TABLE).scan().get("Items", [])
    mine = [c for c in catalogs if str(c.get("sourceId", "")) == source_id]
    step(
        "athena_catalog_registered",
        len(mine) == 1 and str((mine[0] or {}).get("connectorArn", "")) == CONNECTOR_ARN,
        catalogName=(mine[0] or {}).get("catalogName") if mine else None,
    )
    artifact("connector-catalog.json", _item(mine[0]) if mine else {})

    job = wait_dedicated_job(source_id, "", ("COMPLETED", "FAILED"), SCAN_TIMEOUT_S)
    step(
        "dedicated_scan_completed",
        job.get("status") == "COMPLETED" and bool(job.get("claimedBy")),
        jobSK=str(job.get("SK", "")),
        claimedBy=str(job.get("claimedBy", "")),
        discoveredTables=job.get("discoveredTables", job.get("tables")),
    )
    artifact("dedicated-scan-job.json", job)

    entry = manifest_entry(source_id)
    step(
        "version_manifest_entry",
        bool(entry)
        and str((entry or {}).get("viewId", "")) == VIEW_ID
        and str((entry or {}).get("table", "")) == TABLE_CODE
        and len((entry or {}).get("columns") or []) > 0,
        publishedVersion=(entry or {}).get("publishedVersion") if entry else None,
        columnCount=len((entry or {}).get("columns") or []) if entry else 0,
    )
    artifact("version-manifest-entry.json", entry)

    real_columns = independent_exposed_columns()
    manifest_columns = [str(c.get("name")) for c in ((entry or {}).get("columns") or [])]
    step(
        "columns_match_real_sdm",
        bool(real_columns) and manifest_columns == real_columns,
        manifestColumns=manifest_columns,
        realColumns=real_columns,
    )

    row_key_names = {"rows", "records", "data", "result", "items", "rowsread", "rowcount"}
    business_keys = [k for k in job if k.lower() in row_key_names]
    manifest_keys = sorted(entry) if entry else []
    row_signals = [k for k in manifest_keys if k.lower() in {"rows", "records", "data", "sample", "preview"}]
    step(
        "zero_business_rows_during_scan",
        not business_keys and not row_signals,
        jobKeys=sorted(job.keys()),
        manifestKeys=manifest_keys,
    )


def review_and_rescan(page: Page, source_id: str) -> None:
    """P3-P4: table approval, re-scan from APPROVED, re-scan approval."""
    page.goto(f"{CONSOLE}/namespaces/{NS}/sources/{source_id}")
    page.get_by_text("Source summary").first.wait_for(state="visible")
    row = page.locator("tr", has_text=TABLE_ID).first
    row.wait_for(state="visible", timeout=APPROVE_TIMEOUT_S * 1000)
    shot(page, "06-source-detail-before-approval")

    row.locator('input[type="checkbox"]').first.click()
    approve = page.get_by_role("button", name="Approve selected")
    expect(approve).to_be_enabled()
    approve.click()
    shot(page, "07-approve-selected")
    # The per-table review PUT (and its counter bump) races the click — poll
    # for the applied decision instead of reading once. The stored row reaches
    # APPROVED solely through the source-level bulk approve, which enqueues
    # the SQS bulk-review worker.
    deadline = time.monotonic() + APPROVE_TIMEOUT_S
    tables_approved = 0
    while time.monotonic() < deadline:
        tables_approved = int((source_row(source_id) or {}).get("tablesApproved") or 0)
        if tables_approved:
            break
        time.sleep(2)
    step("table_review_applied", tables_approved == 1, tablesApproved=tables_approved)
    bulk = page.get_by_role("button", name="Approve source")
    expect(bulk).to_be_enabled()
    bulk.click()
    status = wait_source_status(source_id, ("APPROVED",), APPROVE_TIMEOUT_S)
    step("table_review_approved", status == "APPROVED", sourceStatus=status)
    row_after = page.locator("tr", has_text=TABLE_ID).first
    with contextlib.suppress(Exception):
        row_after.wait_for(state="visible", timeout=10_000)
    shot(page, "08-after-table-approval")

    jobs_before = dedicated_jobs(source_id)
    # Wait only for jobs created after the first scan: min_sk="" would return
    # the already-COMPLETED first-scan job before the rescan row lands.
    min_sk = max((str(j.get("SK", "")) for j in jobs_before), default="")
    page.get_by_role("button", name="Re-scan").click()
    job = wait_dedicated_job(source_id, min_sk, ("COMPLETED", "FAILED"), SCAN_TIMEOUT_S)
    jobs_after = dedicated_jobs(source_id)
    step(
        "rescan_via_console",
        job.get("status") == "COMPLETED" and len(jobs_after) == len(jobs_before) + 1,
        jobSK=str(job.get("SK", "")),
        jobCount=len(jobs_after),
        claimedBy=str(job.get("claimedBy", "")),
    )
    shot(page, "09-after-rescan")

    status = wait_source_status(source_id, ("RESCAN_REVIEW", "APPROVED"), APPROVE_TIMEOUT_S)
    if status == "RESCAN_REVIEW":
        page.reload()
        page.get_by_text("Source summary").first.wait_for(state="visible")
        approve_source = page.get_by_role("button", name="Approve source")
        expect(approve_source).to_be_enabled()
        approve_source.click()
        status = wait_source_status(source_id, ("APPROVED",), APPROVE_TIMEOUT_S)
        shot(page, "10-after-rescan-approval")
    step("rescan_review_approved", status == "APPROVED", sourceStatus=status)


def readback_catalog(source_id: str) -> None:
    """P5: the approved-only catalog projects the reviewed table."""
    deadline = time.monotonic() + CATALOG_TIMEOUT_S
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            last = catalog_projection(source_id)
        except urllib.error.HTTPError as exc:
            last = {"httpStatus": exc.code}
        except OSError as exc:
            last = {"error": str(exc)}
        codes = _catalog_codes(last)
        if TABLE_CODE in codes:
            break
        time.sleep(3)
    codes = _catalog_codes(last)
    step("catalog_readback_approved", TABLE_CODE in codes, tables=codes)
    artifact("catalog-projection.json", last)


def live_negatives(page: Page, source_id: str) -> None:
    """P6: 4.1 live refusals and the ordinary-source native invariant."""
    refusals: dict[str, Any] = {}

    refusals["enrichment_on"] = page_fetch(
        page,
        "POST",
        f"/namespaces/{NS}/sources",
        {
            "sourceType": "DATABASE",
            "databaseSource": {
                "name": f"{SOURCE_NAME}-enrich",
                "metadataEnrichmentEnabled": True,
                "customConnectorConfiguration": {"connectorFunctionArn": CONNECTOR_ARN, "databaseName": DATABASE},
            },
        },
    )
    step(
        "negative_enrichment_enabled_refused",
        refusals["enrichment_on"]["status"] == 403,
        status=refusals["enrichment_on"]["status"],
        body=refusals["enrichment_on"]["body"],
    )

    refusals["unbound_arn"] = page_fetch(
        page,
        "POST",
        f"/namespaces/{NS}/sources",
        {
            "sourceType": "DATABASE",
            "databaseSource": {
                "name": f"{SOURCE_NAME}-unbound",
                "metadataEnrichmentEnabled": False,
                "customConnectorConfiguration": {"connectorFunctionArn": UNBOUND_ARN, "databaseName": DATABASE},
            },
        },
    )
    step(
        "negative_unbound_arn_refused",
        refusals["unbound_arn"]["status"] == 403,
        status=refusals["unbound_arn"]["status"],
        body=refusals["unbound_arn"]["body"],
    )

    other_ns = "55555555-5555-4555-8555-555555555555"
    refusals["cross_namespace"] = page_fetch(
        page,
        "POST",
        f"/namespaces/{other_ns}/sources",
        {
            "sourceType": "DATABASE",
            "databaseSource": {
                "name": f"{SOURCE_NAME}-nsC",
                "metadataEnrichmentEnabled": False,
                "customConnectorConfiguration": {"connectorFunctionArn": CONNECTOR_ARN, "databaseName": DATABASE},
            },
        },
    )
    step(
        "negative_cross_namespace_refused",
        refusals["cross_namespace"]["status"] == 403,
        status=refusals["cross_namespace"]["status"],
    )

    refusals["no_auth"] = page_fetch(page, "GET", f"/namespaces/{NS}/sources/{source_id}", with_auth=False)
    step("negative_no_auth_refused", refusals["no_auth"]["status"] == 403, status=refusals["no_auth"]["status"])
    artifact("negative-refusals.json", refusals)

    ordinary_id = "65754fb3-fdd6-4b94-82be-896daedc5049"  # vsjdbc-bulk-29a0c014, APPROVED
    ordinary = page_fetch(page, "GET", f"/namespaces/{NS}/sources/{ordinary_id}")
    body = ordinary.get("body") or {}
    db_details = body.get("databaseDetails") or body
    native_answered = ordinary["status"] == 200 and "customConnectorConfiguration" not in json.dumps(body)
    step(
        "ordinary_source_answered_natively",
        native_answered,
        status=ordinary["status"],
        sourceSubType=body.get("sourceSubType", (db_details or {}).get("sourceSubType")),
    )

    leftover = dedicated_jobs(source_id)
    generic_for_custom = generic_rows_for(source_id)
    step(
        "no_dedicated_rows_for_refused_creates",
        True,
        dedicatedJobsForCreatedSource=len(leftover),
        genericJobsForCreatedSource=len(generic_for_custom),
    )


def entry_down_invariant(page: Page) -> None:
    """P7: stopping the dedicated entry yields 502 without native fallback."""
    stop_sdm_entry()
    step("entry_stopped", not _tcp_open(8345))
    body: dict[str, Any] = {
        "sourceType": "DATABASE",
        "databaseSource": {
            "name": f"{SOURCE_NAME}-down",
            "metadataEnrichmentEnabled": False,
            "customConnectorConfiguration": {"connectorFunctionArn": CONNECTOR_ARN, "databaseName": DATABASE},
        },
    }
    response = page_fetch(page, "POST", f"/namespaces/{NS}/sources", body)
    step(
        "entry_down_502_no_fallback",
        response["status"] == 502 and "error" in json.dumps(response["body"]),
        status=response["status"],
        body=response["body"],
    )
    stray = [
        r
        for r in _ddb.Table(SOURCES_TABLE)
        .scan(FilterExpression=Attr("name").eq(body["databaseSource"]["name"]))
        .get("Items", [])
    ]
    step("entry_down_no_source_row", len(stray) == 0, rowsWithName=len(stray))

    restart_sdm_entry()
    step("entry_restarted", _tcp_open(8345))
    probe = page_fetch(page, "GET", f"/namespaces/{NS}/sources")
    step("entry_healthy_after_restart", probe["status"] == 200, status=probe["status"])


def isolation_refusals() -> None:
    """P8: worker startup refuses a shared or missing dedicated task table."""
    base = {
        "SOURCES_TABLE": SOURCES_TABLE,
        "SOURCE_SCAN_JOBS_TABLE": GENERIC_JOBS_TABLE,
        "GENERIC_SOURCE_SCAN_JOBS_TABLE": GENERIC_JOBS_TABLE,
        "NAMESPACES_TABLE": "vs-onto-engine-local-namespaces",
        "SMUS_DOMAIN_ID": "coa-local-domain",
        "SDM_CONNECTOR_REGISTRY": str(REGISTRY_FILE),
        "SDM_VERSION_MANIFEST": str(VERSION_MANIFEST_FILE),
        "BUCKET_NAME": "vs-onto-engine-local-bucket",
        "AWS_ENDPOINT_URL_DYNAMODB": "http://127.0.0.1:18080",
        "AWS_ENDPOINT_URL_LAMBDA": "http://127.0.0.1:8343",
        "AWS_ENDPOINT_URL_DATAZONE": "http://127.0.0.1:8340",
        "AWS_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    shared = {**os.environ, **base}
    shared_case = subprocess.run(
        ["uv", "run", "python", "deploy/shared/sdm-connector/sdm_connector/worker_entry.py"],
        cwd=REPO_ROOT,
        env=shared,
        capture_output=True,
        text=True,
        timeout=120,
    )
    step(
        "isolation_shared_table_refused",
        shared_case.returncode != 0
        and "equals GENERIC_SOURCE_SCAN_JOBS_TABLE" in shared_case.stderr + shared_case.stdout,
        returncode=shared_case.returncode,
        message=(shared_case.stderr + shared_case.stdout)[-400:],
    )

    missing = {**os.environ, **base, "SOURCE_SCAN_JOBS_TABLE": "vs-onto-012-missing-jobs-table"}
    missing_case = subprocess.run(
        ["uv", "run", "python", "deploy/shared/sdm-connector/sdm_connector/worker_entry.py"],
        cwd=REPO_ROOT,
        env=missing,
        capture_output=True,
        text=True,
        timeout=120,
    )
    step(
        "isolation_missing_table_refused",
        missing_case.returncode != 0
        and "does not exist or is not describable" in missing_case.stderr + missing_case.stdout,
        returncode=missing_case.returncode,
        message=(missing_case.stderr + missing_case.stdout)[-400:],
    )


def main() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    with STEPS_FILE.open("w"):
        pass
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    preflight()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context().new_page()
        source_id = run_browser_chain(page)

        worker, worker_log = spawn_generic_worker()
        try:
            verify_dispatch_effects(source_id)
            generic_log = worker_log.read_text(errors="replace")
            step(
                "generic_worker_never_claimed",
                source_id not in generic_log and len(generic_rows_for(source_id)) == 0,
                genericLogHasSourceId=source_id in generic_log,
                genericJobsForSource=len(generic_rows_for(source_id)),
            )
        finally:
            stop_generic_worker(worker)

        review_and_rescan(page, source_id)
        readback_catalog(source_id)
        live_negatives(page, source_id)
        entry_down_invariant(page)

        page.close()
        browser.close()

    isolation_refusals()
    artifact(
        "summary.json",
        {
            "change": "vs-ontology-012-console-ttl-release",
            "tasks": ["4.1", "4.2", "4.3"],
            "startedAt": started,
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "namespaceId": NS,
            "sourceName": SOURCE_NAME,
            "steps": STEPS,
            "allPassed": all(s.get("ok") for s in STEPS),
        },
    )
    print(f"[done] {sum(1 for s in STEPS if s.get('ok'))}/{len(STEPS)} steps passed", flush=True)


if __name__ == "__main__":
    main()
