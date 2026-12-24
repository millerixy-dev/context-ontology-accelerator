# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""tasks 2.2 + 2.3 — native storage.py and deploy.py graph ops on SeaweedFS + Fuseki.

Drives the UNMODIFIED native modules exactly as the publisher/deployer call
them:

  2.2 (S*)  storage.write_snapshot / read_manifest / presign_version_file /
            publish_to_latest / clear_latest against SeaweedFS 4.59 via
            AWS_ENDPOINT_URL_S3, including immutability, partial-sync
            convergence, missing-manifest refusal and error discrimination.
  2.3 (F*)  the deployer's actual graph transport — neptune_db_graph
            _sparql_query/_sparql_update/_gsp_post_turtle through the local
            Neptune adapter, plus deploy._swap itself (MOVE + marker fencing)
            against ONE Fuseki TDB2 dataset — candidate invisibility,
            concurrent-read switch, rollback on failed update.

Run:  scripts/vs-onto-engine-local.sh storage-cases
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from coa_ontology.stores import neptune_db_graph as ndb
from coa_ontology.versions import deploy, storage

EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"
BUCKET = os.environ["ONTOLOGY_ARTIFACTS_BUCKET"]


class Case:
    def __init__(self, cases: list[dict], name: str) -> None:
        self.name = name
        self.cases = cases

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        self.cases.append({"case": f"{self.name}/{label}", "ok": ok, "detail": detail})
        print(f"  {'ok  ' if ok else 'FAIL'} {self.name}/{label}" + (f" ({detail})" if detail else ""))


MANIFEST_FILES = {
    "vkg/ontology.ttl": '# ontology\n<urn:a> <urn:b> "c" .\n',
    "mappings.r2rml": '# mapping\n<urn:m> <urn:n> "o" .\n',
    "vkg/schema.sql": "CREATE TABLE t (id INT);\n",
}


def _manifest_json() -> str:
    # snapshot.build_manifest shape: files is a name -> {size, sha256} mapping
    files = {
        name: {"size": len(body), "sha256": __import__("hashlib").sha256(body.encode()).hexdigest()}
        for name, body in MANIFEST_FILES.items()
    }
    return json.dumps({"files": files})


def _manifest_without(name: str) -> str:
    files = {k: v for k, v in json.loads(_manifest_json())["files"].items() if k != name}
    return json.dumps({"files": files})


def case_22(cases: list[dict]) -> None:
    c = Case(cases, "2.2")
    ns = str(uuid.uuid4())

    # S1 snapshot write + manifest readback (manifest written last)
    storage.write_snapshot(ns, 1, MANIFEST_FILES, _manifest_json())
    manifest = storage.read_manifest(ns, 1)
    c.check(
        "S1-snapshot+manifest",
        manifest is not None and sorted(manifest["files"]) == sorted(MANIFEST_FILES),
        f"files={sorted(manifest['files']) if manifest else None}",
    )
    c.check(
        "S1-content",
        storage.require_version_file(ns, 1, "vkg/ontology.ttl") == MANIFEST_FILES["vkg/ontology.ttl"],
        "ttl roundtrip",
    )

    # S2 immutability: same version again -> SnapshotExistsError
    try:
        storage.write_snapshot(ns, 1, MANIFEST_FILES, _manifest_json())
        c.check("S2-immutable", False, "second write allowed")
    except storage.SnapshotExistsError:
        c.check("S2-immutable", True, "SnapshotExistsError")

    # S3 presigned GET downloads the exact bytes
    url = storage.presign_version_file(ns, 1, "vkg/ontology.ttl")
    import urllib.request

    with urllib.request.urlopen(url) as r:
        c.check(
            "S3-presigned",
            r.read().decode() == MANIFEST_FILES["vkg/ontology.ttl"],
            f"disposition={'attachment' in r.headers.get('Content-Disposition', '')}",
        )

    # S4 latest/ copy matches the snapshot (three VKG keys)
    storage.publish_to_latest(ns, 1)
    ok = all(storage.read_latest(ns, dst) == MANIFEST_FILES[src] for src, dst in storage.VKG_FILES.items())
    c.check("S4-latest-copy", ok, str(storage.VKG_FILES))

    # S5 partial-sync convergence: v2 lacks one VKG file -> that latest/ file is DELETED
    partial = {k: v for k, v in MANIFEST_FILES.items() if k != "vkg/schema.sql"}
    storage.write_snapshot(ns, 2, partial, _manifest_without("vkg/schema.sql"))
    storage.publish_to_latest(ns, 2)
    c.check(
        "S5-partial-converge",
        storage.read_latest(ns, "mappings.r2rml") == partial["mappings.r2rml"]
        and storage.read_latest(ns, "vkg/schema.sql") is None,
        "schema.sql removed, r2rml updated",
    )

    # S6 missing manifest refuses BEFORE touching latest/ (old latest/ preserved)
    storage.clear_latest(ns)
    storage.publish_to_latest(ns, 1)  # v1 state as the "old" latest/
    ns_bad = str(uuid.uuid4())
    storage.write_snapshot(ns_bad, 1, partial, _manifest_without("vkg/schema.sql"))
    from coa_ontology import dynamo_store as _ds

    _ds._get_s3().delete_object(Bucket=_ds._S3_BUCKET, Key=storage.version_key(ns_bad, 1, "manifest.json"))
    try:
        storage.publish_to_latest(ns_bad, 1)
        c.check("S6-missing-manifest", False, "published without manifest")
    except storage.SnapshotIncompleteError:
        c.check("S6-missing-manifest", True, "SnapshotIncompleteError before any copy")
    c.check(
        "S6-latest-preserved",
        storage.read_latest(ns, "ontology.ttl") == MANIFEST_FILES["vkg/ontology.ttl"],
        "old latest/ untouched",
    )

    # S7 VKG probing: HeadObject + read for each artifact it needs
    s3 = _ds._get_s3()
    heads = all(
        s3.head_object(Bucket=_ds._S3_BUCKET, Key=storage.latest_key(ns, dst))["ContentLength"] > 0
        for dst in storage.VKG_FILES.values()
    )
    c.check("S7-vkg-probe", heads, "HeadObject on all latest/ artifacts")

    # S8 clear_latest drops only the managed keys
    storage.clear_latest(ns)
    c.check(
        "S8-clear", all(storage.read_latest(ns, dst) is None for dst in storage.VKG_FILES.values()), "three keys gone"
    )

    # S9 discriminate missing vs unavailable
    none_key = storage.read_version_file(ns, 1, "not/there.ttl")
    c.check("S9-no-such-key", none_key is None, "absent file -> None")
    old = os.environ.get("AWS_ENDPOINT_URL_S3")
    os.environ["AWS_ENDPOINT_URL_S3"] = "http://127.0.0.1:1"
    _ds._s3 = None  # force client rebuild against a dead endpoint
    try:
        storage.read_latest(ns, "ontology.ttl")
        c.check("S9-unavailable", False, "dead endpoint returned None")
    except Exception as e:
        c.check(
            "S9-unavailable",
            type(e).__name__ in ("EndpointConnectionError", "ConnectionError", "ConnectTimeoutError"),
            type(e).__name__,
        )
    finally:
        os.environ["AWS_ENDPOINT_URL_S3"] = old or ""
        _ds._s3 = None


def _turtle(n: int) -> str:
    return "\n".join(f'<urn:s{i}> <urn:in-v{i}> "v{n}" .' for i in range(n))


def case_23(cases: list[dict]) -> None:
    c = Case(cases, "2.3")
    ns = str(uuid.uuid4())
    domain_uri = f"urn:coa:graphs:{ns}:domain"
    staging_uri = f"urn:coa:staging:{ns}:{deploy.registry.new_deployment_id()}"
    deployment_id = f"case23-{uuid.uuid4().hex[:8]}"

    # F1 candidate staging: GSP load + marker INSERT + count/versionInfo checks;
    # candidate must NOT appear under the online reader's graph prefix.
    ndb._sparql_update(f"DROP SILENT GRAPH <{staging_uri}>")
    ndb._gsp_post_turtle(
        staging_uri, _turtle(5) + f'\n<{staging_uri}> <http://www.w3.org/2002/07/owl#versionInfo> "v1" .\n'
    )
    marker = deploy._marker(staging_uri, deployment_id)
    ndb._sparql_update(f"INSERT DATA {{ GRAPH <{staging_uri}> {{ {marker} }} }}")
    staged = deploy._count_triples(staging_uri)
    c.check("F1-stage-count", staged == 7, f"triples={staged} (5 data + versionInfo + marker)")
    has_version = ndb._sparql_query(
        f'ASK {{ GRAPH <{staging_uri}> {{ <{staging_uri}> <http://www.w3.org/2002/07/owl#versionInfo> "v1" }} }}'
    )
    c.check("F1-versioninfo-ask", has_version.get("boolean") is True, "deployer's owl:versionInfo verification query")
    graphs = ndb._sparql_query("SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }")
    uris = [b["g"]["value"] for b in graphs["results"]["bindings"]]
    online_reader_graphs = [g for g in uris if g.startswith("urn:coa:graphs:")]
    c.check(
        "F1-candidate-invisible",
        staging_uri not in online_reader_graphs and staging_uri in uris,
        "staging exists but outside online prefix",
    )

    # F2 concurrent readers never see a mixed graph across the MOVE (A -> B).
    ndb._sparql_update(f"DROP SILENT GRAPH <{domain_uri}>")
    ndb._gsp_post_turtle(domain_uri, _turtle(3))  # A: exactly 3 triples
    stop = threading.Event()
    seen: list[int] = []
    mixed: list[int] = []

    def reader() -> None:
        while not stop.is_set():
            r = ndb._sparql_query(f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{domain_uri}> {{ ?s ?p ?o }} }}")
            n = int(r["results"]["bindings"][0]["n"]["value"])
            seen.append(n)
            # legal complete states: A=3, B+uncommitted-marker=8, B after marker DELETE=7;
            # anything else would be a partially-copied graph
            if n not in (3, 8, 7):
                mixed.append(n)

    readers = [threading.Thread(target=reader) for _ in range(3)]
    for t in readers:
        t.start()
    time.sleep(0.3)
    # load B into a fresh staging graph (with its marker, as _stage does) then MOVE
    stg2 = f"urn:coa:staging:{ns}:{deploy.registry.new_deployment_id()}"
    ndb._gsp_post_turtle(stg2, _turtle(6) + '\n<urn:extra> <urn:x> "1" .\n')
    marker_b = deploy._marker(stg2, deployment_id + "-b")
    ndb._sparql_update(f"INSERT DATA {{ GRAPH <{stg2}> {{ {marker_b} }} }}")
    print(
        f"    [dbg] marker in stg2 pre-MOVE: {deploy._holds_marker(stg2, stg2, deployment_id + '-b')}, "
        f"stg2 triples={deploy._count_triples(stg2)}"
    )
    state = deploy._SwapState()
    deploy._swap(state, deployment_id + "-b", stg2, domain_uri, heartbeat=lambda: None)
    time.sleep(0.3)
    stop.set()
    for t in readers:
        t.join()
    final = int(
        ndb._sparql_query(f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{domain_uri}> {{ ?s ?p ?o }} }}")["results"][
            "bindings"
        ][0]["n"]["value"]
    )
    c.check("F2-moved", state.moved and final == 7, f"moved={state.moved} final={final}")
    c.check("F2-no-mixed-reads", not mixed, f"samples={len(seen)} mixed={mixed[:3]}")

    # F3 failed update rolls back: bad SPARQL leaves the domain graph intact
    try:
        ndb._sparql_update("THIS IS NOT SPARQL")
        c.check("F3-bad-update", False, "invalid update accepted")
    except Exception:
        pass
    final2 = int(
        ndb._sparql_query(f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{domain_uri}> {{ ?s ?p ?o }} }}")["results"][
            "bindings"
        ][0]["n"]["value"]
    )
    c.check("F3-rollback", final2 == 7, f"after failed update: {final2}")

    # F4 marker fencing decisions via deploy._holds_marker
    c.check(
        "F4-marker-domain",
        deploy._holds_marker(domain_uri, stg2, deployment_id + "-b") is False,
        "marker moved away with the staging graph's own marker",
    )
    stg3 = f"urn:coa:staging:{ns}:{deploy.registry.new_deployment_id()}"
    marker3 = deploy._marker(stg3, deployment_id + "-c")
    ndb._sparql_update(f"INSERT DATA {{ GRAPH <{domain_uri}> {{ {marker3} }} }}")
    c.check(
        "F4-marker-holds",
        deploy._holds_marker(domain_uri, stg3, deployment_id + "-c") is True,
        "fresh marker held in domain",
    )

    # F5 late-worker convergence: after the MOVE landed (marker now in domain,
    # staging empty), a retried _swap runs with may_have_moved=True — it must
    # detect the marker in the domain graph, skip the MOVE entirely, delete the
    # marker and leave the domain triples intact.
    state2 = deploy._SwapState(may_have_moved=True)
    deploy._swap(state2, deployment_id + "-c", stg3, domain_uri, heartbeat=lambda: None)
    final3 = int(
        ndb._sparql_query(f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{domain_uri}> {{ ?s ?p ?o }} }}")["results"][
            "bindings"
        ][0]["n"]["value"]
    )
    c.check("F5-duplicate-move-safe", state2.moved and final3 == 7, f"moved={state2.moved} triples={final3}")


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    from coa_ontology import dynamo_store as _ds

    print(
        f"s3={_ds._S3_BUCKET} @ {os.environ.get('AWS_ENDPOINT_URL_S3')} "
        f"ndb={ndb.NDB_ENDPOINT} iam_auth={ndb.NDB_IAM_AUTH}"
    )
    cases: list[dict] = []
    t0 = time.perf_counter()
    case_22(cases)
    case_23(cases)
    elapsed = time.perf_counter() - t0
    out = EVIDENCE_DIR / "storage-cases.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for row in cases:
            f.write(
                json.dumps(
                    {"ts": datetime.now(UTC).isoformat(), "bucket": _ds._S3_BUCKET, "ndb": ndb.NDB_ENDPOINT, **row}
                )
                + "\n"
            )
    ok = sum(1 for r in cases if r["ok"])
    print(f"\n{ok}/{len(cases)} cases passed in {elapsed:.1f}s -> {out}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    main()
