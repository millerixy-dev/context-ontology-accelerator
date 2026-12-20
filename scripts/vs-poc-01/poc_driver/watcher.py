# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""F01 预启动观察进程：先就绪，再等触发后立即决策。

用文件信号做跨进程握手，避免把“删除后再启动进程”的启动耗时算进传播窗口。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import authz

NATIVE_MODULES = (
    "coa_mcp.auth.grant_resolver",
    "coa_mcp.auth.claims",
    "coa_serve.role_resolver",
    "coa_authorization.policy_loader",
    "coa_authorization.policy_evaluator",
    "coa_common.dao",
)


def now_ms() -> int:
    """跨进程可比的毫秒时间戳。"""
    return time.time_ns() // 1_000_000


def write_signal(path: Path, payload: dict[str, Any] | None = None) -> None:
    """原子写入一个信号文件，避免观察者读到半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    content = json.dumps(payload if payload is not None else {"at_ms": now_ms()}, ensure_ascii=False)
    temp.write_text(content, encoding="utf-8")
    temp.replace(path)


def read_signal(path: Path) -> dict[str, Any]:
    """读取信号文件；非对象内容按原始文本保留，便于诊断。"""
    text = path.read_text(encoding="utf-8")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}
    return value if isinstance(value, dict) else {"raw": text}


def wait_for_file(path: Path, *, timeout_s: float, interval_s: float = 0.005) -> bool:
    """等待信号文件出现；超时返回 False，不抛异常。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(interval_s)
    return path.is_file()


def warm_native_modules() -> list[str]:
    """在触发前导入首次决策会用到的原生模块，返回实际导入清单。"""
    return [name for name in NATIVE_MODULES if authz.native_import(name) is not None]


def serve(
    *,
    ready: Path,
    trigger: Path,
    result: Path,
    subject: str,
    domain: str,
    decide: Callable[[str, str], dict[str, Any]],
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """就绪后等待触发，立即执行决策并写出结果。"""
    modules = warm_native_modules()
    write_signal(ready, {"at_ms": now_ms(), "modules": modules})
    if not wait_for_file(trigger, timeout_s=timeout_s):
        outcome: dict[str, Any] = {
            "allowed": False,
            "reject_layer": "watcher-timeout",
            "probe_calls": 0,
            "error_type": "TimeoutError",
            "modules": modules,
        }
        write_signal(result, outcome)
        return outcome

    triggered_at_ms = int(read_signal(trigger).get("at_ms") or 0)
    started_at_ms = now_ms()
    try:
        decision = dict(decide(subject, domain))
    except Exception as exc:  # 观察进程自身失败也要落证据，不能静默
        decision = {
            "allowed": False,
            "reject_layer": f"error:{type(exc).__name__}",
            "probe_calls": 0,
            "error_type": type(exc).__name__,
        }
    decision.update(
        {
            "triggered_at_ms": triggered_at_ms,
            "decision_started_at_ms": started_at_ms,
            "decided_at_ms": now_ms(),
            "modules": modules,
        }
    )
    write_signal(result, decision)
    return decision
