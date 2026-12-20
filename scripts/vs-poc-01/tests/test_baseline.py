# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""基线预检：拒绝错误提交、开发分支导入路径和缺文件。"""

from __future__ import annotations

from pathlib import Path

from poc_driver.baseline import check_baseline, sha256_file
from poc_driver.config import DEFAULT_BASELINE, REPO_ROOT


def test_baseline_report_is_ok() -> None:
    report = check_baseline(DEFAULT_BASELINE)
    assert report.ok, report.errors
    assert len(report.policy_digests) == 7
    assert all(report.policy_digests.values())
    assert len(report.origins) == 4


def test_dev_branch_is_rejected() -> None:
    report = check_baseline(REPO_ROOT)
    assert any(error.startswith("commit_mismatch:") for error in report.errors)
    assert any(error.startswith("module_outside_baseline:") for error in report.errors)


def test_missing_root_is_rejected(tmp_path: Path) -> None:
    report = check_baseline(tmp_path)
    assert "commit_mismatch:unknown" in report.errors
    assert "lock_missing" in report.errors
    assert "policy_missing:default.cedar" in report.errors


def test_sha256_file_missing_is_empty(tmp_path: Path) -> None:
    assert sha256_file(tmp_path / "absent") == ""
