"""D2 · IngestJob 状态与可信读取验证（design 第 1 节 D2）。

两阶段：write（生命周期两条终态、归属隔离、强一致读、缺表/缺记录区分）、
readback（容器重启后凭原 jobId 读回终态）。

注意：put/get/update 的 ``namespace`` 参数必须显式传入——默认值指向
``DEFAULT_NAMESPACE``，跨域验证依赖显式参数。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from common import Evidence, jsonable, preflight, uri_guard, wait_gsi  # noqa: E402

preflight()

from coa_ontology import dynamo_store  # noqa: E402

NS_A = "00000000-0000-4000-8000-0000000000a1"
NS_B = "00000000-0000-4000-8000-0000000000b2"
JOB_OK = "vs-onto01-job-ok"
JOB_FAIL = "vs-onto01-job-fail"
ONTOLOGY_ID = "urn:coa:vs-onto01:same-id"

TERMINALS = ("completed", "failed")


def job_key(namespace: str, job_id: str) -> dict[str, str]:
    return {"PK": f"{namespace}#INGESTJOB#{job_id}", "SK": "STATUS"}


def strip_volatile(job: dict | None) -> dict | None:
    if not job:
        return None
    return {k: jsonable(job.get(k)) for k in sorted(job) if k not in ("updated_at",)}


def main(phase: str) -> int:
    ev = Evidence("d2_ingest_job")
    ev.record("env", "必需变量齐备且目标回环", uri_guard(), True)
    if phase == "write":
        run_write(ev)
    else:
        run_readback(ev)
    print(json.dumps(ev.counts))
    return 0 if ev.counts["fail"] == 0 else 1


def run_write(ev: Evidence) -> None:
    # D2-1 成功路径：pending → running → completed(+result)
    dynamo_store.put_ingest_job(JOB_OK, ONTOLOGY_ID, "pending", namespace=NS_A)
    first = dynamo_store.get_ingest_job(JOB_OK, namespace=NS_A)
    ev.require(
        "put 后可读回初始任务",
        "status=pending 且保留 job_id/ontology_id/namespace",
        bool(first)
        and first["status"] == "pending"
        and first["job_id"] == JOB_OK
        and first["ontology_id"] == ONTOLOGY_ID
        and first["namespace"] == NS_A,
        strip_volatile(first),
    )

    dynamo_store.update_ingest_job(JOB_OK, "running", namespace=NS_A)
    mid = dynamo_store.get_ingest_job(JOB_OK, namespace=NS_A)
    ev.require(
        "update 后进入 running",
        "status=running 且 created_at 不变",
        bool(mid) and mid["status"] == "running" and mid.get("created_at") == first.get("created_at"),
        {"status": jsonable(mid and mid.get("status"))},
    )

    result_payload = {"parsed_classes": 3, "parsed_properties": 2}
    dynamo_store.update_ingest_job(JOB_OK, "completed", namespace=NS_A, result=result_payload)
    done = dynamo_store.get_ingest_job(JOB_OK, namespace=NS_A)
    ev.require(
        "completed 终态保留 result",
        "status=completed 且 result 经 Decimal 转换后与写入一致",
        bool(done) and done["status"] == "completed" and jsonable(done.get("result")) == result_payload,
        {"result": jsonable(done.get("result"))},
    )

    # D2-2 失败路径：pending → failed(+error)
    dynamo_store.put_ingest_job(JOB_FAIL, ONTOLOGY_ID, "pending", namespace=NS_A)
    dynamo_store.update_ingest_job(JOB_FAIL, "failed", namespace=NS_A, error="Validation failed: syntax at line 3")
    bad = dynamo_store.get_ingest_job(JOB_FAIL, namespace=NS_A)
    ev.require(
        "failed 终态保留 error",
        "status=failed 且 error 原文保留",
        bool(bad) and bad["status"] == "failed" and "syntax at line 3" in (bad.get("error") or ""),
        {"error": jsonable(bad.get("error"))},
    )

    # D2-3 归属隔离：错域读回 None
    cross = dynamo_store.get_ingest_job(JOB_OK, namespace=NS_B)
    ev.require(
        "跨域读取返回 None",
        "NS_B 下不存在同 jobId（DAO 查询范围按 PK 隔离）",
        cross is None,
        {"observed": None if cross is None else jsonable(strip_volatile(cross))},
    )

    # D2-4 归纳任务隔离：#JOB# 前缀与 #INGESTJOB# 互不可见
    import boto3  # noqa: PLC0415

    raw = boto3.resource(
        "dynamodb",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
        region_name=os.environ["DYNAMODB_REGION"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    ).Table(os.environ["DYNAMODB_TABLE"])
    raw.put_item(Item={"PK": f"{NS_A}#JOB#induction-x", "SK": "STATUS", "status": "running", "kind": "induction"})
    wait_gsi()
    ingest_list = dynamo_store.list_ingest_jobs(NS_A)
    induction_leak = [j for j in ingest_list if j.get("job_id") == "induction-x"]
    ev.require(
        "归纳任务不进入 ingest 任务清单",
        "list_ingest_jobs 按 PK 前缀 {ns}#INGESTJOB# 扫描，不含 #JOB# 行",
        not induction_leak,
        {"ingest_jobs": [j["job_id"] for j in ingest_list]},
    )

    # D2-5 list 的 status 筛选
    failed_only = dynamo_store.list_ingest_jobs(NS_A, status="failed")
    ev.require(
        "status 筛选",
        "status=failed 筛选恰返回 JOB_FAIL 一条",
        [j["job_id"] for j in failed_only] == [JOB_FAIL],
        {"failed_jobs": [j["job_id"] for j in failed_only]},
    )

    # D2-6 强一致读：写入确认后立即按相同主键强读
    from coa_common.dao.dynamodb import DynamoDBDAO  # noqa: PLC0415

    dao = DynamoDBDAO(os.environ["DYNAMODB_TABLE"], region=os.environ["DYNAMODB_REGION"])
    strong = dao.get(job_key(NS_A, JOB_OK), consistent_read=True, raise_on_missing_table=True)
    ev.require(
        "强一致读（consistent_read=True）",
        "以相同主键强读读回 completed 终态",
        bool(strong) and strong.get("status") == "completed",
        {"status": jsonable(strong.get("status")) if strong else None},
    )

    # D2-7 缺记录 vs 缺表
    missing_item = dao.get(job_key(NS_A, "absent-job"), raise_on_missing_table=True)
    ev.record(
        "缺记录返回 None",
        "表存在但无该条目 → None",
        {"observed": "None"},
        missing_item is None,
    )
    absent_dao = DynamoDBDAO("vs-onto01-absent-table", region=os.environ["DYNAMODB_REGION"])
    silent = absent_dao.get(job_key(NS_A, JOB_OK), raise_on_missing_table=False)
    ev.record(
        "缺表且未开启 raise_on_missing_table",
        "返回 None（与缺记录同形，调用方不可据此推断任务失败）",
        {"observed": "None"},
        silent is None,
    )
    raised = False
    try:
        absent_dao.get(job_key(NS_A, JOB_OK), consistent_read=True, raise_on_missing_table=True)
    except Exception as exc:  # noqa: BLE001
        raised = True
        ev.record(
            "缺表且 raise_on_missing_table=True",
            "抛 ResourceNotFoundException，可映射为 503（依赖不可读）而非 404",
            {"exc": type(exc).__name__, "code": getattr(exc, "response", {}).get("Error", {}).get("Code")},
            type(exc).__name__ in ("ClientError", "ResourceNotFoundException"),
        )
    if not raised:
        ev.record("缺表且 raise_on_missing_table=True", "抛异常", "未抛出", False)


def run_readback(ev: Evidence) -> None:
    for job_id, want in ((JOB_OK, "completed"), (JOB_FAIL, "failed")):
        job = dynamo_store.get_ingest_job(job_id, namespace=NS_A)
        ev.require(
            f"重启后凭原 jobId 读回终态（{job_id}）",
            f"status={want} 且保留字段完整",
            bool(job) and job["status"] == want and job.get("job_id") == job_id,
            strip_volatile(job),
        )


if __name__ == "__main__":
    phase = "write"
    for a in sys.argv[1:]:
        if a.startswith("--phase="):
            phase = a.split("=", 1)[1]
    raise SystemExit(main(phase))
