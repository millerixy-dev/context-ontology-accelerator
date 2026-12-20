# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""后端容器生命周期：只创建和清理本轮登记的资源。

凭据通过 docker 的 ``-e NAME`` 从进程环境传入，不进入命令行、日志或证据文件。
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .environment import BACKENDS, BackendEndpoint
from .evidence import RunManifest, redact

# 2026-12-20 固定摘要；按平台选择 linux/arm64 清单，避免 latest 漂移。
IMAGE_DIGESTS = {
    "A": {
        "index": "sha256:b54de2f2fe4eb267a047ab6fa3c5ef440fefb44153e4ed723118379c1081f62d",
        "arm64": "sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074",
        "amd64": "sha256:6090ecdcdd8fe787607ee635585215e432a9945af84e891530cc16495d2acbdd",
    },
    "B": {
        "index": "sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86",
        "arm64": "sha256:446231fef0b932e294c58f308f83ba8a582eb87837c3d4a45b25a7994c623c93",
        "amd64": "sha256:bc216b4351fab2299ed73511118405721ecc6e26d9a231344b08dc3e8bdddcaf",
    },
}
IMAGE_REPOS = {"A": "extenddb/extenddb-dev", "B": "amazon/dynamodb-local"}

DATA_PATH = {"A": "/var/lib/extenddb", "B": "/home/dynamodblocal/data"}
CREDENTIAL_ENV = ("EXTENDDB_DEV_ACCESS_KEY_ID", "EXTENDDB_DEV_SECRET_ACCESS_KEY")
# extenddb-dev 每次启动已内置 AWS 文档示例凭据；同名 AKIA 作为自定义凭据传入会被拒绝。
EXAMPLE_ACCESS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"


@dataclass(frozen=True)
class BackendSpec:
    """当轮后端规格。"""

    alias: str
    endpoint: BackendEndpoint
    image: str
    container: str
    volume: str

    @property
    def manifest_path(self) -> Path:
        return Path(f"vs-poc01-{self.alias}-{self.container}.json")


def _docker(
    args: list[str], *, env: dict[str, str] | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """执行 docker 命令；失败信息统一脱敏。"""
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if check and result.returncode != 0:
        message = redact(result.stderr.strip() or result.stdout.strip())
        raise RuntimeError(f"docker {args[0]} 失败: {message}")
    return result


def pinned_image(alias: str, *, arch: str | None = None) -> str:
    """返回按平台固定的镜像引用。"""
    arch = arch or os.uname().machine
    key = "arm64" if arch in {"arm64", "aarch64"} else "amd64"
    return f"{IMAGE_REPOS[alias]}@{IMAGE_DIGESTS[alias][key]}"


def existing_resources() -> tuple[set[str], set[str]]:
    """记录当前已有容器与卷，用于验证清理不越界。"""
    containers = _docker(
        ["ps", "-a", "--format", "{{.Names}}"],
        check=False,
    ).stdout.splitlines()
    volumes = _docker(["volume", "ls", "--format", "{{.Name}}"], check=False).stdout.splitlines()
    return set(containers), set(volumes)


def build_spec(alias: str, run_id: str) -> BackendSpec:
    """构造本轮唯一的容器与卷名。"""
    if alias not in BACKENDS:
        raise ValueError(f"未知后端别名: {alias}")
    suffix = run_id.lower().replace("_", "-")
    return BackendSpec(
        alias=alias,
        endpoint=BACKENDS[alias],
        image=pinned_image(alias),
        container=f"vs-poc01-{alias.lower()}-{suffix}",
        volume=f"vs-poc01-{alias.lower()}-{suffix}-data",
    )


def _assert_free(spec: BackendSpec) -> None:
    """容器或卷已存在时拒绝，绝不复用或删除已有资源。"""
    containers, volumes = existing_resources()
    if spec.container in containers:
        raise RuntimeError(f"容器已存在，拒绝复用或删除: {spec.container}")
    if spec.volume in volumes:
        raise RuntimeError(f"数据卷已存在，拒绝复用或删除: {spec.volume}")


def start(spec: BackendSpec, manifest: RunManifest, *, credentials: dict[str, str] | None = None) -> BackendSpec:
    """创建本轮容器和卷；每一步立即登记，异常时只清理已登记资源。"""
    _assert_free(spec)
    _docker(["volume", "create", "--name", spec.volume])
    manifest.add("volume", spec.volume)

    if spec.alias == "B":
        # 镜像以 uid 1000 运行，命名卷默认属 root；先修正属主再启动。
        target = DATA_PATH[spec.alias]
        _docker(
            [
                "run",
                "--rm",
                "--user",
                "root",
                "-v",
                f"{spec.volume}:{target}",
                "--entrypoint",
                "sh",
                spec.image,
                "-c",
                f"chown 1000:1000 {target}",
            ]
        )

    _run_container(spec, credentials=credentials)
    manifest.add("container", spec.container)
    if not wait_healthy(spec, credentials=credentials):
        raise RuntimeError(f"后端未就绪: {spec.container}")
    return spec


def _run_container(spec: BackendSpec, *, credentials: dict[str, str] | None = None) -> None:
    """复用本轮卷启动容器；凭据只进入子进程环境。"""
    args = [
        "run",
        "-d",
        "--name",
        spec.container,
        "-p",
        f"127.0.0.1:{spec.endpoint.port}:{spec.endpoint.port}",
        "-v",
        f"{spec.volume}:{DATA_PATH[spec.alias]}",
    ]
    access_key = (credentials or {}).get("access_key_id", "")
    use_builtin = spec.alias == "A" and access_key == EXAMPLE_ACCESS_KEY_ID
    if spec.alias == "A":
        if not use_builtin:
            for name in CREDENTIAL_ENV:
                args.extend(["-e", name])
    else:
        args.extend(["-e", "AWS_ACCESS_KEY_ID", "-e", "AWS_SECRET_ACCESS_KEY"])
    args.append(spec.image)
    if spec.alias == "B":
        args.extend(["-jar", "DynamoDBLocal.jar", "-sharedDb", "-dbPath", DATA_PATH[spec.alias]])

    env = dict(os.environ)
    if spec.alias == "A":
        if not use_builtin:
            env["EXTENDDB_DEV_ACCESS_KEY_ID"] = access_key
            env["EXTENDDB_DEV_SECRET_ACCESS_KEY"] = (credentials or {}).get("secret_access_key", "")
    else:
        env["AWS_ACCESS_KEY_ID"] = access_key
        env["AWS_SECRET_ACCESS_KEY"] = (credentials or {}).get("secret_access_key", "")
    _docker(args, env=env)


def restart(spec: BackendSpec, manifest: RunManifest, *, credentials: dict[str, str] | None = None) -> None:
    """只重建本轮容器，保留本轮卷；用于验证重启后数据读回。"""
    if not manifest.owns("container", spec.container):
        raise RuntimeError(f"拒绝重启非本轮容器: {spec.container}")
    containers, _ = existing_resources()
    if spec.container in containers:
        _docker(["rm", "-f", spec.container])
    _run_container(spec, credentials=credentials)
    if not wait_healthy(spec, credentials=credentials):
        raise RuntimeError(f"重启后后端未就绪: {spec.container}")


def wait_healthy(
    spec: BackendSpec,
    *,
    credentials: dict[str, str] | None = None,
    timeout_s: float = 60.0,
    interval_s: float = 0.5,
) -> bool:
    """用最小 DynamoDB 请求确认就绪；TCP 开放并不代表 JVM 已能处理请求。"""
    import time

    from .signature import probe

    deadline = time.monotonic() + timeout_s
    credentials = credentials or {}
    while time.monotonic() < deadline:
        running = _docker(
            ["inspect", "--format", "{{.State.Running}}", spec.container],
            check=False,
        ).stdout.strip()
        if running != "true":
            return False
        result = probe(
            endpoint_url=spec.endpoint.url,
            region="us-east-1",
            access_key_id=credentials.get("access_key_id", ""),
            secret_access_key=credentials.get("secret_access_key", ""),
            connect_timeout=1,
            read_timeout=2,
        )
        if result["outcome"] == "accepted":
            return True
        time.sleep(interval_s)
    return False


def stop(spec: BackendSpec, manifest: RunManifest) -> None:
    """只删除本轮登记的容器与卷；其他资源保持原状。"""
    containers, volumes = existing_resources()
    if manifest.owns("container", spec.container) and spec.container in containers:
        _docker(["rm", "-f", spec.container])
    if manifest.owns("volume", spec.volume) and spec.volume in volumes:
        _docker(["volume", "rm", spec.volume])


def assert_existing_unchanged(before: tuple[set[str], set[str]]) -> None:
    """清理后核对已有资源未被删除。"""
    containers, volumes = existing_resources()
    missing_containers = before[0] - containers
    missing_volumes = before[1] - volumes
    if missing_containers or missing_volumes:
        raise RuntimeError(
            f"已有资源被意外删除: containers={sorted(missing_containers)} volumes={sorted(missing_volumes)}"
        )
