# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""tasks 2.1 + 2.6 — native registry operations against ExtendDB (real SDK path).

Drives the UNMODIFIED native modules (coa_ontology.versions.registry +
dynamo_store) with AWS_ENDPOINT_URL_DYNAMODB pointed at the local ExtendDB
demo endpoint, on tables dedicated to this change:

    DYNAMODB_TABLE=vs-onto-engine-local-ontology
    IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency

Cases (evidence JSONL goes to ~/.coa-vs-onto-engine-local/evidence/):
  2.1 C1-C6  version reservation, concurrency, lineage, consistent read,
             reverse pagination, stale publish sweep
  2.6 T1-T9  TransactWriteItems atomicity + cancellation-reason ordering,
             deploy lock contention / stale takeover / fenced checkpoint,
             fenced DEPLOYED release, partial sweep semantics

Run:  scripts/vs-onto-engine-local.sh dynamo-cases
(the script exports the endpoint env first; ONTOLOGY_VERSION_STALE_SECONDS is
left at its native 1800 — no case sleeps through staleness, stale rows are
seeded by backdating updated_at instead).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from coa_ontology import dynamo_store
from coa_ontology.versions import registry

EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"
# Fresh namespace per run: cases assume an empty namespace and are re-runnable.
NS = str(uuid.uuid4())


def _now() -> datetime:
    return registry._now()


class Case:
    def __init__(self, cases: list[dict], name: str) -> None:
        self.name = name
        self.cases = cases
        self.failures: list[str] = []

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        self.cases.append({"case": f"{self.name}/{label}", "ok": ok, "detail": detail})
        if not ok:
            self.failures.append(f"{self.name}/{label}: {detail}")
            print(f"  FAIL {self.name}/{label}: {detail}")
        else:
            print(f"  ok   {self.name}/{label}" + (f" ({detail})" if detail else ""))


def _backdate(item: dict, seconds: int) -> None:
    """Backdate updated_at on a raw item and rewrite it (seeds staleness without sleeping)."""
    item["updated_at"] = (_now() - timedelta(seconds=seconds)).isoformat()
    dynamo_store._get_table().put_item(Item=item)


def case_21(cases: list[dict]) -> None:
    c = Case(cases, "2.1")
    ns = NS
    # C1 concurrent reservation: exactly one winner, loser told the number was taken
    results: list[tuple[str, str | None]] = []
    errors: list[str] = []

    def reserve() -> None:
        try:
            results.append(
                registry.reserve_next_version(
                    ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p1", created_by="tester"
                )
            )
        except registry.PublishInProgressError as e:
            errors.append(str(e))

    threads = [threading.Thread(target=reserve) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    c.check("C1-one-winner", len(results) == 1 and len(errors) == 1, f"winners={len(results)} losers={len(errors)}")
    c.check(
        "C1-first-version",
        bool(results) and results[0][0] == 1 and results[0][1] is None,
        f"v={results[0] if results else None}",
    )

    # C2 PUBLISHING blocks the next reservation
    try:
        registry.reserve_next_version(
            ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p2", created_by="tester"
        )
        c.check("C2-publishing-blocks", False, "second reserve while PUBLISHING succeeded")
    except registry.PublishInProgressError as e:
        c.check("C2-publishing-blocks", "still publishing" in str(e), str(e))

    # C3 lineage + publish transition
    registry.mark_published(
        ns, 1, files={"vkg/ontology.ttl": "f1"}, diff_summary={"classes": 3}, source_proposals=["p1"]
    )
    v1 = registry.get_version(ns, 1)
    c.check(
        "C3-published",
        v1 and v1["status"] == "PUBLISHED" and v1["files"].get("vkg/ontology.ttl") == "f1",
        str(v1 and v1["status"]),
    )
    v2v, v2p = registry.reserve_next_version(
        ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p2", created_by="tester"
    )
    c.check("C3-parent-lineage", v2v == 2 and v2p == 1, f"v{v2v} parent={v2p}")
    registry.mark_published(
        ns, 2, files={"vkg/ontology.ttl": "f2"}, diff_summary={"classes": 4}, source_proposals=["p2"]
    )

    # C4 consistent read right after write
    head = registry.head_version(ns)
    c.check("C4-consistent-head", head and head["version"] == 2, str(head and head["version"]))

    # C5 reverse pagination completeness: 3 more versions, list newest-first, no gaps
    for i in range(3, 6):
        v, p = registry.reserve_next_version(
            ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id=f"p{i}", created_by="tester"
        )
        registry.mark_published(ns, v, files={"vkg/ontology.ttl": f"f{i}"}, diff_summary={}, source_proposals=[f"p{i}"])
    versions = registry.list_versions(ns)
    order = [v["version"] for v in versions]
    c.check("C5-reverse-order", order == [5, 4, 3, 2, 1], str(order))
    c.check(
        "C5-parent-chain",
        [v["parent_version"] for v in reversed(versions)] == [None, 1, 2, 3, 4],
        str([v["parent_version"] for v in versions]),
    )

    # C6 stale PUBLISHING sweep keeps the number as a gap, next reserve skips it
    v6, _ = registry.reserve_next_version(
        ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p6", created_by="tester"
    )
    raw = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns), "SK": registry._version_sk(6)})["Item"]
    _backdate(raw, registry.PUBLISH_STALE_SECONDS + 10)
    swept = registry.get_version(ns, 6)
    c.check("C6-swept-failed", swept and swept["status"] == "PUBLISH_FAILED", str(swept and swept["status"]))
    v7, _ = registry.reserve_next_version(
        ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p7", created_by="tester"
    )
    c.check("C6-gap-skipped", v7 == 7, f"next={v7}")


def case_26(cases: list[dict]) -> None:
    c = Case(cases, "2.6")
    ns = str(uuid.uuid4())  # fresh: bootstrap txn needs no pre-existing rows

    # -- bootstrap transaction -------------------------------------------
    # T3 success path first (clean namespace active row may not exist yet):
    v, _ = registry.reserve_next_version(
        ns,
        ontology_id="urn:demo:onto",
        source="proposal",
        source_proposal_id="p-boot",
        created_by="tester",
        require_first=False,
    )
    # make v the PUBLISHING row and try commit; ACTIVE must not exist yet
    registry.mark_published(ns, v, files={}, diff_summary={}, source_proposals=[])
    # reserve another PUBLISHING row for the bootstrap transaction
    vb, _ = registry.reserve_next_version(
        ns, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p-boot2", created_by="tester"
    )

    # T1 single condition failure: ACTIVE already exists -> whole txn rolls back
    dynamo_store._get_table().put_item(
        Item={
            "PK": registry._pk(ns),
            "SK": registry._ACTIVE_SK,
            "version": v,
            "deployment_id": "bootstrap",
            "deployed_by": "tester",
            "deployed_at": _now().isoformat(),
            "updated_at": _now().isoformat(),
        }
    )
    try:
        registry.commit_bootstrap_version(ns, vb, files={}, diff_summary={}, source_proposals=[])
        c.check("T1-active-exists", False, "bootstrap committed despite existing ACTIVE")
    except registry.ActiveExistsError:
        c.check("T1-active-exists", True, "ActiveExistsError")
    except registry.VersionStateError as e:
        c.check("T1-active-exists", False, f"wrong priority: {e}")
    row = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns), "SK": registry._version_sk(vb)})["Item"]
    c.check("T1-rolled-back", row["status"] == "PUBLISHING", str(row["status"]))

    # T2 both conditions fail at once: version no longer PUBLISHING + ACTIVE exists
    registry.mark_publish_failed(ns, vb, "pre-failed for T2")
    try:
        registry.commit_bootstrap_version(ns, vb, files={}, diff_summary={}, source_proposals=[])
        c.check("T2-both-failed-priority", False, "bootstrap committed despite failed row")
    except registry.VersionStateError as e:
        c.check("T2-both-failed-priority", "no longer PUBLISHING" in str(e), f"version-state conflict first: {e}")
    except registry.ActiveExistsError as e:
        c.check("T2-both-failed-priority", False, f"ACTIVE conflict reported first: {e}")

    # T3 success path (fresh namespace): both writes land atomically
    ns3 = str(uuid.uuid4())
    v3, _ = registry.reserve_next_version(
        ns3, ontology_id="urn:demo:onto", source="proposal", source_proposal_id="p3", created_by="tester"
    )
    registry.commit_bootstrap_version(ns3, v3, files={"vkg/ontology.ttl": "f"}, diff_summary={}, source_proposals=[])
    active = registry.get_active(ns3)
    row3 = registry.get_version(ns3, v3)
    c.check(
        "T3-atomic-commit",
        active
        and active["version"] == v3
        and row3
        and row3["status"] == "PUBLISHED"
        and active["deployment_id"] == "bootstrap",
        f"active={active and active['version']} row={row3 and row3['status']}",
    )

    # -- deploy lock -------------------------------------------------------
    d1, d2 = registry.new_deployment_id(), registry.new_deployment_id()
    registry.create_deployment(ns3, d1, version=v3, requested_by="tester", acknowledged_breaking_metrics=[])
    registry.create_deployment(ns3, d2, version=v3, requested_by="tester", acknowledged_breaking_metrics=[])
    registry.acquire_deploy_lock(ns3, d1)
    try:
        registry.acquire_deploy_lock(ns3, d2)
        c.check("T4-lock-held", False, "second acquire succeeded")
    except registry.DeployLockHeldError as e:
        c.check("T4-lock-held", str(d1) in str(e), f"holder named: {e}")

    # T5 stale takeover: backdate the lock heartbeat beyond STALE_SECONDS
    lock = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns3), "SK": registry._LOCK_SK})["Item"]
    lock["heartbeat_ts"] = int(_now().timestamp()) - registry.STALE_SECONDS - 10
    lock["updated_at"] = (_now() - timedelta(seconds=registry.STALE_SECONDS + 10)).isoformat()
    dynamo_store._get_table().put_item(Item=lock)
    registry.acquire_deploy_lock(ns3, d2)
    c.check("T5-takeover", registry.deploy_lock_holder(ns3) == d2, f"holder={registry.deploy_lock_holder(ns3)}")

    # T6 old holder fenced out of every gated write
    try:
        registry.checkpoint_deployment(ns3, d1, step="stage")
        c.check("T6-fenced-checkpoint", False, "old holder checkpoint succeeded")
    except registry.DeployLockLostError:
        c.check("T6-fenced-checkpoint", True, "DeployLockLostError")
    try:
        registry.finish_deployment(ns3, d1, status="DEPLOYED", partial=False, progress={}, error="")
        c.check("T6-fenced-finish", False, "old holder reported success")
    except registry.DeployLockLostError:
        c.check("T6-fenced-finish", True, "DeployLockLostError")
    registry.release_deploy_lock(ns3, d1)
    c.check("T6-release-noop", registry.deploy_lock_holder(ns3) == d2, f"lock still {registry.deploy_lock_holder(ns3)}")

    # T7 checkpoint writes progress + heartbeat in one transaction
    registry.checkpoint_deployment(ns3, d2, progress={"stage": "stage"})
    deploy_row = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns3), "SK": registry._deploy_sk(d2)})[
        "Item"
    ]
    lock_row = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns3), "SK": registry._LOCK_SK})["Item"]
    c.check(
        "T7-progress+heartbeat",
        deploy_row.get("progress", {}).get("stage") == "stage"
        and int(lock_row["heartbeat_ts"]) >= int(_now().timestamp()) - 5,
        f"progress={deploy_row.get('progress')}",
    )

    # T9a sweep of a DEPLOYING row that had NOT staged -> partial=False (moved nothing)
    ns4 = str(uuid.uuid4())
    d3 = registry.new_deployment_id()
    registry.create_deployment(ns4, d3, version=1, requested_by="tester", acknowledged_breaking_metrics=[])
    raw = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns4), "SK": registry._deploy_sk(d3)})["Item"]
    _backdate(raw, registry.STALE_SECONDS + 10)
    swept = registry.get_deployment(ns4, d3)
    c.check(
        "T9a-sweep-pre-stage",
        swept and swept["status"] == "DEPLOY_FAILED" and swept.get("partial") is False,
        f"status={swept and swept['status']} partial={swept and swept.get('partial')}",
    )
    c.check("T9a-lock-freed", registry.deploy_lock_holder(ns4) is None, "lock released by sweep")

    # T9b sweep AFTER stage checkpoint -> partial=True (a MOVE may have landed)
    d4 = registry.new_deployment_id()
    registry.create_deployment(ns4, d4, version=1, requested_by="tester", acknowledged_breaking_metrics=[])
    registry.acquire_deploy_lock(ns4, d4)
    registry.checkpoint_deployment(ns4, d4, progress={"stage": "done"})
    raw = dynamo_store._get_table().get_item(Key={"PK": registry._pk(ns4), "SK": registry._deploy_sk(d4)})["Item"]
    _backdate(raw, registry.STALE_SECONDS + 10)
    swept = registry.get_deployment(ns4, d4)
    c.check(
        "T9b-sweep-post-stage",
        swept and swept["status"] == "DEPLOY_FAILED" and swept.get("partial") is True,
        f"partial={swept and swept.get('partial')}",
    )

    # T8 success finish releases the lock in the SAME transaction
    ns5 = str(uuid.uuid4())
    d5 = registry.new_deployment_id()
    registry.create_deployment(ns5, d5, version=1, requested_by="tester", acknowledged_breaking_metrics=[])
    registry.acquire_deploy_lock(ns5, d5)
    registry.checkpoint_deployment(ns5, d5, step="notify")
    registry.finish_deployment(ns5, d5, status="DEPLOYED", partial=False, progress={"notify": "done"}, error="")
    dep = registry.get_deployment(ns5, d5)
    c.check(
        "T8-deployed",
        dep
        and dep["status"] == "DEPLOYED"
        and dep.get("partial") is False
        and dep.get("progress", {}).get("notify") == "done",
        str(dep and dep["status"]),
    )
    c.check("T8-lock-released", registry.deploy_lock_holder(ns5) is None, "lock gone in same txn")


def _ensure_tables() -> None:

    client = dynamo_store._get_table().meta.client
    endpoint = client.meta.endpoint_url
    definitions = [
        (
            dynamo_store.TABLE_NAME,
            [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            [{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        ),
        (
            os.getenv("IDEMPOTENCY_TABLE", "idempotency"),
            [{"AttributeName": "PK", "AttributeType": "S"}],
            [{"AttributeName": "PK", "KeyType": "HASH"}],
        ),
    ]
    existing = set(client.list_tables().get("TableNames", []))
    for name, attrs, keys in definitions:
        if name not in existing:
            client.create_table(
                TableName=name, AttributeDefinitions=attrs, KeySchema=keys, BillingMode="PAY_PER_REQUEST"
            )
            print(f"table {name} created")
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        names = set(client.list_tables().get("TableNames", []))
        statuses = [client.describe_table(TableName=d[0])["Table"]["TableStatus"] for d in definitions if d[0] in names]
        if len(statuses) == len(definitions) and all(st == "ACTIVE" for st in statuses):
            return
        time.sleep(0.5)
    raise RuntimeError(f"tables did not become ACTIVE in time (endpoint={endpoint})")


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_tables()
    endpoint = dynamo_store._get_table().meta.client.meta.endpoint_url
    print(
        f"endpoint={endpoint} table={dynamo_store._get_table().name} "
        f"stale={registry.STALE_SECONDS}s publish_stale={registry.PUBLISH_STALE_SECONDS}s"
    )
    assert "127.0.0.1" in endpoint, f"endpoint must be local: {endpoint}"
    cases: list[dict] = []
    t0 = time.perf_counter()
    case_21(cases)
    case_26(cases)
    elapsed = time.perf_counter() - t0
    out = EVIDENCE_DIR / "dynamo-cases.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for row in cases:
            f.write(
                json.dumps(
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "endpoint": endpoint,
                        "table": dynamo_store._get_table().name,
                        **row,
                    }
                )
                + "\n"
            )
    ok = sum(1 for r in cases if r["ok"])
    print(f"\n{ok}/{len(cases)} cases passed in {elapsed:.1f}s -> {out}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
