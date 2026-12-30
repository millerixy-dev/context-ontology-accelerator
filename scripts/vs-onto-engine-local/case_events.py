# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""task 2.5 — PutEvents contract + KubernetesVkgReloadConsumer acceptance.

Drives the NATIVE notify step (deploy.emit_ontology_deployed, untouched) with
AWS_ENDPOINT_URL_EVENTBRIDGE pointed at the local PutEvents-compatible
endpoint (:8334), and asserts the whole hand-over chain:

  E1  native emit -> adapter accepts (FailedEntryCount=0) -> consumer verifies
      DEPLOYED row + latest/ -> vkg reloads -> ontologyVersion matches
  E2  duplicate event -> dropped, VKG not reloaded again
  E3  stale event (older deploymentId) -> dropped, VKG does NOT roll back
  E4  consumer down -> adapter reports FailedEntryCount>0 (native notify step
      retries on that), recovers after the consumer returns
  E5  vkg down -> consumer records reload-failed (with retries)
  E6  missing latest/ manifest -> consumer refuses (VKG would load nothing)

Run:  scripts/vs-onto-engine-local.sh events-cases
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

from coa_ontology.versions import deploy, registry, storage

EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"
COMPOSE = [
    "docker",
    "compose",
    "--project-name",
    "coa-vs-onto-engine-local",
    "--file",
    str(Path(__file__).resolve().parents[2] / "deploy" / "macos" / "vs-onto-engine-local" / "compose.yaml"),
]
CONSUMER_LOG = "http://127.0.0.1:8335/log"
VKG_HEALTH = "http://127.0.0.1:8336/health"


def _get_json(url: str) -> dict:
    deadline = time.monotonic() + 240
    while True:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return json.loads(r.read())
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def wait_version(expected: str) -> dict:
    deadline = time.monotonic() + 240
    while True:
        health = _get_json(VKG_HEALTH)
        if health.get("ontologyVersion") == expected:
            return health
        if time.monotonic() > deadline:
            raise AssertionError(health)
        time.sleep(1)


def wait_action(namespace: str, deployment_id: str, action: str) -> dict:
    deadline = time.monotonic() + 60
    while True:
        events = _get_json(CONSUMER_LOG)["events"]
        found = [e for e in events if e.get("key") == f"{namespace}/{deployment_id}" and e.get("action") == action]
        if found:
            return found[-1]
        if time.monotonic() > deadline:
            raise AssertionError(f"No {action} for {deployment_id}")
        time.sleep(1)


class Case:
    def __init__(self, cases: list[dict], name: str) -> None:
        self.name = name
        self.cases = cases

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        self.cases.append({"case": f"{self.name}/{label}", "ok": ok, "detail": detail})
        print(f"  {'ok  ' if ok else 'FAIL'} {self.name}/{label}" + (f" ({detail})" if detail else ""))


def _seed_deployed(namespace: str, version: int, files: dict[str, str]) -> str:
    """Prepare the native state a real deployment leaves behind: DEPLOYED row + latest/."""
    manifest = {"version": version, "namespace": namespace, "files": {n: {"size": len(b)} for n, b in files.items()}}
    storage.write_snapshot(namespace, version, files, json.dumps(manifest))
    storage.publish_to_latest(namespace, version)
    did = registry.new_deployment_id()
    registry.create_deployment(namespace, did, version=version, requested_by="tester", acknowledged_breaking_metrics=[])
    registry.acquire_deploy_lock(namespace, did)
    registry.finish_deployment(
        namespace, did, status="DEPLOYED", partial=False, progress={"notify": "pending"}, error=""
    )
    return did


def _compose(service: str, action: str) -> None:
    subprocess.run([*COMPOSE, action, service], check=True, capture_output=True)
    time.sleep(1)


def mapping() -> str:
    """Minimal executable mapping for real Ontop, not the former comment stub."""
    return """@prefix rr: <http://www.w3.org/ns/r2rml#> .
<urn:map> a rr:TriplesMap; rr:logicalTable [ rr:tableName "t" ];
 rr:subjectMap [ rr:template "http://example.org/t/{id}"; rr:class <urn:Thing> ] .
"""


def case_25(cases: list[dict]) -> None:
    c = Case(cases, "2.5")
    ns = str(uuid.uuid4())
    subprocess.run(
        [*COMPOSE, "up", "-d", "--no-deps", "vkg"],
        env={**os.environ, "VKG_NAMESPACE": ns},
        check=True,
        capture_output=True,
    )

    def vi(n):
        return f'<urn:onto:{ns}> <http://www.w3.org/2002/07/owl#versionInfo> "v{n}" .\n'

    files_v1 = {
        "vkg/ontology.ttl": f'# v1 for {ns}\n{vi(1)}<urn:v1> <urn:p> "1" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE t (id INT);\n",
    }

    did_v1 = _seed_deployed(ns, 1, files_v1)

    # E1 native emit end-to-end
    deploy.emit_ontology_deployed(ns, 1, did_v1)
    time.sleep(1.5)
    health = wait_version("v1")
    wait_action(ns, did_v1, "reloaded")
    c.check("E1-putevents-accepted", True, "emit_ontology_deployed returned without FailedEntryCount")
    c.check("E1-vkg-version", health.get("ontologyVersion") == "v1" and health.get("namespace") == ns, str(health))
    log = _get_json(CONSUMER_LOG)["events"]
    e1 = next((e for e in reversed(log) if e.get("key") == f"{ns}/{did_v1}"), None)
    c.check("E1-consumer-reloaded", e1 is not None and e1.get("action") == "reloaded", str(e1 and e1.get("action")))

    # E2 duplicate: same deploymentId again -> dropped, no second reload
    deploy.emit_ontology_deployed(ns, 1, did_v1)
    time.sleep(1)
    log2 = _get_json(CONSUMER_LOG)["events"]
    dup = [e for e in log2 if e.get("key") == f"{ns}/{did_v1}"]
    c.check(
        "E2-duplicate-dropped",
        len(dup) == 1 and dup[0].get("action") == "reloaded",
        f"entries for key: {[e['action'] for e in dup]}",
    )

    # E3 stale: a fresh namespace where v1's event arrives AFTER v2 was deployed
    # (both deployments DEPLOYED, latest/ carries v2) -> dropped, no reload.
    ns_stale = str(uuid.uuid4())
    stale_files_v1 = {
        "vkg/ontology.ttl": f'# stale-v1 {ns_stale}\n{vi(1)}<urn:s1> <urn:p> "1" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE s1 (id INT);\n",
    }
    stale_files_v2 = {
        "vkg/ontology.ttl": f'# stale-v2 {ns_stale}\n{vi(2)}<urn:s2> <urn:p> "2" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE s2 (id INT);\n",
    }
    stale_d1 = _seed_deployed(ns_stale, 1, stale_files_v1)
    _seed_deployed(ns_stale, 2, stale_files_v2)
    health_before = _get_json(VKG_HEALTH)
    deploy.emit_ontology_deployed(ns_stale, 1, stale_d1)  # late replay of v1
    time.sleep(1.5)
    wait_action(ns_stale, stale_d1, "stale-dropped")
    log3 = _get_json(CONSUMER_LOG)["events"]
    stale = [e for e in log3 if e.get("key") == f"{ns_stale}/{stale_d1}"]
    last = stale[-1] if stale else {}
    c.check(
        "E3-no-rollback",
        health_before == _get_json(VKG_HEALTH) and last.get("action") == "stale-dropped",
        f"vkg unchanged={health_before == _get_json(VKG_HEALTH)} "
        f"action={last.get('action')} reason={last.get('reason')}",
    )

    # E3b the mainline continues to v2 and the consumer reloads it
    files_v2 = {
        "vkg/ontology.ttl": f'# v2 for {ns}\n{vi(2)}<urn:v2> <urn:p> "2" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE t (id INT);\n",
    }
    did_v2 = _seed_deployed(ns, 2, files_v2)
    deploy.emit_ontology_deployed(ns, 2, did_v2)
    time.sleep(1.5)
    c.check("E3b-v2-served", wait_version("v2").get("ontologyVersion") == "v2", str(_get_json(VKG_HEALTH)))

    # E4 consumer down -> FailedEntryCount>0; recovery after it returns
    _compose("vkg-consumer", "stop")
    try:
        deploy.emit_ontology_deployed(ns, 2, did_v2)
        c.check("E4-failed-entry-count", False, "put_events succeeded while consumer was down")
    except RuntimeError as e:
        c.check("E4-failed-entry-count", "FailedEntryCount=1" in str(e), str(e)[:80])
    _compose("vkg-consumer", "start")
    time.sleep(1.5)
    deploy.emit_ontology_deployed(ns, 2, did_v2)  # native notify step retried
    time.sleep(1.5)
    c.check("E4-recovery", wait_version("v2").get("ontologyVersion") == "v2", "re-emitted after consumer recovery")

    # E5 vkg down -> consumer records reload-failed (after its own retries)
    _compose("vkg", "stop")
    files_v3 = {
        "vkg/ontology.ttl": f'# v3 for {ns}\n{vi(3)}<urn:v3> <urn:p> "3" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE t (id INT);\n",
    }
    did_v3 = _seed_deployed(ns, 3, files_v3)
    deploy.emit_ontology_deployed(ns, 3, did_v3)
    time.sleep(6)  # consumer retries with backoff
    wait_action(ns, did_v3, "reload-failed")
    log5 = _get_json(CONSUMER_LOG)["events"]
    failed = [e for e in log5 if e.get("key") == f"{ns}/{did_v3}"]
    c.check(
        "E5-reload-failed-recorded",
        bool(failed) and failed[-1].get("action") == "reload-failed",
        str(failed and failed[-1].get("action")),
    )
    _compose("vkg", "start")
    time.sleep(1)

    # E6 latest/ artifact missing (VKG would load nothing) -> consumer refuses.
    # A NEW version snapshot avoids immutability.
    from coa_ontology import dynamo_store as _ds

    files_v4 = {
        "vkg/ontology.ttl": f'# v4 for {ns}\n{vi(4)}<urn:v4> <urn:p> "4" .\n',
        "mappings.r2rml": mapping(),
        "vkg/schema.sql": "CREATE TABLE t (id INT);\n",
    }
    did_v4 = _seed_deployed(ns, 4, files_v4)
    _ds._get_s3().delete_object(Bucket=_ds._S3_BUCKET, Key=storage.latest_key(ns, "ontology.ttl"))
    deploy.emit_ontology_deployed(ns, 4, did_v4)
    time.sleep(1.5)
    wait_action(ns, did_v4, "stale-dropped")
    log6 = _get_json(CONSUMER_LOG)["events"]
    refused = [e for e in log6 if e.get("key") == f"{ns}/{did_v4}" and e.get("action") == "stale-dropped"]
    c.check("E6-missing-artifact-refused", len(refused) >= 1, str(refused and refused[-1].get("reason"))[:90])


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    print("eventbridge=127.0.0.1:8334 consumer=127.0.0.1:8335 vkg=127.0.0.1:8336")
    cases: list[dict] = []
    t0 = time.perf_counter()
    try:
        case_25(cases)
    finally:
        subprocess.run([*COMPOSE, "up", "-d", "--no-deps", "vkg"], check=True, capture_output=True)
    elapsed = time.perf_counter() - t0
    out = EVIDENCE_DIR / "events-cases.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for row in cases:
            f.write(json.dumps({"ts": datetime.now(UTC).isoformat(), **row}) + "\n")
    ok = sum(1 for r in cases if r["ok"])
    print(f"\n{ok}/{len(cases)} cases passed in {elapsed:.1f}s -> {out}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    main()
