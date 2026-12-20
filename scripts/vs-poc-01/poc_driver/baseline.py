# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""基线预检：固定提交、锁文件、依赖、模块导入路径与七份策略摘要。

预检在导入原生模块前完成版本与路径核对；find_spec 只定位顶层模块，不执行模块体。
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import platform
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .config import (
    BUILT_IN_ROLES,
    EXPECTED_COMMIT,
    EXPECTED_PYTHON,
    EXPECTED_VERSIONS,
    REPO_ROOT,
    SEED_DIR,
)

NATIVE_MODULES = ("coa_common", "coa_authorization", "coa_serve", "coa_mcp")


def git_head(root: Path) -> str:
    """读取工作树提交；失败时返回空串。"""
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def sha256_file(path: Path) -> str:
    """文件摘要；文件不存在时返回空串。"""
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class BaselineReport:
    """预检证据，可直接脱敏写入运行清单。"""

    root: str
    commit: str
    python: str
    platform: str
    versions: dict[str, str] = field(default_factory=dict)
    origins: dict[str, str] = field(default_factory=dict)
    policy_digests: dict[str, str] = field(default_factory=dict)
    lock_digest: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _editable_markers(root: Path) -> list[str]:
    """检测可编辑安装标记，避免混入开发分支源码。"""
    site_packages = [path for path in (root / ".venv" / "lib").glob("python*/site-packages") if path.is_dir()]
    markers: list[str] = []
    for directory in site_packages:
        for marker in directory.glob("__editable__*.pth"):
            markers.append(str(marker))
        for pth in directory.glob("*.pth"):
            text = pth.read_text(errors="ignore")
            if str(REPO_ROOT) in text:
                markers.append(str(pth))
    return markers


def check_baseline(root: Path, *, expected_commit: str = EXPECTED_COMMIT) -> BaselineReport:
    """执行全部预检；返回报告而非直接退出，便于测试断言拒绝原因。"""
    root = root.resolve()
    report = BaselineReport(
        root=str(root),
        commit=git_head(root),
        python=".".join(str(part) for part in sys.version_info[:3]),
        platform=f"{platform.system()}/{platform.machine()}",
    )

    if report.commit != expected_commit:
        report.errors.append(f"commit_mismatch:{report.commit or 'unknown'}")
    if sys.version_info[:2] != EXPECTED_PYTHON:
        report.errors.append("python_version_mismatch")

    for name, expected in EXPECTED_VERSIONS.items():
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            actual = ""
        report.versions[name] = actual
        if actual != expected:
            report.errors.append(f"version_mismatch:{name}")

    report.lock_digest = sha256_file(root / "uv.lock")
    if not report.lock_digest:
        report.errors.append("lock_missing")

    for role_id, partition, filename in BUILT_IN_ROLES:
        digest = sha256_file(root / SEED_DIR / filename)
        report.policy_digests[f"{partition}/{role_id}"] = digest
        if not digest:
            report.errors.append(f"policy_missing:{filename}")

    for name in NATIVE_MODULES:
        spec = importlib.util.find_spec(name)
        origin = spec.origin if spec is not None else ""
        report.origins[name] = origin or ""
        if not origin:
            report.errors.append(f"module_missing:{name}")
            continue
        try:
            Path(origin).resolve().relative_to(root)
        except ValueError:
            report.errors.append(f"module_outside_baseline:{name}")

    markers = _editable_markers(root)
    if markers:
        report.errors.append(f"editable_install:{len(markers)}")
    return report
