# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""脱敏证据与运行清单：只写允许字段，凭据与原始容器日志不落盘。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

SECRET_KEYS = re.compile(r"(secret|token|password|credential|access[_-]?key|authorization|cookie)", re.IGNORECASE)
AKIA_PATTERN = re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")
JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")

ALLOWED_EXTRA = frozenset(
    {
        "reject_layer",
        "probe_calls",
        "error_type",
        "notes",
        "duration_ms",
        "readback",
        "visibility",
        "first_decision",
        "stable_decision",
        "index_state",
        "emf_lines",
        "outbound_targets",
        "expected_reason",
        "actual_reason",
        "stage_detail",
        "sample_interval_ms",
        "timeout_ms",
        "matches_product_expectation",
    }
)


def redact(value: Any) -> Any:
    """递归脱敏：敏感键整体移除，文本中的密钥/令牌模式替换。"""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if SECRET_KEYS.search(str(key)):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = redact(item)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, Decimal):
        # DynamoDB 数值经 boto3 读回为 Decimal，证据里转成普通数字。
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, str):
        text = AKIA_PATTERN.sub("[REDACTED]", value)
        text = JWT_PATTERN.sub("[REDACTED]", text)
        text = BEARER_PATTERN.sub("Bearer [REDACTED]", text)
        return text
    return value


@dataclass
class RunManifest:
    """本轮创建的资源清单；只清理登记过的资源。"""

    run_id: str
    backend: str
    created: list[dict[str, str]] = field(default_factory=list)
    before_containers: list[str] = field(default_factory=list)
    before_volumes: list[str] = field(default_factory=list)
    path: Path | None = None

    def add(self, kind: str, name: str) -> None:
        """登记本轮创建的资源。"""
        self.created.append({"kind": kind, "name": name})
        self.save()

    def owns(self, kind: str, name: str) -> bool:
        """判断资源是否由本轮创建。"""
        return any(item == {"kind": kind, "name": name} for item in self.created)

    def save(self, path: Path | None = None) -> Path:
        """把清单写入指定路径；默认使用初始化时的路径。"""
        target = path or self.path
        if target is None:
            raise RuntimeError("运行清单未设置输出路径")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "run_id": self.run_id,
                    "backend": self.backend,
                    "created": self.created,
                    "before_containers": self.before_containers,
                    "before_volumes": self.before_volumes,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        self.path = target
        return target


class EvidenceWriter:
    """逐用例写入脱敏 JSONL 记录。"""

    def __init__(self, path: Path, run_id: str, backend: str) -> None:
        self.path = path
        self.run_id = run_id
        self.backend = backend
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ignored_extras: set[str] = set()

    def record(
        self,
        case_id: str,
        *,
        subject: str = "",
        domain: str = "",
        action: str = "",
        stage: str = "",
        expected: str = "",
        actual: str = "",
        **extra: Any,
    ) -> dict[str, Any]:
        """写入一条记录并返回脱敏后的内容。"""
        allowed = {key: value for key, value in extra.items() if key in ALLOWED_EXTRA}
        self.ignored_extras.update(set(extra) - set(allowed))
        entry: dict[str, Any] = {
            "run_id": self.run_id,
            "backend": self.backend,
            "timestamp": datetime.now(UTC).isoformat(),
            "case_id": case_id,
            "subject": subject,
            "domain": domain,
            "action": action,
            "stage": stage,
            "expected": expected,
            "actual": actual,
            **allowed,
        }
        redacted = redact(entry)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(redacted, ensure_ascii=False) + "\n")
        return redacted
