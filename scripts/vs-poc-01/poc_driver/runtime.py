# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""原生模块的唯一导入入口：先注入环境，再核对基线，最后导入。"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .baseline import BaselineReport, check_baseline
from .config import DEFAULT_BASELINE
from .environment import BACKENDS, BackendEndpoint, install_environment, validate_environment


@dataclass
class RuntimeState:
    """当前进程的已验证状态。"""

    baseline_root: Path
    report: BaselineReport
    backend_alias: str
    endpoint_url: str


_STATE: RuntimeState | None = None
_MODULES: dict[str, ModuleType] = {}


def prepare(baseline_root: Path, env: dict[str, str], *, backend_alias: str) -> BaselineReport:
    """注入环境并核对基线；错误环境直接拒绝，不给原生模块导入机会。"""
    global _STATE
    endpoint_url = env.get("AWS_ENDPOINT_URL_DYNAMODB", "")
    errors = validate_environment(env, _endpoint_for(backend_alias))
    if errors:
        raise ValueError("环境预检失败: " + ", ".join(errors))

    install_environment(env)
    report = check_baseline(baseline_root)
    if not report.ok:
        raise ValueError("基线预检失败: " + ", ".join(report.errors))

    _STATE = RuntimeState(baseline_root.resolve(), report, backend_alias, endpoint_url)
    _MODULES.clear()
    return report


def _endpoint_for(alias: str) -> BackendEndpoint:
    """按别名取端点规格；端口由 config 的固定值保证，不信任传入 URL。"""
    if alias not in BACKENDS:
        raise ValueError(f"未知后端别名: {alias}")
    return BACKENDS[alias]


def state() -> RuntimeState:
    """返回已验证状态，未 prepare 时拒绝。"""
    if _STATE is None:
        raise RuntimeError("尚未调用 prepare()：禁止导入原生模块")
    return _STATE


def native_import(name: str) -> ModuleType:
    """导入原生模块并核对导入路径仍位于基线工作树。"""
    current = state()
    if name in _MODULES:
        return _MODULES[name]
    module = importlib.import_module(name)
    origin = getattr(module, "__file__", "") or ""
    try:
        Path(origin).resolve().relative_to(current.baseline_root)
    except ValueError as exc:
        raise RuntimeError(f"原生模块来源越界: {name} -> {origin}") from exc
    _MODULES[name] = module
    return module


def baseline_root() -> Path:
    """返回当前基线工作树路径。"""
    return state().baseline_root


def default_root() -> Path:
    """返回默认基线工作树路径。"""
    return DEFAULT_BASELINE
