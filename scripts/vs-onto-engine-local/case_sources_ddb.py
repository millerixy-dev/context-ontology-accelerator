# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""tasks 1.1 — native sources DAO read/write smoke against ExtendDB (real SDK path).

Drives the UNMODIFIED native data layer used by the sources service
(``coa_common.dao.DynamoDBDAO`` + the ``coa_sources.database.scan_run`` fences)
with AWS_ENDPOINT_URL_DYNAMODB pointed at the local ExtendDB endpoint, on
tables dedicated to this change (schemas mirror infra/lib/stacks/services/
sources-stack.ts):

    SOURCES_TABLE=vs-onto-engine-local-sources
        PK=NS#{namespaceId}, SK=SRC#{sourceId} + GSIs
        ByNamespace(namespaceId, createdAt, ALL) /
        BySourceType(namespaceId, sourceTypeCreatedAt, ALL) /
        ByName(namespaceId, name, KEYS_ONLY)
    SOURCE_SCAN_JOBS_TABLE=vs-onto-engine-local-source-scan-jobs
        PK=SRC#{sourceId}, SK=createdAt + GSI ByNamespace(namespaceId, ALL)

Creation is idempotent: the first run provisions the tables, later groups
reuse them (the tables are the assembly's real sources tables, never dropped).

Cases (evidence JSONL goes to ~/.coa-vs-onto-engine-local/evidence/):
  C1  provisioning: key schemas, GSI names and projections
  C2  source row put/get roundtrip (DAO auto timestamps)
  C3  binding-record conditional put + ConditionalCheckFailedException
  C4  GSI queries: ByNamespace (desc), BySourceType, ByName (KEYS_ONLY)
  C5  scan-job put / PK query (desc) / ByNamespace GSI / batch_get
  C6  SCAN_RUN_FENCE conditional update: newer-run accept, older-run reject
  C7  namespace sourceCount atomic_increment (fresh item, cleaned up)
  C8  table scan with FilterExpression
  C9  transact_write (Put + Delete atomic)
  C10 batch_delete of scan jobs

Run:  scripts/vs-onto-engine-local.sh sources-ddb-cases
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from botocore.exceptions import ClientError
from coa_common.dao import DynamoDBDAO, QueryParams
from coa_sources.database.scan_run import scan_run_fence

EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"

REGION = os.environ.get("AWS_REGION", "us-east-1")
SOURCES_TABLE = os.environ.get("SOURCES_TABLE", "vs-onto-engine-local-sources")
SCAN_JOBS_TABLE = os.environ.get("SOURCE_SCAN_JOBS_TABLE", "vs-onto-engine-local-source-scan-jobs")

_CLIENT = None
_SOURCE_DAO = None
_SCAN_DAO = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        import boto3

        _CLIENT = boto3.client("dynamodb", region_name=REGION)
    return _CLIENT


def _daos() -> tuple[DynamoDBDAO, DynamoDBDAO]:
    global _SOURCE_DAO, _SCAN_DAO
    if _SOURCE_DAO is None:
        _SOURCE_DAO = DynamoDBDAO(SOURCES_TABLE, region=REGION)
        _SCAN_DAO = DynamoDBDAO(SCAN_JOBS_TABLE, region=REGION)
    return _SOURCE_DAO, _SCAN_DAO


def _namespaces_table():
    import boto3

    return boto3.resource("dynamodb", region_name=REGION).Table(
        os.environ.get("NAMESPACES_TABLE", "vs-onto-engine-local-namespaces")
    )


def _ensure_table(name: str, *, attribute_definitions: list[dict], global_indexes: list[dict]) -> None:
    """Create the table when absent and wait until it and its GSIs are ACTIVE."""
    client = _client()
    try:
        client.create_table(
            TableName=name,
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=attribute_definitions,
            GlobalSecondaryIndexes=global_indexes,
            BillingMode="PAY_PER_REQUEST",
        )
        print(f"table {name} created")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceInUseException":
            raise
        print(f"table {name} exists")
    deadline = time.monotonic() + 60
    while True:
        desc = client.describe_table(TableName=name)["Table"]
        gs_active = all(g.get("IndexStatus", "ACTIVE") == "ACTIVE" for g in desc.get("GlobalSecondaryIndexes", []))
        if desc.get("TableStatus") == "ACTIVE" and gs_active:
            return
        if time.monotonic() > deadline:
            raise SystemExit(f"table {name} not ACTIVE in time")
        time.sleep(0.5)


def ensure_tables() -> None:
    _ensure_table(
        SOURCES_TABLE,
        attribute_definitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "namespaceId", "AttributeType": "S"},
            {"AttributeName": "createdAt", "AttributeType": "S"},
            {"AttributeName": "sourceTypeCreatedAt", "AttributeType": "S"},
            {"AttributeName": "name", "AttributeType": "S"},
        ],
        global_indexes=[
            {
                "IndexName": "ByNamespace",
                "KeySchema": [
                    {"AttributeName": "namespaceId", "KeyType": "HASH"},
                    {"AttributeName": "createdAt", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "BySourceType",
                "KeySchema": [
                    {"AttributeName": "namespaceId", "KeyType": "HASH"},
                    {"AttributeName": "sourceTypeCreatedAt", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "ByName",
                "KeySchema": [
                    {"AttributeName": "namespaceId", "KeyType": "HASH"},
                    {"AttributeName": "name", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
        ],
    )
    _ensure_table(
        SCAN_JOBS_TABLE,
        attribute_definitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "namespaceId", "AttributeType": "S"},
        ],
        global_indexes=[
            {
                "IndexName": "ByNamespace",
                "KeySchema": [{"AttributeName": "namespaceId", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
    )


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


def _poll_gsi(query, expected: int, *, timeout_s: float = 10.0) -> int:
    """Wait for GSI indexing to catch up (ExtendDB indexes asynchronously, like
    real DynamoDB eventual consistency); returns the last observed item count."""
    deadline = time.monotonic() + timeout_s
    count = 0
    while True:
        count = len(query().items)
        if count >= expected or time.monotonic() > deadline:
            return count
        time.sleep(0.5)


def _source_item(ns: str, source_id: str, name: str, now: str) -> dict:
    return {
        "PK": f"NS#{ns}",
        "SK": f"SRC#{source_id}",
        "sourceId": source_id,
        "namespaceId": ns,
        "name": name,
        "sourceType": "DATABASE",
        "sourceSubType": "JDBC_DATABASE",
        "status": "REGISTERED",
        "configuration": json.dumps({"engine": "POSTGRESQL", "databaseName": "pc_insurance"}),
        "queryEngine": "ATHENA",
        "queryable": False,
        "tablesDiscovered": 0,
        "tablesApproved": 0,
        "createdAt": now,
        "updatedAt": now,
        "sourceTypeCreatedAt": f"DATABASE#{now}",
    }


def case_c1(cases: list[dict]) -> None:
    c = Case(cases, "C1")
    desc = _client().describe_table(TableName=SOURCES_TABLE)["Table"]
    schema = {a["AttributeName"]: a["KeyType"] for a in desc["KeySchema"]}
    c.check("sources-key-schema", schema == {"PK": "HASH", "SK": "RANGE"}, str(schema))
    gs = {g["IndexName"]: g for g in desc.get("GlobalSecondaryIndexes", [])}
    c.check(
        "sources-gsi-names",
        {"ByNamespace", "BySourceType", "ByName"} <= set(gs),
        f"found={sorted(gs)}",
    )
    by_name = gs.get("ByName", {})
    c.check(
        "byname-keys-only",
        by_name.get("Projection", {}).get("ProjectionType") == "KEYS_ONLY",
        str(by_name.get("Projection")),
    )
    jobs = _client().describe_table(TableName=SCAN_JOBS_TABLE)["Table"]
    jschema = {a["AttributeName"]: a["KeyType"] for a in jobs["KeySchema"]}
    c.check("scan-jobs-key-schema", jschema == {"PK": "HASH", "SK": "RANGE"}, str(jschema))
    jgs = {g["IndexName"] for g in jobs.get("GlobalSecondaryIndexes", [])}
    c.check("scan-jobs-by-namespace-gsi", "ByNamespace" in jgs, f"found={sorted(jgs)}")


def case_c2(cases: list[dict], ns: str, source_id: str, now: str) -> dict:
    c = Case(cases, "C2")
    dao, _ = _daos()
    item = _source_item(ns, source_id, "smoke-jdbc", now)
    dao.put(item)
    read = dao.get({"PK": item["PK"], "SK": item["SK"]})
    c.check("roundtrip", read is not None and read.get("sourceId") == source_id)
    c.check("auto-timestamps", bool(read.get("createdAt")) and bool(read.get("updatedAt")), str(read.get("updatedAt")))
    config = json.loads(read["configuration"]) if read else {}
    c.check("config-json", config.get("engine") == "POSTGRESQL")
    return item


def case_c3(cases: list[dict], ns: str, source_id: str) -> None:
    c = Case(cases, "C3")
    dao, _ = _daos()
    record = {"PK": f"BINDING#{ns}", "SK": f"SECRET#{source_id}", "sourceId": source_id}
    dao.put(record, condition="attribute_not_exists(PK)")
    rejected = False
    try:
        dao.put({**record, "sourceId": "other"}, condition="attribute_not_exists(PK)")
    except ClientError as exc:
        rejected = exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
    c.check("conditional-put-rejected", rejected)
    read = dao.get({"PK": record["PK"], "SK": record["SK"]}, consistent_read=True)
    c.check("consistent-read", read is not None and read.get("sourceId") == source_id)


def case_c4(cases: list[dict], ns: str, item_a: dict, item_b: dict) -> None:
    c = Case(cases, "C4")
    dao, _ = _daos()
    count = _poll_gsi(
        lambda: dao.query(
            QueryParams(
                key_condition="namespaceId = :ns",
                expression_values={":ns": ns},
                index_name="ByNamespace",
                scan_forward=False,
            )
        ),
        2,
    )
    page = dao.query(
        QueryParams(
            key_condition="namespaceId = :ns",
            expression_values={":ns": ns},
            index_name="ByNamespace",
            scan_forward=False,
        )
    )
    got = [i["sourceId"] for i in page.items]
    c.check(
        "by-namespace-desc",
        count >= 2 and got == sorted(got, reverse=True) and item_a["sourceId"] in got and item_b["sourceId"] in got,
        f"got={got}",
    )
    count = _poll_gsi(
        lambda: dao.query(
            QueryParams(key_condition="namespaceId = :ns", expression_values={":ns": ns}, index_name="BySourceType")
        ),
        2,
    )
    c.check("by-source-type", count >= 2, f"n={count}")
    page = dao.query(QueryParams(key_condition="namespaceId = :ns", expression_values={":ns": ns}, index_name="ByName"))
    projected = page.items[0] if page.items else {}
    c.check(
        "byname-keys-only-projection",
        "name" in projected and "status" not in projected,
        f"attrs={sorted(projected)}",
    )


def case_c5(cases: list[dict], ns: str, source_id: str) -> list[dict]:
    c = Case(cases, "C5")
    _, scan_dao = _daos()
    jobs = [
        {
            "PK": f"SRC#{source_id}",
            "SK": sk,
            "sourceId": source_id,
            "namespaceId": ns,
            "status": "IN_PROGRESS",
            "scanType": "full",
            "triggerType": "INITIAL",
        }
        for sk in ("2026-12-25T00:00:01Z", "2026-12-25T00:00:02Z", "2026-12-25T00:00:03Z")
    ]
    for job in jobs:
        scan_dao.put(job)
    page = scan_dao.query(
        QueryParams(key_condition="PK = :pk", expression_values={":pk": f"SRC#{source_id}"}, scan_forward=False)
    )
    sks = [i["SK"] for i in page.items]
    c.check("scan-job-query-desc", sks == sorted(sks, reverse=True) and len(sks) == 3, f"sks={sks}")
    page = scan_dao.query(
        QueryParams(key_condition="namespaceId = :ns", expression_values={":ns": ns}, index_name="ByNamespace")
    )
    count = _poll_gsi(
        lambda: scan_dao.query(
            QueryParams(key_condition="namespaceId = :ns", expression_values={":ns": ns}, index_name="ByNamespace")
        ),
        3,
    )
    c.check("scan-jobs-by-namespace-gsi", count >= 3, f"n={count}")
    got = scan_dao.batch_get([{"PK": j["PK"], "SK": j["SK"]} for j in jobs[:2]])
    c.check("batch-get", len(got) == 2, f"n={len(got)}")
    return jobs


def case_c6(cases: list[dict], item: dict) -> None:
    c = Case(cases, "C6")
    dao, _ = _daos()
    key = {"PK": item["PK"], "SK": item["SK"]}
    newer, older, newer2 = "2026-12-25T00:00:03Z", "2026-12-25T00:00:02Z", "2026-12-25T00:00:04Z"
    ok = dao.update(key, {"currentScanJobId": newer}, raise_on_error=False, **scan_run_fence(newer))
    c.check("fence-first-write-accepted", ok is True)
    rejected = dao.update(key, {"status": "SCANNING"}, raise_on_error=False, **scan_run_fence(older))
    c.check("fence-older-run-rejected", rejected is False)
    ok = dao.update(
        key, {"currentScanJobId": newer2, "status": "SCANNING"}, raise_on_error=False, **scan_run_fence(newer2)
    )
    c.check("fence-newer-run-accepted", ok is True)
    read = dao.get(key)
    c.check(
        "fence-recorded-run", (read or {}).get("currentScanJobId") == newer2, str((read or {}).get("currentScanJobId"))
    )


def case_c7(cases: list[dict]) -> str:
    c = Case(cases, "C7")
    dao, _ = _daos()
    ns = str(uuid.uuid4())
    key = {"PK": f"NS#{ns}", "SK": "METADATA"}
    _namespaces_table().put_item(Item={**key, "namespaceId": ns, "name": "smoke-counter"})
    after_one = dao.atomic_increment(key, "sourceCount", 1)
    after_three = dao.atomic_increment(key, "sourceCount", 3)
    c.check("atomic-increment", (after_one, after_three) == (1, 4), f"got={after_one},{after_three}")
    return ns


def case_c8(cases: list[dict], ns: str) -> None:
    c = Case(cases, "C8")
    dao, _ = _daos()
    page = dao.scan(filter_expression="sourceType = :t", expression_values={":t": "DATABASE"})
    ours = [i for i in page.items if i.get("namespaceId") == ns]
    c.check("scan-filter", len(ours) >= 2, f"ours={len(ours)} table-wide={len(page.items)}")


def case_c9(cases: list[dict], ns: str) -> None:
    c = Case(cases, "C9")
    dao, _ = _daos()
    put_key = {"PK": f"TXN#{ns}", "SK": "PUT"}
    del_key = {"PK": f"TXN#{ns}", "SK": "DELETE"}
    dao.put(dict(del_key))
    dao.transact_write(
        [
            {"Put": {"TableName": SOURCES_TABLE, "Item": {**put_key, "marker": "txn"}}},
            {"Delete": {"TableName": SOURCES_TABLE, "Key": del_key}},
        ]
    )
    put_read = dao.get(put_key)
    del_read = dao.get(del_key)
    c.check("transact-put", (put_read or {}).get("marker") == "txn")
    c.check("transact-delete", del_read is None)


def case_c10(cases: list[dict], jobs: list[dict]) -> None:
    c = Case(cases, "C10")
    _, scan_dao = _daos()
    keys = [{"PK": j["PK"], "SK": j["SK"]} for j in jobs]
    scan_dao.batch_delete(keys)
    remaining = [j for j in keys if scan_dao.get(j) is not None]
    c.check("batch-delete", not remaining, f"remaining={remaining}")


def _cleanup(ns: str, source_ids: list[str], job_sks: list[str], counter_ns: str | None) -> None:
    """Remove everything this run created; the tables themselves stay for later groups."""
    dao, scan_dao = _daos()
    for key in (
        *[{"PK": f"NS#{ns}", "SK": f"SRC#{sid}"} for sid in source_ids],
        {"PK": f"BINDING#{ns}", "SK": f"SECRET#{source_ids[0]}"},
        {"PK": f"TXN#{ns}", "SK": "PUT"},
    ):
        dao.delete(key)
    for sid in source_ids:
        for sk in job_sks:
            scan_dao.delete({"PK": f"SRC#{sid}", "SK": sk})
    if counter_ns:
        _namespaces_table().delete_item(Key={"PK": f"NS#{counter_ns}", "SK": "METADATA"})


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    ensure_tables()
    endpoint = _client().meta.endpoint_url
    print(f"endpoint={endpoint} sources={SOURCES_TABLE} scan_jobs={SCAN_JOBS_TABLE}")
    assert "127.0.0.1" in endpoint, f"endpoint must be local: {endpoint}"
    ns = str(uuid.uuid4())
    source_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    source_id, source_id_b = source_ids
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    counter_ns: str | None = None
    jobs: list[dict] = []
    cases: list[dict] = []
    try:
        case_c1(cases)
        item = case_c2(cases, ns, source_id, now)
        item_b = _source_item(ns, source_id_b, "smoke-jdbc-b", now)
        _daos()[0].put(item_b)
        case_c3(cases, ns, source_id)
        case_c4(cases, ns, item, item_b)
        jobs = case_c5(cases, ns, source_id)
        case_c6(cases, item)
        counter_ns = case_c7(cases)
        case_c8(cases, ns)
        case_c9(cases, ns)
        case_c10(cases, jobs)
    finally:
        try:
            _cleanup(ns, source_ids, [j["SK"] for j in jobs], counter_ns)
        except Exception as exc:
            print(f"cleanup failed (leftover rows possible): {exc}")
    ok = sum(1 for r in cases if r["ok"])
    out = EVIDENCE_DIR / "sources-ddb-cases.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for row in cases:
            f.write(json.dumps({"ts": datetime.now(UTC).isoformat(), "endpoint": endpoint, **row}) + "\n")
    print(f"\n{ok}/{len(cases)} cases passed -> {out}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
