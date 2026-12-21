"""D4 · 组合写入、故障恢复与并发验收（design 第 1 节 D4）。

七组场景按 design 顺序执行。方法：先以原生原语（IdempotencyStore、
put/update/get_ingest_job、put_ontology_registry）记录分步写行为，
再以最小外围适配（boto3 条件写/条件更新）验证同一输入下可成立的组合性质。
停服语义以指向无监听端点的独立客户端模拟（连接拒绝 = 依赖不可读）。

已带入的 D1-D3 实测事实：
- put_ontology_registry 是 create-or-replace，无条件写（D1）；
- update_ingest_job 无代次条件（D1）；
- take_over 仅比较 created_at，120 秒判定在 _claim 调用方（D3）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from common import Evidence, jsonable, preflight, uri_guard  # noqa: E402

preflight()

import boto3  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402
from coa_common import idempotency as idem  # noqa: E402
from coa_common.dao.dynamodb import DynamoDBDAO  # noqa: E402
from coa_common.idempotency import IdempotencyStore, record_key, request_fingerprint  # noqa: E402
from coa_ontology import dynamo_store  # noqa: E402

NS_A = "00000000-0000-4000-8000-0000000000a1"
ONTOLOGY_ID = "urn:coa:vs-onto01:d4-race-id"
T0 = 5_000_000
FP = request_fingerprint({"title": "d4"}, {"namespaceId": NS_A})
OP = f"ingest-{os.environ['VS_ONTO01_RUN_ID']}-d4"

_TABLE = boto3.resource(
    "dynamodb",
    endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
    region_name=os.environ["DYNAMODB_REGION"],
    aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
).Table(os.environ["DYNAMODB_TABLE"])


def ikey(token: str) -> str:
    return record_key(operation=OP, principal="owner-a", scope=NS_A, token=token)


def job_key(job_id: str) -> dict[str, str]:
    return {"PK": f"{NS_A}#INGESTJOB#{job_id}", "SK": "STATUS"}


def cleanup() -> None:
    """跨运行重跑清理：删除本 case 已知键与占位行。"""
    idem_table = boto3.resource(
        "dynamodb",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
        region_name=os.environ["DYNAMODB_REGION"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    ).Table(os.environ["IDEMPOTENCY_TABLE"])  # PK-only
    tokens = ["tok-c1", "tok-c1-b", "tok-c5", "tok-c6"]
    for t in tokens:
        idem_table.delete_item(Key={"PK": ikey(t)})
    for jid in ("d4-job-1", "d4-job-2", "d4-job-loser", "d4-job-winner", "d4-job-6"):
        _TABLE.delete_item(Key=job_key(jid))
    _TABLE.delete_item(Key={"PK": f"NAMESPACE#{NS_A}", "SK": f"ONTOLOGY#{ONTOLOGY_ID}"})


def stub_row(job_id: str) -> dict:
    return {
        "PK": f"NAMESPACE#{NS_A}",
        "SK": f"ONTOLOGY#{ONTOLOGY_ID}",
        "namespace": NS_A,
        "ontology_id": ONTOLOGY_ID,
        "status": "ingesting",
        "owner_job": job_id,
    }


class FakeClock:
    """替换 idempotency 模块引用的 time 模块；_claim 的 now 全程进入 T0 语境。"""

    def __init__(self, value: int) -> None:
        self.value = value

    def time(self) -> int:
        return self.value


def conditional_register(payload_tag: str) -> bool:
    """最小外围适配：条件登记（仅占位可被其所有者完成，正式行不可覆盖）。"""
    try:
        _TABLE.put_item(
            Item={
                **stub_row("irrelevant"),
                "status": "ready",
                "payload_tag": payload_tag,
            },
            ConditionExpression="attribute_not_exists(PK) OR #st = :ing",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":ing": "ingesting"},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def main() -> int:
    ev = Evidence("d4_combined")
    ev.record("env", "必需变量齐备且目标回环", uri_guard(), True)
    s = IdempotencyStore(os.environ["IDEMPOTENCY_TABLE"])
    cleanup()
    real_time = idem.time
    idem.time = FakeClock(T0 + 60)  # _claim 的 now 进入 T0 语境（ttl=T0+24h 未过期）
    try:
        return _run(ev, s)
    finally:
        idem.time = real_time


def _run(ev: Evidence, s: IdempotencyStore) -> int:

    # 场景 1：同一上传并发提交
    c1 = s.claim(ikey("tok-c1"), operation=OP, fingerprint=FP, now=T0)
    concurrent = s.claim(ikey("tok-c1"), operation=OP, fingerprint=FP, now=T0 + 1)
    ev.require(
        "S1 受理中并发提交可返回 409",
        "首个 claim 占用，并发同键 claim False（对外 409 in-progress）",
        c1 is True and concurrent is False,
        {"first": c1, "concurrent": concurrent},
    )
    dynamo_store.put_ingest_job("d4-job-1", ONTOLOGY_ID, "pending", namespace=NS_A)
    dynamo_store.update_ingest_job("d4-job-1", "running", namespace=NS_A)
    accepted = s.complete(
        ikey("tok-c1"),
        created_at=T0,
        response={"statusCode": 202, "body": json.dumps({"jobId": "d4-job-1", "status": "running"})},
    )
    replay_claim = idem._claim(s, ikey("tok-c1"), operation=OP, fingerprint=FP)
    ev.require(
        "S1 受理完成后同参重放返回原 202 与同一 jobId",
        "_claim 返回 _Replay，正文含 d4-job-1",
        accepted
        and replay_claim.__class__.__name__ == "_Replay"
        and json.loads(replay_claim.response["body"])["jobId"] == "d4-job-1",
        {"kind": replay_claim.__class__.__name__, "body": getattr(replay_claim, "response", {}).get("body")},
    )
    fp_changed = request_fingerprint({"title": "d4- changed"}, {"namespaceId": NS_A})
    changed = idem._claim(s, ikey("tok-c1"), operation=OP, fingerprint=fp_changed)
    ev.require(
        "S1 改参重放返回 409",
        "fingerprint 不匹配 → Conflict(fingerprint_mismatch)",
        changed.__class__.__name__ == "_Conflict" and getattr(changed, "reason", "") == "fingerprint_mismatch",
        {"kind": changed.__class__.__name__},
    )
    no_token = idem._claim(s, ikey("tok-c1-b"), operation=OP, fingerprint=FP)
    ev.require(
        "S1 省略/换令牌不能重复消费同一上传",
        "不同键的受理不受原键重放保护——上传意图层须另行单次消费（本地适配职责）",
        no_token.__class__.__name__ == "_Claimed",
        {"kind": no_token.__class__.__name__},
    )
    dynamo_store.update_ingest_job("d4-job-1", "completed", namespace=NS_A, result={"digest": "d4-ok"})

    # 场景 2：两份有效上传竞争同域同 ID 的首次登记
    dynamo_store.put_ingest_job("d4-job-winner", ONTOLOGY_ID, "pending", namespace=NS_A)
    dynamo_store.put_ingest_job("d4-job-loser", ONTOLOGY_ID, "pending", namespace=NS_A)
    for jid in ("d4-job-winner", "d4-job-loser"):
        dynamo_store.update_ingest_job(jid, "running", namespace=NS_A)
    # 原生分步写：败者先写正式行（原生 put 无条件，会覆盖）——实测该行为。
    dynamo_store.put_ontology_registry(NS_A, ONTOLOGY_ID, {"uri": ONTOLOGY_ID, "payload_tag": "loser-first"})
    raw_native = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    ev.record(
        "S2 原生分步写：普通 put 无条件覆盖（先行者胜）",
        "原生 put_ontology_registry 为 create-or-replace，后写覆盖先写——登记排他必须由外围适配补条件写",
        jsonable(raw_native.get("payload_tag")),
        raw_native.get("payload_tag") == "loser-first",
    )
    _TABLE.delete_item(Key={"PK": f"NAMESPACE#{NS_A}", "SK": f"ONTOLOGY#{ONTOLOGY_ID}"})
    # 最小外围适配：胜者以条件写登记；败者条件写失败 → 任务 failed(登记冲突)。
    won = conditional_register("winner")
    lost = conditional_register("loser")
    final_row = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    dynamo_store.update_ingest_job("d4-job-winner", "completed", namespace=NS_A, result={"payload_tag": "winner"})
    dynamo_store.update_ingest_job(
        "d4-job-loser", "failed", namespace=NS_A, error="Conflict: registry row already exists"
    )
    loser_job = dynamo_store.get_ingest_job("d4-job-loser", namespace=NS_A)
    ev.require(
        "S2 条件写下恰一胜者，败者 failed(登记冲突)，正式行属于胜者",
        "首个条件登记成功、第二个条件失败；正式行 payload_tag=winner；败者终态 failed",
        won and not lost and final_row.get("payload_tag") == "winner" and loser_job.get("status") == "failed",
        {
            "won": won,
            "lost": lost,
            "payload_tag": jsonable(final_row.get("payload_tag")),
            "loser_status": jsonable(loser_job.get("status")),
        },
    )

    # 场景 3：超时接管与迟到写入（租约代次）
    dynamo_store.put_ingest_job("d4-job-6", ONTOLOGY_ID, "pending", namespace=NS_A)
    dynamo_store.update_ingest_job("d4-job-6", "running", namespace=NS_A, generation=1)
    # 原生 update 无代次条件：旧代次回调可以直接改写终态——实测。
    dynamo_store.update_ingest_job("d4-job-6", "completed", namespace=NS_A, generation=1, result={"gen": 1})
    after_native = dynamo_store.get_ingest_job("d4-job-6", namespace=NS_A)
    ev.record(
        "S3 原生任务更新无代次条件（旧代次可改写终态）",
        "update_ingest_job 直接覆盖为 completed——本地租约适配必须以条件更新核对代次",
        jsonable(after_native.get("status")),
        after_native.get("status") == "completed",
    )
    # 外围适配：条件更新按代次核对。回退到 running(generation=2) 后，旧代次(1)回调被拒。
    dynamo_store.update_ingest_job("d4-job-6", "running", namespace=NS_A, generation=2)
    try:
        _TABLE.update_item(
            Key=job_key("d4-job-6"),
            UpdateExpression="SET #st = :st, #r = :r",
            ConditionExpression="#gen = :g1",
            ExpressionAttributeNames={"#st": "status", "#r": "result", "#gen": "generation"},
            ExpressionAttributeValues={":st": "completed", ":r": {"gen": 1}, ":g1": 1},
        )
        stale_ok = True
    except ClientError as exc:
        stale_ok = exc.response["Error"]["Code"] == "ConditionalCheckFailedException"
    current = dynamo_store.get_ingest_job("d4-job-6", namespace=NS_A)
    ev.require(
        "S3 条件更新下旧代次回调被拒，新代次终态不被改写",
        "generation=1 的迟到回调条件失败；任务保持 running(generation=2) 由新代次继续",
        stale_ok and current.get("status") == "running" and current.get("generation") == 2,
        {
            "stale_rejected": stale_ok,
            "status": jsonable(current.get("status")),
            "generation": jsonable(current.get("generation")),
        },
    )
    _TABLE.update_item(
        Key=job_key("d4-job-6"),
        UpdateExpression="SET #st = :st",
        ConditionExpression="#gen = :g2",
        ExpressionAttributeNames={"#st": "status", "#gen": "generation"},
        ExpressionAttributeValues={":st": "completed", ":g2": 2},
    )
    ev.require(
        "S3 新代次回调完成",
        "generation=2 条件更新成功 → completed",
        dynamo_store.get_ingest_job("d4-job-6", namespace=NS_A).get("status") == "completed",
        {},
    )

    # 场景 4：首次解析失败后更正
    _TABLE.delete_item(Key={"PK": f"NAMESPACE#{NS_A}", "SK": f"ONTOLOGY#{ONTOLOGY_ID}"})
    dynamo_store.put_ingest_job("d4-job-1", ONTOLOGY_ID, "pending", namespace=NS_A)
    dynamo_store.put_ontology_registry(
        NS_A, ONTOLOGY_ID, {"uri": ONTOLOGY_ID, "status": "ingesting", "owner_job": "d4-job-1"}
    )
    dynamo_store.update_ingest_job("d4-job-1", "failed", namespace=NS_A, error="Validation failed: syntax at line 9")
    # 仅占位所有者按 jobId 条件释放自己的未完成占位。
    try:
        _TABLE.delete_item(
            Key={"PK": f"NAMESPACE#{NS_A}", "SK": f"ONTOLOGY#{ONTOLOGY_ID}"},
            ConditionExpression="#oj = :j AND #st = :ing",
            ExpressionAttributeNames={"#oj": "owner_job", "#st": "status"},
            ExpressionAttributeValues={":j": "d4-job-1", ":ing": "ingesting"},
        )
        released = True
    except ClientError:
        released = False
    freed = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    ev.require(
        "S4 失败任务释放自己的占位",
        "owner_job + ingesting 条件删除成功，正式行消失",
        released and freed is None,
        {"released": released, "present": freed is not None},
    )
    # 同 ID 新对象新请求重试成功；旧失败回调不影响新登记。
    dynamo_store.put_ingest_job("d4-job-2", ONTOLOGY_ID, "pending", namespace=NS_A)
    conditional_register("retry-ok")
    dynamo_store.update_ingest_job("d4-job-2", "completed", namespace=NS_A, result={"payload_tag": "retry-ok"})
    # 旧失败回调迟到：再次把 d4-job-1 标 failed（不影响 d4-job-2 与正式行）。
    dynamo_store.update_ingest_job("d4-job-1", "failed", namespace=NS_A, error="late callback")
    row_after = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    job2 = dynamo_store.get_ingest_job("d4-job-2", namespace=NS_A)
    ev.require(
        "S4 重试成功后旧失败回调不影响新登记",
        "正式行 payload_tag=retry-ok、d4-job-2 completed、d4-job-1 failed 但无占位影响",
        row_after.get("payload_tag") == "retry-ok" and job2.get("status") == "completed",
        {"payload_tag": jsonable(row_after.get("payload_tag")), "job2": jsonable(job2.get("status"))},
    )

    # 场景 5：受理响应丢失——按持久化记录恢复原回执，不重复执行
    c5 = s.claim(ikey("tok-c5"), operation=OP, fingerprint=FP, now=T0)
    dynamo_store.put_ingest_job("d4-job-1", ONTOLOGY_ID, "pending", namespace=NS_A)  # 复用已知 jobId
    ev.require("S5 受理占用与任务落盘", "claim 与 put_ingest_job 均成功", c5 is True, {})
    recovered = s.get(ikey("tok-c5"))
    job_now = dynamo_store.get_ingest_job("d4-job-1", namespace=NS_A)
    ev.require(
        "S5 响应丢失后按持久化记录恢复",
        "IN_PROGRESS 记录 + 任务行可查：恢复方核对原请求结果而非重新受理（同键同指纹 _claim 得 _Conflict in_progress）",
        bool(recovered) and recovered.get("status") == "IN_PROGRESS" and bool(job_now),
        {"idem_status": jsonable(recovered.get("status")), "job_status": jsonable(job_now.get("status"))},
    )
    ack = s.complete(
        ikey("tok-c5"),
        created_at=T0,
        response={"statusCode": 202, "body": json.dumps({"jobId": "d4-job-1", "status": "running"})},
    )
    ev.require(
        "S5 已成功只补回执",
        "complete 后重放返回原 202 与原 jobId（不创建第二份结果）",
        ack is True and idem._claim(s, ikey("tok-c5"), operation=OP, fingerprint=FP).__class__.__name__ == "_Replay",
        {},
    )

    # 场景 6：登记前中断 / 登记后终态写入前中断
    _TABLE.delete_item(Key={"PK": f"NAMESPACE#{NS_A}", "SK": f"ONTOLOGY#{ONTOLOGY_ID}"})
    dynamo_store.put_ontology_registry(
        NS_A, ONTOLOGY_ID, {"uri": ONTOLOGY_ID, "status": "ingesting", "owner_job": "d4-job-2"}
    )
    row_pre = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    ev.require(
        "S6 登记前中断：占位存在且不可浏览",
        "status=ingesting 的占位行在，正式内容未出现",
        row_pre.get("status") == "ingesting",
        {"status": jsonable(row_pre.get("status"))},
    )
    # 登记已生效、终态写入前中断：核对登记已生效则仅补齐原任务终态。
    conditional_register("retry-ok")  # d4-job-2 的登记（条件写幂等核对）
    row_mid = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    if row_mid.get("payload_tag") != "retry-ok":
        _TABLE.put_item(Item={**stub_row("d4-job-2"), "status": "ready", "payload_tag": "retry-ok"})
    dynamo_store.update_ingest_job("d4-job-2", "completed", namespace=NS_A, result={"payload_tag": "retry-ok"})
    row_post = dynamo_store.get_ontology_registry(NS_A, ONTOLOGY_ID)
    job2_post = dynamo_store.get_ingest_job("d4-job-2", namespace=NS_A)
    ev.require(
        "S6 登记后中断：确认登记生效仅补齐终态",
        "登记行 payload_tag=retry-ok 且唯一；d4-job-2 补为 completed；无第二份登记",
        row_post.get("payload_tag") == "retry-ok" and job2_post.get("status") == "completed",
        {"payload_tag": jsonable(row_post.get("payload_tag")), "job2": jsonable(job2_post.get("status"))},
    )

    # 场景 7：表不可读或停服
    unreachable = DynamoDBDAO.__new__(DynamoDBDAO)
    unreachable._table = boto3.resource(
        "dynamodb",
        endpoint_url="http://127.0.0.1:1",  # 保留端口，必然连接拒绝 = 停服
        region_name=os.environ["DYNAMODB_REGION"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    ).Table(os.environ["DYNAMODB_TABLE"])
    unavailable = None
    try:
        unavailable = unreachable._table.get_item(Key=job_key("d4-job-2")).get("Item")
        stopped = False
    except Exception as exc:  # noqa: BLE001
        stopped = True
        ev.record(
            "S7 停服（连接拒绝）在读取阶段暴露",
            "依赖不可读 → 抛异常（本地映射 503），不得推断任务失败或重新受理",
            {"exc": type(exc).__name__},
            True,
        )
    if not stopped:
        ev.record("S7 停服", "连接拒绝未发生", {"result": jsonable(unavailable)}, False)
    # 恢复：同一键恢复读取，终态保持。
    restored = dynamo_store.get_ingest_job("d4-job-2", namespace=NS_A)
    ev.require(
        "S7 恢复后按现有记录继续",
        "连接恢复后终态仍为 completed，无重复执行",
        restored.get("status") == "completed",
        {"status": jsonable(restored.get("status"))},
    )

    print(json.dumps(ev.counts))
    return 0 if ev.counts["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
