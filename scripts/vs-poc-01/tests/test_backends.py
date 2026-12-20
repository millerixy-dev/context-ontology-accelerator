# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""后端固定：镜像摘要、唯一命名与已有资源保护。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from poc_driver import backends
from poc_driver.evidence import RunManifest


def _result(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_pinned_digests_are_platform_specific() -> None:
    arm = backends.pinned_image("A", arch="arm64")
    intel = backends.pinned_image("A", arch="amd64")
    assert arm.endswith(backends.IMAGE_DIGESTS["A"]["arm64"])
    assert intel.endswith(backends.IMAGE_DIGESTS["A"]["amd64"])
    assert arm != intel


def test_spec_names_are_run_scoped() -> None:
    spec = backends.build_spec("A", "Round_A_01")
    assert spec.container == "vs-poc01-a-round-a-01"
    assert spec.volume.endswith("-data")
    assert spec.endpoint.port == 18080


@pytest.mark.parametrize(
    ("containers", "volumes", "message"),
    [
        ("vs-poc01-a-run-1\n", "", "容器已存在"),
        ("", "vs-poc01-a-run-1-data\n", "数据卷已存在"),
    ],
)
def test_existing_resource_blocks_start(
    monkeypatch: pytest.MonkeyPatch, containers: str, volumes: str, message: str
) -> None:
    monkeypatch.setattr(backends, "existing_resources", lambda: (set(containers.split()), set(volumes.split())))
    spec = backends.build_spec("A", "run-1")
    manifest = RunManifest("run-1", "A", path=Path("/tmp/manifest-not-written.json"))
    with pytest.raises(RuntimeError, match=message):
        backends.start(spec, manifest)


def test_cleanup_checks_preexisting_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        backends,
        "existing_resources",
        lambda: ({"vs01-fuseki"}, {"vs01-data"}),
    )
    backends.assert_existing_unchanged(({"vs01-fuseki"}, {"vs01-data"}))
    with pytest.raises(RuntimeError, match="已有资源被意外删除"):
        backends.assert_existing_unchanged(({"vs01-fuseki", "old-container"}, {"vs01-data"}))


def test_builtin_credential_is_not_passed_as_custom(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """extenddb-dev 已内置示例凭据；同名 AKIA 作为自定义凭据会被拒绝。"""
    calls: list[list[str]] = []

    def fake_docker(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[0] == "inspect":
            return _result(stdout="true\n")
        return _result()

    monkeypatch.setattr(backends, "existing_resources", lambda: (set(), set()))
    monkeypatch.setattr(backends, "_docker", fake_docker)
    monkeypatch.setattr(backends, "wait_healthy", lambda spec, **kwargs: True)
    spec = backends.build_spec("A", "run-1")
    manifest = RunManifest("run-1", "A", path=tmp_path / "m1.json")

    backends.start(
        spec,
        manifest,
        credentials={
            "access_key_id": "AKIAIOSFODNN7EXAMPLE",
            "secret_access_key": "local-only",
        },
    )
    run_call = next(call for call in calls if call[0] == "run")
    assert "-e" not in run_call

    calls.clear()
    backends.start(
        backends.build_spec("A", "run-2"),
        RunManifest("run-2", "A", path=tmp_path / "m2.json"),
        credentials={"access_key_id": "AKIAPOCUSTOM00000000", "secret_access_key": "local-only"},
    )
    run_call = next(call for call in calls if call[0] == "run")
    assert run_call.count("-e") == 2


def test_docker_errors_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="AKIAIOSFODNN7EXAMPLE rejected"
        ),
    )
    with pytest.raises(RuntimeError) as exc:
        backends._docker(["ps"])
    assert "AKIAIOSFODNN7EXAMPLE" not in str(exc.value)
