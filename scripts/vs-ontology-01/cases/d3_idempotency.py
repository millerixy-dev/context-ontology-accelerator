"""D3 · 幂等记录、原生重放与接管验证（design 第 1 节 D3）。

时钟注入：``_claim`` 内部使用 ``time.time()`` 真实时钟，为满足设计的
"固定时钟对照第 119/120 秒与 24 小时边界"，用例在进程内以假时钟对象替换
``coa_common.idempotency`` 引用的 time 模块（仅替换时钟源，不改任何行为逻辑）。

每轮 RUN 使用独立 operation 前缀（record_key 含 operation），使幂等记录
跨运行不冲突，用例可重复执行。

实测确认的原生限制（须带入 D4 本地适配）：
- take_over 的条件仅比较 created_at，不校验时间差；
- 120 秒 abandoned 判定在 _claim 调用方；
- 24h 过期作用于 COMPLETED 记录的重放判定，到期 take_over 会清除原响应。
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

from coa_common import idempotency as idem  # noqa: E402
from coa_common.idempotency import (  # noqa: E402
    IN_PROGRESS_TIMEOUT_SECONDS,
    MAX_STORED_BODY_BYTES,
    RECORD_TTL_SECONDS,
    IdempotencyStore,
    record_key,
    request_fingerprint,
)

T0 = 1_000_000
OP = f"ingest-{os.environ['VS_ONTO01_RUN_ID']}"
FP = request_fingerprint({"title": "x"}, {"namespaceId": "ns-1"})


class FakeClock:
    """替换 idempotency 模块引用的 time 模块；只提供 time()。"""

    def __init__(self, value: int) -> None:
        self.value = value

    def time(self) -> int:
        return self.value


def store() -> IdempotencyStore:
    return IdempotencyStore(os.environ["IDEMPOTENCY_TABLE"])


def key(token: str) -> str:
    return record_key(operation=OP, principal="owner-a", scope="ns-1", token=token)


_KNOWN_TOKENS = (
    "tok-1",
    "tok-2",
    "tok-ttl",
    "tok-fit",
    "tok-big",
    "tok-savefail",
    "tok-race",
)


def reset_keys(s: IdempotencyStore) -> None:
    """跨运行重跑清理：删除本 case 全部已知键（键可由四元组重建）。"""
    import boto3  # noqa: PLC0415

    raw = boto3.resource(
        "dynamodb",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
        region_name=os.environ["DYNAMODB_REGION"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    ).Table(os.environ["IDEMPOTENCY_TABLE"])
    for token in _KNOWN_TOKENS:
        raw.delete_item(Key={"PK": key(token)})


def main() -> int:
    ev = Evidence("d3_idempotency")
    ev.record("env", "必需变量齐备且目标回环", uri_guard(), True)
    s = store()
    reset_keys(s)

    # A. 作用域与指纹
    k1 = key("tok-1")
    variants = {
        "other-token": key("tok-2"),
        "other-principal": record_key(operation=OP, principal="owner-b", scope="ns-1", token="tok-1"),
        "other-scope": record_key(operation=OP, principal="owner-a", scope="ns-2", token="tok-1"),
        "other-operation": record_key(
            operation=f"release-{os.environ['VS_ONTO01_RUN_ID']}", principal="owner-a", scope="ns-1", token="tok-1"
        ),
    }
    ev.require(
        "record_key 对任一维度变化均不同（稳定主体隔离）",
        "token/principal/scope/operation 任一变化都产生不同键；同四元组稳定",
        len({k1, *variants.values()}) == 5 and k1 == key("tok-1"),
        {"distinct": len({k1, *variants.values()})},
    )
    fp3 = request_fingerprint({"title": "y"}, {"namespaceId": "ns-1"})
    ev.require(
        "request_fingerprint 覆盖 token-free body 与路径参数",
        "相同输入同指纹；body 变化则指纹变化",
        fp3 != FP and len(FP) == 64,
        {"fp_len": len(FP)},
    )

    # B. 条件占用
    ev.require("首次 claim 成功", "IN_PROGRESS 记录建立", s.claim(k1, operation=OP, fingerprint=FP, now=T0) is True, {})
    ev.require(
        "占用中重复 claim 被拒",
        "并发/重试期间 claim 返回 False（对外 409 in-progress）",
        s.claim(k1, operation=OP, fingerprint=FP, now=T0 + 5) is False,
        {},
    )
    ev.require(
        "不同 token 的键互不冲突",
        "第二个键可独立占用",
        s.claim(variants["other-token"], operation=OP, fingerprint=FP, now=T0) is True,
        {},
    )

    # C. 裸 take_over 不校验时间差（原生限制实测）
    raw_takeover = s.take_over(k1, operation=OP, fingerprint=FP, old_created_at=T0, now=T0 + 1)
    ev.record(
        "裸 take_over 不校验时间差（原生限制）",
        "条件仅比较 created_at：119 秒内直接调用也成功——超时判定必须在调用方（本地适配须自带租约判定）",
        {"taken": raw_takeover},
        raw_takeover is True,
    )

    # D. 固定时钟对照 _claim：第 119 秒 vs 第 120 秒
    s.release(k1, created_at=T0 + 1)  # C 段裸接管已把 created_at 换成 T0+1
    ev.require("重新占用", "claim 成功", s.claim(k1, operation=OP, fingerprint=FP, now=T0) is True, {})
    real_time = idem.time
    try:
        idem.time = FakeClock(T0 + IN_PROGRESS_TIMEOUT_SECONDS - 1)
        early = idem._claim(s, k1, operation=OP, fingerprint=FP)
        ev.require(
            f"第 {IN_PROGRESS_TIMEOUT_SECONDS - 1} 秒 _claim 判占用冲突",
            "IN_PROGRESS 且未 abandoned → Conflict(in_progress)（对外 409）",
            early.__class__.__name__ == "_Conflict" and getattr(early, "reason", "") == "in_progress",
            {"kind": early.__class__.__name__},
        )
        idem.time = FakeClock(T0 + IN_PROGRESS_TIMEOUT_SECONDS)
        taken = idem._claim(s, k1, operation=OP, fingerprint=FP)
        ev.require(
            f"第 {IN_PROGRESS_TIMEOUT_SECONDS} 秒 _claim 接管成功",
            "abandoned 判定成立，原子替换为新 created_at",
            taken.__class__.__name__ == "_Claimed",
            {"kind": taken.__class__.__name__},
        )
    finally:
        idem.time = real_time
    stale = s.complete(k1, created_at=T0, response={"statusCode": 202, "body": "old"})
    ev.require(
        "被接管后旧执行者 complete 被拒",
        "旧 created_at 条件写失败",
        stale is False,
        {"complete": stale},
    )

    # E. COMPLETED 重放与 24h 边界
    ok = s.complete(
        k1,
        created_at=T0 + IN_PROGRESS_TIMEOUT_SECONDS,
        response={"statusCode": 202, "body": json.dumps({"jobId": "j-1"})},
    )
    ev.require("接管者完成", "complete 成功", ok is True, {})
    real_time = idem.time
    try:
        idem.time = FakeClock(T0 + IN_PROGRESS_TIMEOUT_SECONDS + 10)
        replay = idem._claim(s, k1, operation=OP, fingerprint=FP)
        ev.require(
            "COMPLETED 未过期时重放原响应",
            "_claim 返回 _Replay（对外同参重放返回原 202）",
            replay.__class__.__name__ == "_Replay" and json.loads(replay.response["body"])["jobId"] == "j-1",
            {"kind": replay.__class__.__name__, "body": getattr(replay, "response", {}).get("body")},
        )
        idem.time = FakeClock(T0 + IN_PROGRESS_TIMEOUT_SECONDS + RECORD_TTL_SECONDS)
        expired = idem._claim(s, k1, operation=OP, fingerprint=FP)
        ev.require(
            "24h 到期点判定过期并重新受理",
            "ttl <= now → expired → take_over → _Claimed（原响应被清除）",
            expired.__class__.__name__ == "_Claimed",
            {"kind": expired.__class__.__name__},
        )
    finally:
        idem.time = real_time
    still = s.get(k1)
    ev.require(
        "到期接管后物理记录保留",
        "take_over 是条件替换而非删除，记录仍存在（禁止等待后台清理来证明过期）",
        bool(still),
        {"present": bool(still), "status": jsonable(still.get("status")) if still else None},
    )

    # F. 350 KiB 正文边界
    k_fit, k_big = key("tok-fit"), key("tok-big")
    s.claim(k_fit, operation=OP, fingerprint=FP, now=T0)
    body_fit = "x" * MAX_STORED_BODY_BYTES
    ok_fit = s.complete(k_fit, created_at=T0, response={"statusCode": 201, "body": body_fit})
    rec_fit = s.get(k_fit)
    ev.require(
        f"{MAX_STORED_BODY_BYTES} 字节正文完整保存",
        "complete 成功且回读 body 存在、无 body_omitted",
        bool(ok_fit) and rec_fit.get("body") == body_fit and not rec_fit.get("body_omitted"),
        {"body_len": len(rec_fit.get("body") or ""), "omitted": bool(rec_fit.get("body_omitted"))},
    )
    s.claim(k_big, operation=OP, fingerprint=FP, now=T0)
    ok_big = s.complete(k_big, created_at=T0, response={"statusCode": 201, "body": "y" * (MAX_STORED_BODY_BYTES + 1)})
    rec_big = s.get(k_big)
    ev.require(
        f"超出 1 字节（{MAX_STORED_BODY_BYTES + 1}）转 body_omitted",
        "complete 成功但 body 被移除、body_omitted=true",
        bool(ok_big) and rec_big.get("body_omitted") is True and not rec_big.get("body"),
        {"omitted": bool(rec_big.get("body_omitted"))},
    )
    replay_big = idem._replay_from(rec_big)
    ev.require(
        "body_omitted 的重放返回冲突",
        "_replay_from 判定 completed_not_replayable（对外 409，不得伪造原响应）",
        replay_big.__class__.__name__ == "_Conflict",
        {"kind": replay_big.__class__.__name__},
    )

    # G. 响应保存失败（条件写失败）
    k_fail = key("tok-savefail")
    s.claim(k_fail, operation=OP, fingerprint=FP, now=T0)
    saved = s.complete(k_fail, created_at=T0 + 999_999, response={"statusCode": 201, "body": "z"})
    rec_fail = s.get(k_fail)
    ev.require(
        "complete 条件失败（created_at 不符）",
        "complete 返回 False，记录仍 IN_PROGRESS（存在超时后重复执行风险，须带入 D4）",
        saved is False and bool(rec_fail) and rec_fail.get("status") == "IN_PROGRESS",
        {"complete": saved, "status": jsonable(rec_fail.get("status")) if rec_fail else None},
    )
    s.release(k_fail, created_at=T0)
    ev.require(
        "release 清理自己的占用",
        "正确 created_at 的 release 删除记录，重试可重新受理",
        s.get(k_fail) is None,
        {},
    )

    # H. 接管竞态：A 迟到结果被拒、接管者结果保留
    k_race = key("tok-race")
    s.claim(k_race, operation=OP, fingerprint=FP, now=T0)
    overtaken = s.take_over(
        k_race, operation=OP, fingerprint=FP, old_created_at=T0, now=T0 + IN_PROGRESS_TIMEOUT_SECONDS
    )
    a_late = s.complete(k_race, created_at=T0, response={"statusCode": 202, "body": "A-result"})
    b_finish = s.complete(
        k_race, created_at=T0 + IN_PROGRESS_TIMEOUT_SECONDS, response={"statusCode": 202, "body": "B-result"}
    )
    rec_race = s.get(k_race)
    ev.require(
        "接管竞态：A 迟到结果被拒、B 结果保留",
        "原生仅比较 created_at：A 的 complete(False) 被拒，B 的结果为最终正文（D4 要求本地拒绝陈旧接管并保留原结果）",
        bool(overtaken) and a_late is False and b_finish is True and rec_race.get("body") == "B-result",
        {"a_complete": a_late, "b_complete": b_finish, "final_body": rec_race.get("body")},
    )

    print(json.dumps(ev.counts))
    return 0 if ev.counts["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
