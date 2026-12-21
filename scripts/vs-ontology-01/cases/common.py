"""D1-D4 用例公共层：导入前环境门禁、回环目标确认、证据记录。

设计约束（design 第 1 节）：
- 必需环境变量在导入任何原生模块前必须就位，否则拒绝运行；
- AWS_EC2_METADATA_DISABLED=true，清除代理；
- 目标必须全部指向指定回环端点，禁止模拟通过；
- ExtendDB 回读数值恒为 Decimal，证据序列化统一经 ``jsonable``。
"""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

REQUIRED_VARS = (
    "AWS_ENDPOINT_URL_DYNAMODB",
    "DYNAMODB_TABLE",
    "DYNAMODB_REGION",
    "IDEMPOTENCY_TABLE",
    "ONTOLOGY_ARTIFACTS_BUCKET",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)


def preflight() -> dict[str, str]:
    """导入原生模块前的环境门禁。任何缺失或非回环目标直接拒绝。"""
    missing = [v for v in REQUIRED_VARS if not os.getenv(v)]
    if missing:
        raise RuntimeError(f"缺少必需环境变量，拒绝运行: {missing}")
    endpoint = os.environ["AWS_ENDPOINT_URL_DYNAMODB"]
    if "127.0.0.1" not in endpoint and "localhost" not in endpoint:
        raise RuntimeError(f"DynamoDB 端点非回环: {endpoint}")
    if os.environ.get("AWS_EC2_METADATA_DISABLED") != "true":
        raise RuntimeError("AWS_EC2_METADATA_DISABLED 必须为 true")
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        if os.getenv(var):
            raise RuntimeError(f"检测到代理环境变量 {var}，拒绝运行")
    return {v: os.environ.get(v, "") for v in REQUIRED_VARS}


def jsonable(value: Any) -> Any:
    """ExtendDB 回读含 Decimal；统一恢复数值语义并保证可 JSON 序列化。"""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class Evidence:
    """JSONL 证据写入器；每条含用例、步骤、期望、实测与结论。"""

    def __init__(self, case: str) -> None:
        root = os.environ["VS_ONTO01_EVIDENCE"]
        run_id = os.environ["VS_ONTO01_RUN_ID"]
        self.path = Path(root) / f"{case}-evidence.jsonl"
        self.case = case
        self.run_id = run_id
        self.counts = {"pass": 0, "fail": 0}

    def record(self, step: str, expected: str, observed: Any, passed: bool, **extra: Any) -> None:
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "case": self.case,
            "step": step,
            "expected": expected,
            "observed": jsonable(observed),
            "pass": passed,
            **jsonable(extra),
        }
        with self.path.open("a") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.counts["pass" if passed else "fail"] += 1
        print(f"[{'PASS' if passed else 'FAIL'}] {step}")

    def require(self, step: str, expected: str, condition: bool, observed: Any, **extra: Any) -> None:
        self.record(step, expected, observed, condition, **extra)
        if not condition:
            raise AssertionError(f"验证失败: {step}")

    def summary(self) -> dict[str, object]:
        return {"case": self.__class__.__name__, **self.counts}


def uri_guard(check_endpoint: bool = True) -> dict[str, Any]:
    """导入 dynamo_store 后确认实际目标全为指定回环服务。"""
    from coa_ontology import dynamo_store

    endpoint = os.environ["AWS_ENDPOINT_URL_DYNAMODB"]
    guard: dict[str, Any] = {"endpoint_env": endpoint}
    if check_endpoint:
        table = dynamo_store._get_table()
        real = table.meta.client.meta.endpoint_url
        guard["table_endpoint"] = real
        host = real.split("//", 1)[-1].split(":", 1)[0]
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = "unresolved"
        guard["resolved_ip"] = ip
        if ip not in ("127.0.0.1", "::1"):
            raise RuntimeError(f"表客户端解析到非回环地址 {ip}（endpoint={real}）")
        # 桶名已配置时不允许出现 STS 查询路径
        bucket = dynamo_store.resolve_ontology_bucket()
        guard["resolved_bucket"] = bucket
        if bucket != os.environ["ONTOLOGY_ARTIFACTS_BUCKET"]:
            raise RuntimeError(f"桶名解析偏离配置值: {bucket}")
    return guard


def wait_gsi(seconds: float = 2.0) -> None:
    """已知陷阱：直写后 GSI/索引读回存在秒级最终一致，等待后再断言。"""
    time.sleep(seconds)


def table_name() -> str:
    return os.environ["DYNAMODB_TABLE"]
