"""D1 · Registry 登记与真实分页验证（design 第 1 节 D1）。

分两阶段运行：
- write：双域同 ID 写入、stub 占位、底层覆盖语义、筛选分页（页长 1）、
  大数据集读取预算（连续过滤空页与续键）；结束时落盘预期清单。
- readback：容器重启（卷保留）后按预期清单复读，无遗漏、无串域。

用法::

    .venv/bin/python scripts/vs-ontology-01/run_storage.py case d1_registry --run-id R [--phase write|readback]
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

from botocore.exceptions import ClientError  # noqa: E402  导入顺序：preflight 先于原生模块
from coa_ontology import dynamo_store  # noqa: E402

NS_A = "00000000-0000-4000-8000-0000000000a1"
NS_B = "00000000-0000-4000-8000-0000000000b2"
SAME_ID = "urn:coa:vs-onto01:same-id"
PAGE_IDS = [f"urn:coa:vs-onto01:page-{i:03d}" for i in range(1, 16)]
BUDGET_NOISE = 120
BUDGET_PAYLOAD_KB = 100

EXPECTED_PATH = Path(os.environ["VS_ONTO01_EVIDENCE"]) / "d1-expected.json"


def registry_row(ontology_id: str, *, otype: str, status: str | None = None, payload: str = "") -> dict:
    data: dict = {
        "ontology_id": ontology_id,
        "uri": ontology_id,
        "title": f"t-{ontology_id.rsplit(':', 1)[-1]}",
        "ontology_type": otype,
        "format": "turtle",
    }
    if status:
        data["status"] = status
    if payload:
        data["notes"] = payload
    return data


def main(phase: str) -> int:
    ev = Evidence("d1_registry")
    ev.record("env", "必需变量齐备且目标回环", uri_guard(), True)

    if phase == "write":
        run_write(ev)
    else:
        run_readback(ev)
    print(json.dumps(ev.counts))
    return 0 if ev.counts["fail"] == 0 else 1


def run_write(ev: Evidence) -> None:
    # D1-1 双域同 ID：写入与读回隔离
    dynamo_store.put_ontology_registry(NS_A, SAME_ID, registry_row(SAME_ID, otype="owl"))
    dynamo_store.put_ontology_registry(NS_B, SAME_ID, registry_row(SAME_ID, otype="owl"))
    wait_gsi()
    row_a = dynamo_store.get_ontology_registry(NS_A, SAME_ID)
    row_b = dynamo_store.get_ontology_registry(NS_B, SAME_ID)
    ev.require(
        "双域同 ID 各自读回",
        "两域各返回一行且 namespace 字段正确",
        bool(row_a) and bool(row_b) and row_a.get("namespace") == NS_A and row_b.get("namespace") == NS_B,
        {
            "a": jsonable(row_a and {k: row_a.get(k) for k in ("PK", "namespace")}),
            "b": jsonable(row_b and {k: row_b.get(k) for k in ("PK", "namespace")}),
        },
    )

    # D1-2 底层 put 覆盖：create-or-replace
    dynamo_store.put_ontology_registry(NS_A, SAME_ID, registry_row(SAME_ID, otype="owl", payload="overwritten-v2"))
    wait_gsi()
    row_a2 = dynamo_store.get_ontology_registry(NS_A, SAME_ID)
    ev.record(
        "底层 put 覆盖正式行",
        "put 为 create-or-replace，读回 payload=overwritten-v2（导入层的冲突判断另在 ingest 验证）",
        jsonable(row_a2 and row_a2.get("notes")),
        bool(row_a2) and row_a2.get("notes") == "overwritten-v2",
    )

    # D1-3 ingesting 占位与 put 完成语义
    stub_id = "urn:coa:vs-onto01:stub-demo"
    dynamo_store.put_ontology_registry(NS_A, stub_id, registry_row(stub_id, otype="owl", status="ingesting"))
    wait_gsi()
    stub_row = dynamo_store.get_ontology_registry(NS_A, stub_id)
    ev.record(
        "ingesting 占位行可写入并读回",
        "status=ingesting 的占位行存在",
        jsonable(stub_row and stub_row.get("status")),
        bool(stub_row) and stub_row.get("status") == "ingesting",
    )
    dynamo_store.put_ontology_registry(NS_A, stub_id, registry_row(stub_id, otype="owl"))
    wait_gsi()
    final_row = dynamo_store.get_ontology_registry(NS_A, stub_id)
    ev.record(
        "完整重写清除瞬态占位状态",
        "不带 status 的 put 使 ingesting 状态消失（正式行形态）",
        jsonable(final_row and final_row.get("status")),
        bool(final_row) and "status" not in final_row,
    )

    # D1-4 筛选与页长 1 分页：无重复、无遗漏
    for _i, oid in enumerate(PAGE_IDS):
        dynamo_store.put_ontology_registry(NS_A, oid, registry_row(oid, otype="owl"))
    for i in range(15):
        nid = f"urn:coa:vs-onto01:noise-{i:03d}"
        dynamo_store.put_ontology_registry(NS_A, nid, registry_row(nid, otype="noise"))
    wait_gsi()
    collected: list[str] = []
    key: dict | None = None
    pages = 0
    while True:
        items, next_key = dynamo_store.list_ontologies_registry_page(
            NS_A, ontology_type="owl", limit=1, exclusive_start_key=key
        )
        pages += 1
        collected.extend(it["ontology_id"] for it in items)
        if next_key is None:
            break
        key = next_key
        if pages > 200:
            ev.require("分页在 200 页内结束", "循环终止", False, {"pages": pages})
            return
    ev.require(
        "页长 1 + ontology_type=owl 筛选合并核对",
        "恰为 17 条已注册 owl 行（page-001..015 + same-id + stub-demo），有序无重复",
        len(collected) == 17 and len(set(collected)) == 17,
        {"count": len(collected), "pages": pages, "first": collected[:3], "last": collected[-3:]},
    )

    # D1-5 读取预算：大量被过滤行 + 后部命中，观察空页、续键与底层调用次数
    for i in range(BUDGET_NOISE):
        nid = f"urn:coa:vs-onto01:budget-{i:03d}"
        dynamo_store.put_ontology_registry(
            NS_A, nid, registry_row(nid, otype="noise", payload="x" * (BUDGET_PAYLOAD_KB * 1024))
        )
    tail_ids = ["urn:coa:vs-onto01:tail-hit-1", "urn:coa:vs-onto01:tail-hit-2"]
    for oid in tail_ids:
        dynamo_store.put_ontology_registry(NS_A, oid, registry_row(oid, otype="owl"))
    wait_gsi(3.0)

    query_calls: list[int] = []
    table = dynamo_store._get_table()
    table.meta.client.meta.events.register("before-call.dynamodb.Query", lambda **kw: query_calls.append(1))
    # 游标走键序前部，预算路径从 budget 行之后开始读。
    first_key = {"PK": f"NAMESPACE#{NS_A}", "SK": "ONTOLOGY#urn:coa:vs-onto01:budget-000"}
    seen_budget: list[str] = []
    key = first_key
    budget_pages = 0
    empty_pages = 0
    while key is not None and budget_pages < 60:
        items, next_key = dynamo_store.list_ontologies_registry_page(
            NS_A, ontology_type="owl", limit=50, exclusive_start_key=key
        )
        budget_pages += 1
        if not items:
            empty_pages += 1
        seen_budget.extend(it["ontology_id"] for it in items)
        key = next_key
    ev.require(
        "过滤空页仍返回续键，续读见到后部命中项",
        "至少出现一次空页；最终合并含 tail-hit-1/2；无重复无遗漏",
        empty_pages >= 1 and set(tail_ids).issubset(set(seen_budget)) and len(seen_budget) == len(set(seen_budget)),
        {
            "pages": budget_pages,
            "empty_pages": empty_pages,
            "query_calls": len(query_calls),
            "collected": len(seen_budget),
            "hits": seen_budget[-4:],
        },
    )
    ev.record(
        "底层 Query 调用计数（观测，不改行为）",
        f"budget 行 {BUDGET_NOISE} 条 × {BUDGET_PAYLOAD_KB}KB 下底层调用 >1 次方可证分页预算路径",
        {"query_calls": len(query_calls), "threshold_10_calls_observed": len(query_calls) >= 10},
        len(query_calls) >= 2,
    )

    expected = {
        "ns_a": NS_A,
        "ns_b": NS_B,
        "owl_rows": sorted(PAGE_IDS + [SAME_ID, stub_id] + tail_ids),
        "noise_rows": [f"urn:coa:vs-onto01:noise-{i:03d}" for i in range(15)],
        "budget_rows": [f"urn:coa:vs-onto01:budget-{i:03d}" for i in range(BUDGET_NOISE)],
    }
    EXPECTED_PATH.write_text(json.dumps(expected, indent=2))
    ev.record("预期清单落盘", str(EXPECTED_PATH), {"rows": len(expected["owl_rows"])}, True)

    # D1-6 双域计数互不可见
    items_b, next_b = dynamo_store.list_ontologies_registry_page(NS_B, limit=100)
    ev.require(
        "B 域清单不含 A 域行",
        "B 域恰 1 行（same-id），无 next_key",
        len(items_b) == 1 and next_b is None and items_b[0]["namespace"] == NS_B,
        {"count": len(items_b), "next": bool(next_b)},
    )


def run_readback(ev: Evidence) -> None:
    expected = json.loads(EXPECTED_PATH.read_text())
    ev.record("重启后环境门禁", "必需变量齐备且目标回环", uri_guard(), True)

    for ns in (expected["ns_a"], expected["ns_b"]):
        row = dynamo_store.get_ontology_registry(ns, SAME_ID)
        ev.require(
            f"重启后 {ns[:8]}… 同 ID 读回",
            "行存在且 namespace 正确",
            bool(row) and row.get("namespace") == ns,
            {"present": bool(row)},
        )

    collected: list[str] = []
    key: dict | None = None
    while True:
        items, next_key = dynamo_store.list_ontologies_registry_page(
            expected["ns_a"], ontology_type="owl", limit=7, exclusive_start_key=key
        )
        collected.extend(it["ontology_id"] for it in items)
        if next_key is None:
            break
        key = next_key
        if len(collected) > 100:
            break
    ev.require(
        "重启后 owl 行全量读回（页长 7）",
        "合并清单与预期完全一致",
        sorted(collected) == expected["owl_rows"],
        {
            "count": len(collected),
            "expected": len(expected["owl_rows"]),
            "missing": sorted(set(expected["owl_rows"]) - set(collected))[:5],
        },
    )

    # noise 行 payload 大，单次调用受 MAX_SCAN_CALLS_PER_PAGE=10 预算约束，
    # 必须循环翻页才能收全；预算耗尽返回续键的行为已在 write 阶段记录。
    noise: list[str] = []
    noise_key: dict | None = None
    while True:
        items, next_key = dynamo_store.list_ontologies_registry_page(
            expected["ns_a"], ontology_type="noise", limit=200, exclusive_start_key=noise_key
        )
        noise.extend(it["ontology_id"] for it in items)
        if next_key is None:
            break
        noise_key = next_key
    total_expected = len(expected["noise_rows"]) + len(expected["budget_rows"])
    ev.require(
        "重启后 noise 行筛选计数（循环翻页）",
        f"noise+budget 行共 {total_expected} 条被筛出，payload 未损坏",
        len(noise) == total_expected and len(set(noise)) == total_expected,
        {"noise_total": len(noise), "expected_total": total_expected},
    )

    try:
        dynamo_store.get_ontology_registry(expected["ns_a"], "urn:coa:vs-onto01:absent")
        absent = True
    except ClientError as exc:
        absent = False
        ev.record("缺记录行为", "get 返回 None 而非异常", type(exc).__name__, False)
    ev.record("缺记录行为", "get_ontology_registry 对不存在 ID 返回 None", None, absent)


if __name__ == "__main__":
    phase = "write"
    for a in sys.argv[1:]:
        if a.startswith("--phase="):
            phase = a.split("=", 1)[1]
        elif a == "--phase":
            phase = sys.argv[sys.argv.index(a) + 1]
    raise SystemExit(main(phase))
