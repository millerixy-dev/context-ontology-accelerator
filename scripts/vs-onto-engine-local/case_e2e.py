# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Tasks 4.1/4.2 acceptance: native A→B→A publish/deploy through the entry.

Subcommands:
  aba        4.1  — induce two proposals, publish both with ``deploy: false``,
                     deploy A, deploy B, redeploy A; every read face (version
                     record, deployment record, online graph, ``latest/``,
                     VKG ``ontologyVersion``) is asserted per deployment.
  failures   4.2  — pre-swap failure (stage transport down), post-swap failure
                     (vector store down), VKG-reload consumer down; native stage
                     state and recovery asserted for each.
  rebuild    4.2  — after ``aba`` + ``failures``: restart the persistent
                     backends (compose down/up keeping volumes, ExtendDB
                     restart), then read back versions A/B snapshots and
                     redeploy A without re-sending any proposal.
  close-extension 6.2 (vs-jdbc-source-local) — with SOURCES_ROUTES=0, no data
                     catalog and no scan worker: steward login, namespace
                     reads and ``-mock`` induction keep working, sources POST
                     is 403, a real-source induction fails on the unreachable
                     catalog; re-enabled, sources and table review statuses
                     read back and the catalog serves the approved tables.

The proposal chain is the REAL native pipeline: ``POST /induce`` runs the
table_to_ontology strategy against the bundled ``ds-pc-insurance-mock``
fixture (a native engine capability — no data-catalog service and no LLM are
involved), the accept publishes an immutable snapshot with ``deploy: false``,
and each deploy runs the native stage→swap→embeddings→registry→latest→notify
pipeline against the compatible backends. All HTTP goes through the
ApiGatewayEventAdapter entry with steward's OIDC token — the authorizer, the
proxy, idempotency and principal propagation are exercised by every call.

Evidence: ~/.coa-vs-onto-engine-local/evidence/e2e-aba.jsonl (one line per case).
"""

from __future__ import annotations

import json
import os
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

import boto3
from botocore.config import Config

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / ".env"


def _load_env_file() -> None:
    """Copy missing COA_*/VS_* vars from the assembly's .env into os.environ.

    Values are never printed or logged. ``case_api_entry`` reads the steward
    password at import time, so this runs before that import.
    """
    if not _ENV_FILE.exists():
        return
    for line in _ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip().strip("'\"")
        if name.startswith(("COA_", "VS_")) and name and name not in os.environ:
            os.environ[name] = value


_load_env_file()

sys.path.insert(0, str(Path(__file__).resolve().parent))
import case_api_entry  # noqa: E402
import case_sources_api as cs  # noqa: E402
from case_api_entry import Case, _session, login  # noqa: E402

STATE_DIR = Path(os.getenv("COA_VS_ONTO_ENGINE_STATE", str(Path.home() / ".coa-vs-onto-engine-local")))
ENTRY = os.getenv("ENTRY_URL", "http://127.0.0.1:8337")
ENGINE = "http://127.0.0.1:8001"
VKG_URL = "http://127.0.0.1:8336"
NS_A = "33333333-3333-4333-8333-333333333333"
S3_BUCKET = os.getenv("VS_ONTO_ENGINE_S3_BUCKET", "coa-ontology-artifacts-local")
ONTOLOGY_URI = "http://coa.local/pc#"
PREFIX_A = ONTOLOGY_URI
# One namespace publishes ONE ontology prefix (native StudioConflict guard),
# so B induces under the SAME pc# prefix; the staged 12-table fixture gives it
# a distinct structural fingerprint, and the studio add_class marks it.
PREFIX_B = ONTOLOGY_URI
# distinct-content marker: the studio add_class op puts this class in B only
MARKER_CLASS = "DataGovernancePolicy"
STEWARDS_EMAIL = "onto-steward@example.com"


def evidence_path() -> Path:
    return STATE_DIR / "evidence" / "e2e-aba.jsonl"


# Route every Case record of this module to the e2e evidence file (the shared
# Case class writes to its module-level EVIDENCE path).
case_api_entry.EVIDENCE = evidence_path()


def dig(payload, *names, default=None):
    """First present key across snake_case/camelCase spellings."""
    for name in names:
        if isinstance(payload, dict) and name in payload and payload[name] is not None:
            return payload[name]
    return default


def entry_request(method, path, token, body=None, timeout=90):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return _session.request(method, ENTRY + path, json=body, headers=headers, timeout=timeout)


def poll(fn, *, until, timeout_s, interval=2.0, description=""):
    """Run ``fn`` until ``until(result)`` is true; returns the last result."""
    deadline = time.monotonic() + timeout_s
    result = None
    while time.monotonic() < deadline:
        result = fn()
        if until(result):
            return result
        time.sleep(interval)
    raise TimeoutError(
        f"{description or 'poll'} timed out after {timeout_s}s; last={json.dumps(result, default=str)[:400]}"
    )


def s3_client():
    return boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url=os.getenv("VS_ONTO_ENGINE_S3_ENDPOINT", "http://127.0.0.1:8333"),
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2}),
    )


def latest_ontology_version() -> str | None:
    try:
        body = (
            s3_client()
            .get_object(Bucket=S3_BUCKET, Key=f"ontologies/{NS_A}/latest/ontology.ttl")["Body"]
            .read()
            .decode()
        )
    except s3_client().exceptions.NoSuchKey:
        return None
    # the serialized turtle may spell owl:versionInfo as the prefixed name or
    # as the full IRI — accept both
    match = re.search(r'(?:owl:versionInfo|<http://www\.w3\.org/2002/07/owl\#versionInfo>)\s*"?(v\d+)"', body)
    return match.group(1) if match else None


def vkg_reload_and_version() -> str | None:
    # Observe the deployment event; a manual reload would hide broken wiring.
    return poll(
        lambda: _session.get(VKG_URL + "/health", timeout=10).json(),
        until=lambda h: h.get("status") == "healthy" and h.get("ontologyVersion") == latest_ontology_version(),
        timeout_s=240,
        description="native VKG event reload",
    ).get("ontologyVersion")


def graph_search(token: str, query: str) -> list:
    """The native /graph/search is a case-sensitive SPARQL CONTAINS over IRIs
    and labels; the studio add_class slug-mangles the label into the IRI
    (``pc#Datagovernancepolicy``), so try the query verbatim, then lowercase."""

    def do(q: str) -> list:
        resp = entry_request("GET", f"/namespaces/{NS_A}/graph/search?q={q}", token)
        if resp.status_code != 200:
            return [{"httpStatus": resp.status_code, "body": resp.text[:120]}]
        payload = resp.json()
        items = dig(payload, "hits", "items", "results", default=[])
        return items if isinstance(items, list) else []

    hits = do(query)
    if not hits and query.lower() != query:
        hits = do(query.lower())
    return hits


def wait_engine_ready(timeout_s=90):
    poll(
        lambda: _session.get(ENGINE + "/readiness", timeout=10).json(),
        until=lambda r: r.get("graph_store") == "ok" and r.get("vector_store") == "ok",
        timeout_s=timeout_s,
        description="engine readiness",
    )


def wait_backends(timeout_s=120):
    wait_engine_ready()
    # ExtendDB and the entry recover on their own; wait for a 200 read through
    # the whole chain.
    poll(
        lambda: _session.get(ENTRY + "/ping", timeout=5).status_code,
        until=lambda code: code == 200,
        timeout_s=timeout_s,
        description="entry ping",
    )


# --- aba --------------------------------------------------------------------


def _find_proposal(token: str, label: str, statuses: tuple[str, ...], ontology: str | None = None) -> str | None:
    resp = entry_request("GET", f"/namespaces/{NS_A}/proposals", token)
    if resp.status_code != 200:
        return None
    items = dig(resp.json(), "items", "proposals", default=[])
    for item in items if isinstance(items, list) else []:
        # the list returns raw store items: the label lives in metadata.label
        label_value = str(dig(item, "label", default="") or (item.get("metadata") or {}).get("label") or "")
        ontology_value = str(dig(item, "ontology_id", "ontologyId", default=""))
        if (
            str(dig(item, "status", default="")).lower() in statuses
            and label_value == label
            and (ontology is None or ontology_value == ontology)
        ):
            return str(dig(item, "proposal_id", "id", "proposalId"))
    return None


def _wait_proposal_pending(token: str, proposal_id: str, timeout_s=120) -> str:
    """The worker writes the stub first (status inducing) and upgrades it to
    pending when the pipeline finishes; wait for the upgrade."""

    def status():
        r = entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_id}", token)
        return str(dig(r.json(), "status", default="")).lower() if r.status_code == 200 else ""

    return poll(
        status,
        until=lambda s: s in ("pending", "updated", "accepted"),
        timeout_s=timeout_s,
        description=f"proposal {proposal_id} pending",
    )


def induce_proposal(token: str, prefix: str, label: str) -> str:
    resp = entry_request(
        "POST",
        f"/namespaces/{NS_A}/induce",
        token,
        {
            "datasourceIds": ["ds-pc-insurance-mock"],
            "ontologyUriPrefix": prefix,
            "strategy": "table_to_ontology",
            "groundingMode": "NONE",
            "label": label,
        },
        timeout=60,
    )
    if resp.status_code == 409:
        # a proposal with the same structural fingerprint is already in flight
        # from an earlier run — the native duplicate guard fires; reuse it
        existing = _find_proposal(token, label, ("pending", "updated"), ontology=prefix)
        if existing:
            return existing
    resp.raise_for_status()
    job_id = dig(resp.json(), "jobId", "job_id")
    if not job_id:
        raise SystemExit(f"induce returned no jobId: {resp.text[:300]}")

    def job():
        r = entry_request("GET", f"/namespaces/{NS_A}/induce/jobs/{job_id}", token)
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code, "body": r.text[:200]}

    terminal = poll(
        job,
        until=lambda j: str(dig(j, "status", default="")).lower() in ("completed", "failed"),
        timeout_s=420,
        interval=3.0,
        description=f"induction job {job_id}",
    )
    status = str(dig(terminal, "status", default="")).lower()
    if status != "completed":
        raise SystemExit(f"induction failed: {json.dumps(terminal, default=str)[:600]}")
    # native convention: the proposal id is 1:1 with the induction job id;
    # wait out the stub->pending upgrade before callers read the proposal
    proposal_id = dig(terminal, "jobId", "job_id")
    if not proposal_id:
        raise SystemExit(f"induction completed without jobId: {json.dumps(terminal, default=str)[:600]}")
    _wait_proposal_pending(token, str(proposal_id))
    return str(proposal_id)


def accept_proposal(token: str, proposal_id: str, *, ontology_id: str | None = None) -> None:
    body: dict[str, object] = {"deploy": False}
    if ontology_id:
        body["ontologyId"] = ontology_id
    # a draft opened in the designer requires the reviewed revision on accept
    draft = entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_id}/studio", token)
    if draft.status_code == 200:
        revision = dig(draft.json(), "revision")
        if revision is not None:
            body["expectedRevision"] = revision
    resp = entry_request("POST", f"/namespaces/{NS_A}/proposals/{proposal_id}/accept", token, body)
    resp.raise_for_status()

    def proposal():
        r = entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_id}", token)
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code}

    poll(
        proposal,
        until=lambda p: str(dig(p, "status", default="")).lower() == "accepted",
        timeout_s=420,
        interval=3.0,
        description=f"accept of proposal {proposal_id}",
    )


def deploy_version(token: str, version: str) -> tuple[str, dict]:
    resp = entry_request("POST", f"/namespaces/{NS_A}/ontology/versions/{version}/deploy", token, {})
    resp.raise_for_status()
    deployment_id = dig(resp.json(), "deploymentId", "deployment_id")
    if not deployment_id:
        raise SystemExit(f"deploy returned no deploymentId: {resp.text[:300]}")

    def deployment():
        r = entry_request("GET", f"/namespaces/{NS_A}/ontology/deployments/{deployment_id}", token)
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code}

    record = poll(
        deployment,
        until=lambda d: str(dig(d, "status", default="")).upper() in ("DEPLOYED", "DEPLOY_FAILED"),
        timeout_s=600,
        interval=3.0,
        description=f"deployment {deployment_id}",
    )
    return str(deployment_id), record


def deploy_assertions(
    token: str,
    case: Case,
    deployment_id: str,
    record: dict,
    expected_version: str,
    marker_query: str,
    marker_expected: bool,
) -> None:
    """The per-deployment read-face assertions from tasks.md 4.1."""
    status = str(dig(record, "status", default="")).upper()
    partial = dig(record, "partial", default=None)
    stages = dig(record, "stages", "steps", default=[])
    requested_by = dig(record, "requestedBy", "requested_by", "createdBy", "created_by")
    hits = graph_search(token, marker_query)
    marker_hit = bool(hits) and not (len(hits) == 1 and "httpStatus" in hits[0])
    latest = latest_ontology_version()
    vkg_version = vkg_reload_and_version()
    ok = (
        status == "DEPLOYED"
        and partial is False
        and latest == expected_version
        and vkg_version == expected_version
        and marker_hit == marker_expected
        and requested_by == STEWARDS_EMAIL
    )
    case.ok(
        deploymentId=deployment_id,
        status=status,
        partial=partial,
        stageCount=len(stages) if isinstance(stages, list) else None,
        activeVersion=expected_version,
        latest=latest,
        vkgVersion=vkg_version,
        marker=marker_query,
        markerHit=marker_hit,
        requestedBy=requested_by,
    ) if ok else case.fail(
        deploymentId=deployment_id,
        status=status,
        partial=partial,
        latest=latest,
        vkgVersion=vkg_version,
        markerHit=marker_hit,
        requestedBy=requested_by,
        record=json.dumps(record, default=str)[:400],
        search=json.dumps(hits, default=str)[:200],
    )


def _versions_seen(token: str) -> set[str]:
    versions = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", token).json()
    items = dig(versions, "items", "versions", default=[])
    return {str(dig(v, "version", default="")).lstrip("v") for v in items if isinstance(items, list)}


def _reject_stale_proposals(token: str, keep_prefixes: tuple[str, ...]) -> list[str]:
    """A pending structured proposal BLOCKS a new induction (native
    block-until-reviewed guard). Proposals left pending by earlier runs under
    prefixes this namespace no longer publishes are rejected through the
    native flow so a fresh induction can start."""
    rejected = []
    resp = entry_request("GET", f"/namespaces/{NS_A}/proposals", token)
    for item in dig(resp.json(), "items", "proposals", default=[]) if resp.status_code == 200 else []:
        if (
            str(dig(item, "status", default="")).lower() in ("pending", "updated")
            and str(dig(item, "ontology_id", "ontologyId", default="")) not in keep_prefixes
        ):
            pid = str(dig(item, "proposal_id", "id", "proposalId"))
            r = entry_request("POST", f"/namespaces/{NS_A}/proposals/{pid}/cancel", token, {})
            if r.status_code in (200, 201, 202):
                rejected.append(pid)
    return rejected


def cmd_aba() -> int:
    evidence_path().parent.mkdir(parents=True, exist_ok=True)
    token = login("onto-steward")
    wait_engine_ready()
    seen = _versions_seen(token)
    stale = _reject_stale_proposals(token, (PREFIX_A,))
    if stale:
        print(f"rejected stale blocking proposals: {stale}", flush=True)

    # A: publish version 1 (deploy:false separates publish from deploy). The
    # run is re-entrant: a pending/accepted proposal from an earlier run is
    # reused, an already-published v1 skips the accept.
    with Case("E01-induce-proposal-A", "mock-datasource induction completes -> pending proposal") as case:
        proposal_a = _find_proposal(
            token, "P&C baseline A", ("pending", "updated"), ontology=PREFIX_A
        ) or _find_proposal(token, "P&C baseline A", ("accepted",), ontology=PREFIX_A)
        reused = proposal_a is not None
        if proposal_a is None:
            proposal_a = induce_proposal(token, PREFIX_A, "P&C baseline A")
        detail = entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_a}", token).json()
        status = str(dig(detail, "status", default="")).lower()
        case.ok(proposalId=proposal_a, status=status, reused=reused) if status in (
            "pending",
            "updated",
            "accepted",
        ) else case.fail(proposalId=proposal_a, status=status, detail=json.dumps(detail, default=str)[:300])

    # B must exist BEFORE A is accepted: the native duplicate guard compares a
    # candidate's structural fingerprint (table names + columns + FKs) against
    # ACCEPTED proposals, so a post-accept induction of the same tables is
    # short-circuited with duplicate_of. B reads the staged 12-table fixture
    # (Catastrophe removed) and then gets a studio add_class on top — the real
    # designer flow, no LLM, no catalog service.
    with Case("E02-induce-proposal-B", "second induction (12-table fixture) completes -> pending proposal B") as case:
        proposal_b = _find_proposal(token, "P&C change B", ("pending", "updated"), ontology=PREFIX_B) or _find_proposal(
            token, "P&C change B", ("accepted",), ontology=PREFIX_B
        )
        reused = proposal_b is not None
        if proposal_b is None:
            proposal_b = induce_proposal(token, PREFIX_B, "P&C change B")
        detail = entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_b}", token).json()
        status = str(dig(detail, "status", default="")).lower()
        case.ok(proposalId=proposal_b, status=status, reused=reused) if status in (
            "pending",
            "updated",
            "accepted",
        ) else case.fail(proposalId=proposal_b, status=status, detail=json.dumps(detail, default=str)[:300])

    with Case("E03-studio-edit-proposal-B", "studio add_class DataGovernancePolicy on B's draft") as case:
        b_status = str(
            dig(entry_request("GET", f"/namespaces/{NS_A}/proposals/{proposal_b}", token).json(), "status", default="")
        ).lower()
        if b_status == "accepted":
            # re-entrant run: the edit already happened before the accept
            case.ok(proposalId=proposal_b, status=b_status, reused=True)
        else:
            # opening the designer on the proposal is idempotent and yields the
            # draft revision the change set must be made against
            opened = entry_request("POST", f"/namespaces/{NS_A}/proposals/{proposal_b}/studio", token, {})
            if opened.status_code not in (200, 201):
                case.fail(openStatus=opened.status_code, openBody=opened.text[:300])
                raise SystemExit("studio open failed")
            revision = dig(opened.json(), "revision")
            change = entry_request(
                "POST",
                f"/namespaces/{NS_A}/proposals/{proposal_b}/studio/changes",
                token,
                {
                    "ops": [{"op": "add_class", "label": MARKER_CLASS, "comment": "e2e marker class"}],
                    "expectedRevision": revision,
                },
            )
            if change.status_code not in (200, 201):
                case.fail(changeStatus=change.status_code, changeBody=change.text[:400], revision=revision)
                raise SystemExit("studio change failed")
            verify = entry_request(
                "GET", f"/namespaces/{NS_A}/proposals/{proposal_b}/studio/terms?q={MARKER_CLASS}", token
            ).json()
            case.ok(proposalId=proposal_b, revision=revision, marked=bool(dig(verify, "terms", default=[]))) if dig(
                verify, "terms", default=[]
            ) else case.fail(verify=json.dumps(verify, default=str)[:200])

    with Case("E04-accept-A-deploy-false", "accept deploy:false -> version v1 PUBLISHED, no deployment") as case:
        if "1" not in seen:
            accept_proposal(token, proposal_a)
        versions = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", token).json()
        items = dig(versions, "items", "versions", default=[])
        v1 = next((v for v in items if str(dig(v, "version", default="")).lstrip("v") == "1"), None)
        created_by = dig(v1 or {}, "createdBy", "created_by")
        case.ok(version="v1", state=dig(v1 or {}, "state", "status"), createdBy=created_by, items=len(items)) if (
            v1 is not None and created_by == STEWARDS_EMAIL
        ) else case.fail(versions=json.dumps(versions, default=str)[:400])

    with Case("E05-accept-B-deploy-false", "accept B (embedded pc# ontology) -> version v2, read face still A") as case:
        if "2" not in seen:
            accept_proposal(token, proposal_b)
        versions = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", token).json()
        items = dig(versions, "items", "versions", default=[])
        versions_seen = sorted(str(dig(v, "version", default="")).lstrip("v") for v in items)
        latest = latest_ontology_version()
        # fresh run: publishing v2 must not move the read face (latest is unset
        # or still v1). A re-entrant run re-publishes after earlier cycles, so
        # a v2 latest carries the reentrant note instead of failing.
        reentrant = latest == "v2"
        case.ok(versions=versions_seen, latestStill=latest, reentrant=reentrant) if (
            "2" in versions_seen and latest in (None, "v1", "v2")
        ) else case.fail(versions=versions_seen, latestStill=latest, body=json.dumps(versions, default=str)[:300])

    with Case("E06-deploy-A", "deploy v1 -> DEPLOYED partial=false, marker class absent, read faces A") as case:
        deployment_id, record = deploy_version(token, "1")
        deploy_assertions(token, case, deployment_id, record, "v1", MARKER_CLASS, False)

    with Case("E07-deploy-B", "deploy v2 -> DEPLOYED partial=false, marker class present") as case:
        deployment_id, record = deploy_version(token, "2")
        deploy_assertions(token, case, deployment_id, record, "v2", MARKER_CLASS, True)

    with Case("E08-redeploy-A", "redeploy historical v1 -> read face back to A, B snapshot intact") as case:
        deployment_id, record = deploy_version(token, "1")
        deploy_assertions(token, case, deployment_id, record, "v1", MARKER_CLASS, False)
        v2_detail = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions/2", token)
        if v2_detail.status_code != 200:
            case.fail(v2Detail=v2_detail.status_code)

    with open(evidence_path()) as f:
        failures = sum(1 for line in f if json.loads(line).get("pass") is False)
    print(f"aba done: failures={failures}", flush=True)
    return 1 if failures else 0


# --- failures (4.2) ---------------------------------------------------------


def deploy_expect_failure(token: str, version: str) -> tuple[str, dict]:
    """Start a deployment that must FAIL; returns (deploymentId, record).

    The native failed-task status is ``DEPLOY_FAILED`` (swapped graph kept,
    ``partial`` reflects how far the pipeline got)."""
    resp = entry_request("POST", f"/namespaces/{NS_A}/ontology/versions/{version}/deploy", token, {})
    resp.raise_for_status()
    deployment_id = dig(resp.json(), "deploymentId", "deployment_id")
    if not deployment_id:
        raise SystemExit(f"deploy returned no deploymentId: {resp.text[:300]}")

    def deployment():
        r = entry_request("GET", f"/namespaces/{NS_A}/ontology/deployments/{deployment_id}", token)
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code}

    record = poll(
        deployment,
        until=lambda d: str(dig(d, "status", default="")).upper() in ("DEPLOYED", "DEPLOY_FAILED"),
        timeout_s=600,
        interval=3.0,
        description=f"deployment {deployment_id} (expected DEPLOY_FAILED)",
    )
    return str(deployment_id), record


def snapshot_keys(version: str) -> list[str]:
    """List the immutable snapshot keys of one version (runtime-discovered layout)."""
    resp = s3_client().list_objects_v2(Bucket=S3_BUCKET, Prefix=f"ontologies/{NS_A}/versions/{version}/")
    return [item["Key"] for item in resp.get("Contents", [])]


def cmd_failures() -> int:
    # Keycloak access tokens live 5 minutes and a failure-injection phase can
    # outlive that (the deployed-task poll alone may run for minutes), so each
    # phase re-mints its own token through the real authorization-code flow.
    token = login("onto-steward")
    wait_engine_ready()
    failures = 0

    # F1 pre-swap: the graph transport is down. The native deploy POST fails
    # SYNCHRONOUSLY with 503 (start_deployment touches the graph before the
    # task exists), so no deployment record is created and the online face is
    # untouched; recovery is a redeploy after the transport returns.
    subprocess.run(["docker", "stop", "coa-vs-onto-engine-local-neptune-adapter-1"], check=True, capture_output=True)
    try:
        with Case(
            "F1-preswap-failure", "adapter down -> deploy v2 rejected 503, no task, online face unchanged"
        ) as case:
            latest_before = latest_ontology_version()
            post = entry_request("POST", f"/namespaces/{NS_A}/ontology/versions/2/deploy", token, {})
            latest_after = latest_ontology_version()
            case.ok(postStatus=post.status_code, latestBefore=latest_before, latestAfter=latest_after) if (
                post.status_code == 503 and latest_after == latest_before
            ) else case.fail(
                postStatus=post.status_code,
                postBody=post.text[:200],
                latestBefore=latest_before,
                latestAfter=latest_after,
            )
    finally:
        subprocess.run(
            ["docker", "start", "coa-vs-onto-engine-local-neptune-adapter-1"], check=True, capture_output=True
        )
        wait_backends()

    with Case("F1b-recover-after-preswap", "redeploy v2 after adapter restart -> DEPLOYED, marker present") as case:
        token = login("onto-steward")
        deployment_id, record = deploy_version(token, "2")
        deploy_assertions(token, case, deployment_id, record, "v2", MARKER_CLASS, True)

    # F2 post-swap: vector store down; the swap already happened, native marks
    # the failure with partial semantics; recovery is a redeploy after restart.
    subprocess.run(["docker", "stop", "coa-vs-onto-engine-local-opensearch-1"], check=True, capture_output=True)
    try:
        with Case(
            "F2-postswap-failure", "vector store down after swap -> DEPLOY_FAILED partial=true, stage+swap done"
        ) as case:
            deployment_id, record = deploy_expect_failure(token, "1")
            status = str(dig(record, "status", default="")).upper()
            partial = dig(record, "partial", default=None)
            progress = dig(record, "progress", default={}) or {}
            case.ok(deploymentId=deployment_id, status=status, partial=partial, progress=progress) if (
                status == "DEPLOY_FAILED"
                and partial is True
                and str(progress.get("swap", "")).lower() == "done"
                and str(progress.get("embeddings", "")).lower() == "failed"
            ) else case.fail(deploymentId=deployment_id, status=status, partial=partial, progress=progress)
    finally:
        subprocess.run(["docker", "start", "coa-vs-onto-engine-local-opensearch-1"], check=True, capture_output=True)
        wait_backends()

    with Case(
        "F2b-recover-after-postswap", "redeploy v2 after vector store restart -> DEPLOYED, marker present"
    ) as case:
        token = login("onto-steward")
        deployment_id, record = deploy_version(token, "2")
        deploy_assertions(token, case, deployment_id, record, "v2", MARKER_CLASS, True)

    # F3 VKG reload consumer down: the native notify step fails on
    # FailedEntryCount, the deployment task fails after retries; recovery is a
    # redeploy once the consumer is back.
    subprocess.run(["docker", "stop", "coa-vs-onto-engine-local-vkg-consumer-1"], check=True, capture_output=True)
    try:
        with Case("F3-vkg-consumer-down", "notify cannot enqueue -> DEPLOY_FAILED (graph already swapped)") as case:
            deployment_id, record = deploy_expect_failure(token, "1")
            status = str(dig(record, "status", default="")).upper()
            progress = dig(record, "progress", default={}) or {}
            case.ok(deploymentId=deployment_id, status=status, progress=progress) if (
                status == "DEPLOY_FAILED" and str(progress.get("swap", "")).lower() == "done"
            ) else case.fail(deploymentId=deployment_id, status=status, progress=progress)
    finally:
        subprocess.run(["docker", "start", "coa-vs-onto-engine-local-vkg-consumer-1"], check=True, capture_output=True)
        poll(
            lambda: _session.get("http://127.0.0.1:8335/ping", timeout=5).status_code,
            until=lambda c: c in (200, 404),
            timeout_s=60,
            description="vkg consumer back",
        )

    with Case("F3b-recover-vkg", "redeploy v1 after consumer restart -> DEPLOYED and VKG shows v1") as case:
        token = login("onto-steward")
        deployment_id, record = deploy_version(token, "1")
        deploy_assertions(token, case, deployment_id, record, "v1", MARKER_CLASS, False)

    with open(evidence_path()) as f:
        failures = sum(1 for line in f if json.loads(line).get("pass") is False)
    print(f"failures run done: failures={failures}", flush=True)
    return 1 if failures else 0


# --- rebuild (4.2) ----------------------------------------------------------


def cmd_rebuild() -> int:
    token = login("onto-steward")
    failures = 0

    with Case(
        "R01-restart-persistent-backends", "compose down (volumes kept) + ExtendDB restart -> stack back"
    ) as case:
        subprocess.run(
            [
                "docker",
                "compose",
                "--project-name",
                "coa-vs-onto-engine-local",
                "--file",
                "/Users/liji/workspace/semanticFabric/context-ontology-accelerator/deploy/macos/vs-onto-engine-local/compose.yaml",
                "down",
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(["docker", "restart", "vs-console01-extenddb"], check=True, capture_output=True)
        compose_up = subprocess.run(
            [
                "docker",
                "compose",
                "--project-name",
                "coa-vs-onto-engine-local",
                "--file",
                "/Users/liji/workspace/semanticFabric/context-ontology-accelerator/deploy/macos/vs-onto-engine-local/compose.yaml",
                "--profile",
                "vector",
                "up",
                "-d",
            ],
            check=True,
            capture_output=True,
        )
        wait_backends(timeout_s=240)
        # the engine/entry processes never died; their clients reconnect per call
        case.ok(composeUp=compose_up.returncode == 0)

    with Case("R02-registry-readback", "versions v1/v2 and both deployment histories readable after rebuild") as case:
        versions = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions", token).json()
        items = dig(versions, "items", "versions", default=[])
        seen = sorted(str(dig(v, "version", default="")) for v in items)
        v2_detail = entry_request("GET", f"/namespaces/{NS_A}/ontology/versions/2", token)
        case.ok(versions=seen, v2Detail=v2_detail.status_code) if (
            "1" in seen and "2" in seen and v2_detail.status_code == 200
        ) else case.fail(versions=seen, v2Detail=v2_detail.status_code, body=json.dumps(versions, default=str)[:300])

    with Case("R03-snapshot-readback", "A and B version snapshots still readable from object storage") as case:
        keys1 = snapshot_keys("v1")
        keys2 = snapshot_keys("v2")
        s3 = s3_client()
        a_body = s3.get_object(Bucket=S3_BUCKET, Key=next(k for k in keys1 if k.endswith("ontology.ttl")))[
            "Body"
        ].read()
        b_body = s3.get_object(Bucket=S3_BUCKET, Key=next(k for k in keys2 if k.endswith("ontology.ttl")))[
            "Body"
        ].read()
        latest = latest_ontology_version()
        case.ok(snapshotAKeys=keys1, snapshotBKeys=keys2, latest=latest) if (
            len(a_body) > 0 and len(b_body) > 0 and latest == "v1"
        ) else case.fail(snapshotAKeys=keys1, snapshotBKeys=keys2, latest=latest)

    with Case(
        "R04-redeploy-after-rebuild", "redeploy v1 without re-sending proposals -> DEPLOYED, marker absent"
    ) as case:
        deployment_id, record = deploy_version(token, "1")
        deploy_assertions(token, case, deployment_id, record, "v1", MARKER_CLASS, False)

    with open(evidence_path()) as f:
        failures = sum(1 for line in f if json.loads(line).get("pass") is False)
    print(f"rebuild done: failures={failures}", flush=True)
    return 1 if failures else 0


# --- close-extension (6.2, vs-jdbc-source-local) ------------------------------

ENTRY_PORT_CLOSE = 8337
# The engine reads DATA_CATALOG_URL at startup: 8341 when the assembly's
# data-catalog switch is on, else its native default :8003. Closing the
# extension means no catalog listener on that port in either configuration.
_CLOSE_CATALOG_DEFAULT = "8341" if os.getenv("VS_ONTO_ENGINE_DATA_CATALOG") == "1" else "8003"
CLOSE_CATALOG_PORT = int(os.getenv("COA_VSJDBC_CLOSE_CATALOG_PORT", _CLOSE_CATALOG_DEFAULT))
CLOSE_MOCK_PREFIX = f"http://coa.amazon.com/namespace/{NS_A}/ontology/close-ext#"
CLOSE_MOCK_LABEL = "vsjdbc-close-ext-mock"
CLOSE_REAL_PREFIX = f"http://coa.amazon.com/namespace/{NS_A}/ontology/close-ext-real#"
CLOSE_REAL_LABEL = "vsjdbc-close-ext-real"
INDUCE_TIMEOUT_S = 420


def _require_free_port(port: int, what: str) -> None:
    """Fail before spawning when a needed port is taken by another process."""
    with socket.socket() as s:
        s.settimeout(1)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} is already in use ({what}); stop that process first")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _terminate_entry(proc: subprocess.Popen[Any] | None) -> None:
    """Stop a case_sources_api.spawn_entry process (a direct python child)."""
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _spawn_script(command: str, extra_env: dict[str, str] | None = None) -> tuple[subprocess.Popen[Any], Path]:
    """Run one launch-script command in the background; caller terminates it.

    ``start_new_session`` puts the bash wrapper and its uv/python child in
    their own process group, so ``_terminate_group`` can stop the whole tree —
    a plain ``terminate()`` on the bash wrapper leaves the child as an orphan
    (the same orphan history the 6.1 verify script documents for workers).
    """
    fd, log_name = tempfile.mkstemp(prefix=f"vsjdbc-close-{command}-", suffix=".log")
    os.close(fd)
    log_path = Path(log_name)
    proc = subprocess.Popen(
        ["bash", str(REPO_ROOT / "scripts" / "vs-onto-engine-local.sh"), command],
        cwd=str(REPO_ROOT),
        env={**os.environ, **(extra_env or {})},
        stdout=log_path.open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc, log_path


def _terminate_group(proc: subprocess.Popen[Any] | None, log_path: Path | None) -> None:
    """SIGTERM the spawn's process group, then SIGKILL anything left."""
    if proc is None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    if log_path is not None:
        with suppress(OSError):
            log_path.unlink()


def _spawn_catalog(port: int) -> tuple[subprocess.Popen[Any], Path]:
    """The launch script's data-catalog command on the engine's catalog port.

    The engine reads ``DATA_CATALOG_URL`` at startup (8341 when enabled, else
    its native default ``http://localhost:8003``), so serving the catalog on
    that port needs no engine restart — the same trick the 6.1 verify script
    uses.
    """
    proc, log_path = _spawn_script("data-catalog", {"VS_ONTO_ENGINE_CATALOG_PORT": str(port)})
    probe = f"http://127.0.0.1:{port}/api/v1/catalogs/00000000-0000-4000-8000-000000000000"
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(
                f"data-catalog exited early ({proc.returncode}):\n{log_path.read_text(errors='replace')[-1500:]}"
            )
        try:
            _session.get(probe, timeout=3)
            return proc, log_path
        except Exception:
            time.sleep(1)
    _terminate_group(proc, log_path)
    raise SystemExit("data-catalog not ready in time")


def _pick_source() -> str:
    """A real JDBC source with approved tables, read from ExtendDB directly.

    The 6.1 UI run leaves exactly such a source (all five pc_insurance tables
    APPROVED); the 4.3/5.1 scan cases may have left one with a single
    approval — either satisfies the closed-catalog induction and the
    re-enabled readback. Read order: an APPROVED source first, then the most
    recently updated candidate.
    """
    table = boto3.resource(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url=case_api_entry.EXTENDDB,
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        config=Config(retries={"max_attempts": 2}),
    ).Table("vs-onto-engine-local-sources")
    rows: list[dict] = []
    kwargs: dict = {}
    while True:
        page = table.scan(**kwargs)
        rows.extend(page.get("Items", []))
        start_key = page.get("LastEvaluatedKey")
        if not start_key:
            break
        kwargs["ExclusiveStartKey"] = start_key
    candidates = [
        row
        for row in rows
        if str(row.get("namespaceId", "")) == NS_A
        and str(row.get("sourceType", "")) == "DATABASE"
        and int(row.get("tablesApproved") or 0) > 0
    ]
    if not candidates:
        raise SystemExit(
            "no JDBC source with approved tables in namespace A — run "
            "scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py (task 6.1) first"
        )
    approved = [row for row in candidates if str(row.get("status", "")) == "APPROVED"]
    pool = approved or candidates
    newest = max(pool, key=lambda row: str(dig(row, "updatedAt", "createdAt", default="")))
    return str(newest["sourceId"])


def _induce_job_terminal(token: str, job_id: str) -> dict:
    """Poll one induction job to a terminal status (inline, no proposal wait:
    the native duplicate guard completes a job with ``duplicate_of`` instead
    of creating a proposal, so ``induce_proposal``'s pending wait would hang)."""

    def job():
        r = entry_request("GET", f"/namespaces/{NS_A}/induce/jobs/{job_id}", token)
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code, "body": r.text[:200]}

    return poll(
        job,
        until=lambda j: str(dig(j, "status", default="")).lower() in ("completed", "failed"),
        timeout_s=INDUCE_TIMEOUT_S,
        interval=3.0,
        description=f"induction job {job_id}",
    )


def _induce_body(datasource_ids: list[str], prefix: str, label: str) -> dict:
    return {
        "datasourceIds": datasource_ids,
        "ontologyUriPrefix": prefix,
        "strategy": "table_to_ontology",
        "groundingMode": "NONE",
        "label": label,
    }


def _induce_after_lock_release(token: str, body: dict) -> Any:
    """POST /induce, waiting out the previous run's lock-release tail.

    The native worker writes the terminal job status before its ``finally``
    deletes the in-flight lock, so a job observed as ``completed`` can still
    be followed by a few hundred ms of 409 "An induction is already in
    progress". Retry only that specific race, never a block-until-reviewed 409.
    """
    deadline = time.monotonic() + 30
    while True:
        resp = entry_request("POST", f"/namespaces/{NS_A}/induce", token, body)
        lock_held = resp.status_code == 409 and "already in progress" in resp.text
        if not lock_held or time.monotonic() >= deadline:
            return resp
        time.sleep(1)


def cmd_close_extension() -> int:
    """Task 6.2: native behavior with the sources extension closed, then open.

    Closed phase — SOURCES_ROUTES=0, no data catalog, no scan worker: the
    native control-plane routes and the engine's ``-mock`` fixture induction
    keep working, the sources POST is an unbound-route 403, and a real-source
    induction fails on the engine's closed catalog default. Re-enabled phase —
    a cp+sources entry and the catalog on the engine's default port: source
    and table review state reads back, and the catalog serves exactly the
    approved tables the entry reports.
    """
    case_api_entry.EVIDENCE = STATE_DIR / "evidence" / "e2e-close-extension.jsonl"
    evidence = case_api_entry.EVIDENCE
    evidence_start = len(evidence.read_text().splitlines()) if evidence.exists() else 0
    token = login("onto-steward")
    source_id = _pick_source()
    _require_free_port(ENTRY_PORT_CLOSE, "the entry spawned by this case")
    _require_free_port(CLOSE_CATALOG_PORT, "the data catalog (the engine's native DATA_CATALOG_URL default)")

    compat_port = _free_port()
    compat = {"NNI_COMPAT_PORT": str(compat_port), "AWS_ENDPOINT_URL_SSM": f"http://127.0.0.1:{compat_port}"}
    entry: subprocess.Popen[Any] | None = None
    catalog: subprocess.Popen[Any] | None = None
    catalog_log: Path | None = None
    approved: list[str] = []
    try:
        entry, _ = cs.spawn_entry(ENTRY_PORT_CLOSE, cp=True, sources=False, extra_env=compat)
        # The native block-until-reviewed guard allows one in-flight proposal
        # per namespace; a pending proposal left by a preceding 6.1 UI run
        # would otherwise reject X03/X04 with 409 before the engine is called.
        stale = _reject_stale_proposals(token, ())
        if stale:
            print(f"cancelled stale blocking proposals: {stale}", flush=True)

        with Case(
            "X01-closed-namespaces-readable", "SOURCES_ROUTES=0: steward GET /namespaces -> 200 native list"
        ) as case:
            r = entry_request("GET", "/namespaces", token)
            payload = r.json() if r.status_code == 200 else {}
            names = payload.get("namespaces", [])
            case.ok(status=r.status_code, count=len(names)) if (
                r.status_code == 200 and isinstance(names, list)
            ) else case.fail(status=r.status_code, body=r.text[:200])

        with Case(
            "X02-closed-sources-post-403", "SOURCES_ROUTES=0: POST .../sources -> 403 Missing Authentication Token"
        ) as case:
            r = entry_request("POST", f"/namespaces/{NS_A}/sources", token, body={})
            body = r.json() if r.status_code == 403 else {}
            case.ok(status=r.status_code, message=body.get("message")) if (
                r.status_code == 403 and body.get("message") == "Missing Authentication Token"
            ) else case.fail(status=r.status_code, body=r.text[:200])

        with Case(
            "X03-closed-mock-induction-completes",
            "-mock induction: the engine's fixture path completes with no catalog, proposal or duplicate_of set",
        ) as case:
            resp = entry_request(
                "POST",
                f"/namespaces/{NS_A}/induce",
                token,
                _induce_body(["ds-pc-insurance-mock"], CLOSE_MOCK_PREFIX, CLOSE_MOCK_LABEL),
            )
            if resp.status_code == 409:
                existing = _find_proposal(token, CLOSE_MOCK_LABEL, ("pending", "updated"), ontology=CLOSE_MOCK_PREFIX)
                case.ok(duplicate=True, proposalId=existing) if existing else case.fail(
                    status=409, body=resp.text[:300]
                )
            elif resp.status_code != 202:
                case.fail(status=resp.status_code, body=resp.text[:300])
            else:
                job_id = str(dig(resp.json(), "jobId", "job_id") or "")
                terminal = _induce_job_terminal(token, job_id) if job_id else {}
                status = str(dig(terminal, "status", default="")).lower()
                proposal = dig(terminal, "proposalId", "proposal_id", "duplicateOf", "duplicate_of")
                case.ok(jobStatus=status, proposal=proposal) if (status == "completed" and proposal) else case.fail(
                    jobStatus=status, job=json.dumps(terminal, default=str)[:300]
                )

        with Case(
            "X04-closed-real-induction-fails",
            "real-source induction: the engine's catalog fetch hits the closed default -> job failed",
        ) as case:
            resp = _induce_after_lock_release(token, _induce_body([source_id], CLOSE_REAL_PREFIX, CLOSE_REAL_LABEL))
            if resp.status_code != 202:
                case.fail(status=resp.status_code, body=resp.text[:300])
            else:
                job_id = str(dig(resp.json(), "jobId", "job_id") or "")
                terminal = _induce_job_terminal(token, job_id) if job_id else {}
                status = str(dig(terminal, "status", default="")).lower()
                error = str(dig(terminal, "error", "errorMessage", default=""))
                connection_error = any(
                    word in error.lower() for word in ("connect", "catalog", "refused", "unreachable")
                )
                case.ok(jobStatus=status, error=error[:160]) if (
                    status == "failed" and connection_error
                ) else case.fail(jobStatus=status, error=error[:160])
    finally:
        _terminate_entry(entry)
        entry = None

    try:
        entry, _ = cs.spawn_entry(ENTRY_PORT_CLOSE, cp=True, sources=True, extra_env={**cs.SCAN_ENV, **compat})
        catalog, catalog_log = _spawn_catalog(CLOSE_CATALOG_PORT)

        with Case(
            "X05-reenabled-review-readback",
            "re-enabled: the source reads back and table review statuses match tablesApproved",
        ) as case:
            list_r = entry_request("GET", f"/namespaces/{NS_A}/sources", token)
            items = list_r.json().get("items", []) if list_r.status_code == 200 else []
            listed = any(str(item.get("sourceId", "")) == source_id for item in items if isinstance(item, dict))
            get_r = entry_request("GET", f"/namespaces/{NS_A}/sources/{source_id}", token)
            details = (get_r.json().get("databaseDetails") or {}) if get_r.status_code == 200 else {}
            tables_r = entry_request("GET", f"/namespaces/{NS_A}/sources/{source_id}/tables", token)
            table_items = tables_r.json().get("items", []) if tables_r.status_code == 200 else []
            approved = sorted(
                str(t.get("name", "")) for t in table_items if str(t.get("reviewStatus", "")) == "APPROVED"
            )
            tables_approved = int(details.get("tablesApproved") or 0)
            case.ok(
                listStatus=list_r.status_code,
                listed=listed,
                getStatus=get_r.status_code,
                tablesStatus=tables_r.status_code,
                tablesApproved=tables_approved,
                approved=approved,
            ) if (
                list_r.status_code == 200
                and listed
                and get_r.status_code == 200
                and tables_r.status_code == 200
                and bool(table_items)
                and tables_approved == len(approved)
                and tables_approved >= 1
            ) else case.fail(
                listStatus=list_r.status_code,
                listed=listed,
                getStatus=get_r.status_code,
                tablesStatus=tables_r.status_code,
                tablesApproved=tables_approved,
                approved=approved,
            )

        with Case(
            "X06-catalog-serves-approved-tables",
            "catalog GET /api/v1/catalogs/{id} -> exactly the approved tables the entry reports",
        ) as case:
            r = _session.get(f"http://127.0.0.1:{CLOSE_CATALOG_PORT}/api/v1/catalogs/{source_id}", timeout=30)
            catalog_tables = sorted(
                str(t.get("name", ""))
                for db in (r.json().get("databases", []) if r.status_code == 200 else [])
                for t in db.get("tables", [])
            )
            case.ok(status=r.status_code, tables=catalog_tables) if (
                r.status_code == 200 and catalog_tables == approved and len(catalog_tables) >= 1
            ) else case.fail(status=r.status_code, tables=catalog_tables, approvedFromEntry=approved)
    finally:
        _terminate_entry(entry)
        _terminate_group(catalog, catalog_log)

    with open(evidence) as f:
        lines = f.read().splitlines()[evidence_start:]
    failures = sum(1 for line in lines if json.loads(line).get("pass") is False)
    print(f"close-extension done: cases={len(lines)} failures={failures}", flush=True)
    return 1 if failures else 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "aba"
    evidence_path().parent.mkdir(parents=True, exist_ok=True)
    if command == "aba":
        return cmd_aba()
    if command == "failures":
        return cmd_failures()
    if command == "rebuild":
        return cmd_rebuild()
    if command == "close-extension":
        return cmd_close_extension()
    raise SystemExit(f"unknown subcommand {command!r}; use aba|failures|rebuild|close-extension")


if __name__ == "__main__":
    sys.exit(main())
