# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""按用例关联证据并给出复用分类；缺轮、旧记录与未验证项单独标记。"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .config import DOMAINS
from .evidence import redact

DIRECT = "直接复用"
ADAPT = "需外围适配"
BLOCK = "阻断"
NOT_VERIFIED = "未验证"

_GLOBAL_RESOURCE = re.compile(r"global=(\d+)\s+resource=(\d+)")


def load_records(path: Path) -> list[dict[str, Any]]:
    """读取一个 JSONL 证据文件；文件缺失返回空列表。"""
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _identity(record: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """证据关联键：后端、用例、主体、域、动作与阶段。后端在筛选时固定。"""
    return (
        str(record.get("case_id", "")),
        str(record.get("subject", "")),
        str(record.get("domain", "")),
        str(record.get("action", "")),
        str(record.get("stage", "")),
    )


def _latest_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一关联键只保留时间戳最新的记录，避免旧运行结果覆盖修复结果。"""
    latest: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for record in records:
        key = _identity(record)
        current = latest.get(key)
        if current is None or str(record.get("timestamp", "")) >= str(current.get("timestamp", "")):
            latest[key] = record
    return sorted(latest.values(), key=lambda item: (*_identity(item), str(item.get("timestamp", ""))))


def _is_decision_text(value: str, word: str) -> bool:
    return value == word or value.startswith(f"{word};")


def classify(record: dict[str, Any]) -> str:
    """单条证据的分类：直接复用 / 需外围适配 / 阻断 / 未验证。"""
    actual = str(record.get("actual", ""))
    expected = str(record.get("expected", ""))
    case_id = str(record.get("case_id", ""))
    stage = str(record.get("stage", ""))
    domain = str(record.get("domain", ""))
    error_type = str(record.get("error_type", ""))
    lowered = actual.lower()

    if actual == "not-verified" or "not-run" in lowered or "timeout" in lowered or "timed out" in lowered:
        return NOT_VERIFIED
    if record.get("matches_product_expectation") is False:
        return ADAPT

    if case_id.startswith("SIG-"):
        if actual == expected:
            return DIRECT
        if record.get("backend") == "B" and expected == "rejected" and actual == "accepted":
            return ADAPT
        return BLOCK

    if case_id == "F01":
        first = record.get("first_decision") or {}
        stable = record.get("stable_decision") or {}
        if "converged=false" in lowered or stable.get("allowed") is True:
            return BLOCK
        if first.get("allowed") is True or "first_allowed=true" in lowered:
            return ADAPT
        return DIRECT

    if case_id in {"P07", "P08"}:
        if stage == "index-state":
            try:
                observed = ast.literal_eval(actual) if actual.startswith("{") else {}
            except (SyntaxError, ValueError):
                observed = {}
            visible = bool(observed) and all(
                isinstance(item, dict)
                and item.get("projection") == "ALL"
                and int(item.get("items", 0) or 0) > 0
                and int(item.get("pages", 0) or 0) > 0
                for item in observed.values()
            )
            return DIRECT if visible else BLOCK
        if error_type in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
            readback = record.get("readback") or {}
            partial = "new_key_exists=true" in lowered or "partial" in lowered or readback.get("new_item") is not None
            return BLOCK if partial else DIRECT
        return DIRECT if actual == "ok" or actual == expected else BLOCK

    if case_id == "F07":
        try:
            targets = ast.literal_eval(actual) if actual.startswith("[") else []
        except (SyntaxError, ValueError):
            targets = []
        if domain not in DOMAINS:
            return BLOCK
        expected_targets = [DOMAINS[domain]] if record.get("probe_calls") == 1 else []
        calls = int(record.get("probe_calls", 0) or 0)
        return DIRECT if list(targets) == expected_targets and calls == len(expected_targets) else BLOCK

    if case_id == "P02":
        readback = record.get("readback") or {}
        matched = _GLOBAL_RESOURCE.match(actual)
        if not matched:
            return BLOCK
        counts_match = int(matched.group(1)) == len(readback.get("global_roles", [])) and int(matched.group(2)) == len(
            readback.get("resource_roles", [])
        )
        return DIRECT if counts_match and readback.get("policies_nonempty") is True else BLOCK

    if case_id == "P03":
        visibility = record.get("visibility") or {}
        return DIRECT if actual == "non-empty" and visibility.get("policies_nonempty") is True else BLOCK

    if case_id == "P01":
        if stage == "initialize" or actual == expected or "projections=true; counts=true; policies=true" in lowered:
            return DIRECT
        if actual == "complete":
            readback = record.get("readback") or []
            return DIRECT if all(isinstance(item, dict) and item.get("ok") is True for item in readback) else BLOCK
        if actual == "ok":
            return DIRECT
        return BLOCK

    if case_id == "F04":
        return DIRECT if actual == "deny" else BLOCK

    if case_id == "F05":
        if actual == "deny":
            if stage == "service-stop" and record.get("reject_layer") != "service-unavailable":
                return ADAPT
            if int(record.get("probe_calls", 0) or 0) == 0:
                return DIRECT
        return BLOCK

    if actual == expected or _is_decision_text(actual, "allow") and "allow" in expected:
        return DIRECT
    if _is_decision_text(actual, "deny") and "deny" in expected:
        return DIRECT
    if actual in {"allow", "deny"}:
        return BLOCK
    if expected and actual and (expected.lower() in lowered or actual.lower() in expected.lower()):
        return DIRECT
    return NOT_VERIFIED


def summarize(output: Path, backends: tuple[str, ...] = ("A", "B")) -> dict[str, Any]:
    """汇总两轮证据；缺轮不引用另一轮结果，旧记录不覆盖最新记录。"""
    all_records = [record for path in sorted(output.glob("*.jsonl")) for record in load_records(path)]
    per_backend: dict[str, Any] = {}
    notes: list[str] = []

    for backend in backends:
        records = [record for record in all_records if record.get("backend") == backend]
        if not records:
            per_backend[backend] = {
                "executed": False,
                "records": 0,
                "latest_records": 0,
                "counts": {},
                "cases": {},
                "notes": [],
            }
            continue

        latest = _latest_records(records)
        classifications = {_identity(record): classify(record) for record in latest}
        counts = Counter(classifications.values())
        cases: dict[str, list[str]] = defaultdict(list)
        for record in latest:
            cases[str(record.get("case_id", ""))].append(classifications[_identity(record)])
        case_summary = {case_id: sorted(set(values)) for case_id, values in sorted(cases.items())}

        backend_notes: list[str] = []
        stale_count = len(records) - len(latest)
        if stale_count:
            backend_notes.append(f"忽略 {stale_count} 条同键旧记录，仅以最新证据分类")
        if ADAPT in counts:
            backend_notes.append("存在需外围适配项；不得按原生直接复用处理")
        if any(str(record.get("case_id", "")).startswith("SIG-") and classify(record) == ADAPT for record in latest):
            backend_notes.append("存储签名差异已单列，不代表 COA 用户获准")
        if BLOCK in counts:
            blocked = [case_id for case_id, values in case_summary.items() if BLOCK in values]
            backend_notes.append(f"存在阻断项：{', '.join(blocked)}")
        unverified = [case_id for case_id, values in case_summary.items() if NOT_VERIFIED in values]
        if unverified:
            backend_notes.append(f"存在未验证项：{', '.join(unverified)}")
        per_backend[backend] = {
            "executed": True,
            "records": len(records),
            "latest_records": len(latest),
            "counts": dict(counts),
            "cases": case_summary,
            "notes": backend_notes,
        }
        notes.extend(f"{backend}: {note}" for note in backend_notes)

    differences: list[str] = []
    if per_backend["A"]["executed"] and not per_backend["B"]["executed"]:
        differences.append("B 轮未执行，不得宣称完成对照")
        notes.append("B 轮未执行，不得宣称完成对照")
    if per_backend["A"]["executed"] and per_backend["B"]["executed"]:
        for case_id in sorted(set(per_backend["A"]["cases"]) | set(per_backend["B"]["cases"])):
            first = per_backend["A"]["cases"].get(case_id, [])
            second = per_backend["B"]["cases"].get(case_id, [])
            if first != second:
                differences.append(f"{case_id}: A={first} B={second}")

    return redact(
        {
            "backends": per_backend,
            "differences": differences,
            "notes": notes,
            "completed": all(per_backend[name]["executed"] for name in backends),
        }
    )
