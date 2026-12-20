# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""运行时入口：环境或基线不合法时不给原生模块导入机会。"""

from __future__ import annotations

from pathlib import Path

import pytest
from poc_driver.baseline import check_baseline
from poc_driver.config import DEFAULT_BASELINE
from poc_driver.environment import BACKENDS, build_environment
from poc_driver.runtime import native_import, prepare


def test_wrong_commit_is_rejected() -> None:
    report = check_baseline(DEFAULT_BASELINE, expected_commit="0" * 40)
    assert any(error.startswith("commit_mismatch:") for error in report.errors)


def test_prepare_rejects_bad_endpoint_before_import() -> None:
    env = build_environment(
        BACKENDS["A"],
        access_key_id="AKIAPOCLOCAL0000000000",
        secret_access_key="local-only-value",
    )
    env["AWS_ENDPOINT_URL_DYNAMODB"] = "http://example.com:18080"
    with pytest.raises(ValueError, match="endpoint_host_not_loopback"):
        prepare(DEFAULT_BASELINE, env, backend_alias="A")


def test_prepare_allows_native_import_from_baseline() -> None:
    env = build_environment(
        BACKENDS["B"],
        access_key_id="local",
        secret_access_key="local",
    )
    report = prepare(DEFAULT_BASELINE, env, backend_alias="B")
    assert report.ok
    module = native_import("coa_common")
    assert Path(module.__file__ or "").resolve().is_relative_to(DEFAULT_BASELINE)
