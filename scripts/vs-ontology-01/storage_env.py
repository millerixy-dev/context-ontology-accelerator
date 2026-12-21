"""VS-ONTOLOGY-01 ExtendDB 存储验证环境管理。

参照 ``scripts/vs-poc-01/poc_driver/backends.py`` 的隔离模式：
每轮独立容器与命名卷、端口只发布到 127.0.0.1、只清理本轮登记的资源。
镜像摘要与凭据固定，禁止复用或删除已有资源。
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

# 固定镜像摘要（docker images 实测，与 VS-POC-01 A 轮同源）。
IMAGE = "extenddb/extenddb-dev@sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074"
IMAGE_DIGEST = IMAGE.split("@", 1)[1]

PORT = 18090
DATA_PATH = "/var/lib/extenddb"

# extenddb-dev 启动即内置 AWS 文档示例凭据（见 vs-poc-01 README）。
EXAMPLE_ACCESS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
EXAMPLE_SECRET_ACCESS_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

REGION = "us-east-1"
ONTOLOGY_TABLE = "vs-onto01-ontology"
IDEMPOTENCY_TABLE = "vs-onto01-idempotency"

CONTAINER = "vs-onto01-extenddb"
VOLUME = "vs-onto01-extenddb-data"


@dataclass(frozen=True)
class EnvSpec:
    endpoint_url: str
    container: str
    volume: str
    image: str


def spec(run_id: str = "default") -> EnvSpec:
    suffix = run_id.replace("_", "-").replace(".", "-")
    return EnvSpec(
        endpoint_url=f"http://127.0.0.1:{PORT}",
        container=f"vs-onto01-extenddb-{suffix}",
        volume=f"vs-onto01-extenddb-{suffix}-data",
        image=IMAGE,
    )


def _docker(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def existing_resources() -> tuple[set[str], set[str]]:
    containers = _docker(["ps", "-a", "--format", "{{.Names}}"], check=False).stdout.split()
    volumes = _docker(["volume", "ls", "--format", "{{.Name}}"], check=False).stdout.split()
    return set(containers), set(volumes)


class Manifest:
    """本轮创建的资源清单；down 只删除清单内的资源。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: list[dict[str, str]] = []
        if path.exists():
            self.entries = json.loads(path.read_text())
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, kind: str, name: str) -> None:
        self.entries.append({"kind": kind, "name": name})
        self.path.write_text(json.dumps(self.entries, indent=2))

    def owns(self, kind: str, name: str) -> bool:
        return any(e["kind"] == kind and e["name"] == name for e in self.entries)


def _probe(endpoint_url: str, *, connect_timeout: float = 1.0, read_timeout: float = 2.0) -> str:
    """最小 ListTables 请求确认就绪；返回 accepted / rejected / error。

    TCP 开放不代表 JVM 已能处理请求，必须以真实请求判定。
    """
    import os

    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)
    import boto3  # noqa: PLC0415  探测需在代理清理后导入

    client = boto3.client(
        "dynamodb",
        endpoint_url=endpoint_url,
        region_name=REGION,
        aws_access_key_id=EXAMPLE_ACCESS_KEY_ID,
        aws_secret_access_key=EXAMPLE_SECRET_ACCESS_KEY,
        config=None,
    )
    client.meta.config.connect_timeout = connect_timeout
    client.meta.config.read_timeout = read_timeout
    client.meta.config.retries = {"total_max_attempts": 1}
    try:
        client.list_tables()
    except Exception as exc:  # noqa: BLE001
        return f"error: {type(exc).__name__}: {exc}"
    return "accepted"


def wait_healthy(spec_: EnvSpec, *, timeout_s: float = 90.0, interval_s: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        running = _docker(["inspect", "--format", "{{.State.Running}}", spec_.container], check=False).stdout.strip()
        if running != "true":
            return False
        outcome = _probe(spec_.endpoint_url)
        if outcome == "accepted":
            return True
        time.sleep(interval_s)
    return False


def start(manifest: Manifest, run_id: str) -> EnvSpec:
    """创建本轮容器与卷；每步立即登记。已有同名资源时拒绝启动。"""
    s = spec(run_id)
    containers, volumes = existing_resources()
    if s.container in containers:
        raise RuntimeError(f"容器已存在，拒绝复用: {s.container}（先 down 或换 RUN_ID）")
    if s.volume in volumes:
        raise RuntimeError(f"数据卷已存在，拒绝复用: {s.volume}（先 down 或换 RUN_ID）")

    _docker(["volume", "create", "--name", s.volume])
    manifest.add("volume", s.volume)

    _docker(
        [
            "run",
            "-d",
            "--name",
            s.container,
            "-p",
            # extenddb-dev 固定监听容器内 18080；宿主侧用独立端口避免与常驻服务冲突。
            f"127.0.0.1:{PORT}:18080",
            "-v",
            f"{s.volume}:{DATA_PATH}",
            s.image,
        ]
    )
    manifest.add("container", s.container)

    if not wait_healthy(s):
        raise RuntimeError(f"ExtendDB 未就绪: {s.container}")
    _ = run_id
    return s


def restart_container(manifest: Manifest, run_id: str) -> EnvSpec:
    """只重建容器、保留卷；用于验证重启后数据读回。"""
    s = spec(run_id)
    if not manifest.owns("container", s.container):
        raise RuntimeError(f"拒绝重启非本轮容器: {s.container}")
    containers, _ = existing_resources()
    if s.container in containers:
        _docker(["rm", "-f", s.container])
    _docker(
        [
            "run",
            "-d",
            "--name",
            s.container,
            "-p",
            f"127.0.0.1:{PORT}:18080",
            "-v",
            f"{s.volume}:{DATA_PATH}",
            s.image,
        ]
    )
    if not wait_healthy(s):
        raise RuntimeError("重启后 ExtendDB 未就绪")
    return s


def down(manifest: Manifest) -> None:
    """只删除本轮清单登记的容器与卷。"""
    containers, volumes = existing_resources()
    for entry in manifest.entries:
        if entry["kind"] == "container" and entry["name"] in containers:
            _docker(["rm", "-f", entry["name"]])
        if entry["kind"] == "volume" and entry["name"] in volumes:
            _docker(["volume", "rm", entry["name"]])


def ensure_tables(endpoint_url: str) -> dict[str, str]:
    """创建本体表（PK/SK）与幂等表（PK-only），返回表名 -> 建表动作。"""
    import os

    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)
    import boto3  # noqa: PLC0415

    client = boto3.client(
        "dynamodb",
        endpoint_url=endpoint_url,
        region_name=REGION,
        aws_access_key_id=EXAMPLE_ACCESS_KEY_ID,
        aws_secret_access_key=EXAMPLE_SECRET_ACCESS_KEY,
    )
    client.meta.config.retries = {"total_max_attempts": 2}
    results: dict[str, str] = {}

    definitions = [
        (
            ONTOLOGY_TABLE,
            [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            [{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        ),
        (
            IDEMPOTENCY_TABLE,
            [{"AttributeName": "PK", "AttributeType": "S"}],
            [{"AttributeName": "PK", "KeyType": "HASH"}],
        ),
    ]
    existing = set(client.list_tables().get("TableNames", []))
    for name, attrs, keys in definitions:
        if name in existing:
            results[name] = "exists"
            continue
        client.create_table(
            TableName=name,
            AttributeDefinitions=attrs,
            KeySchema=keys,
            BillingMode="PAY_PER_REQUEST",
        )
        results[name] = "created"
    # 等待两张表 ACTIVE。
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        names = set(client.list_tables().get("TableNames", []))
        if all(d[0] in names for d in definitions):
            statuses = [client.describe_table(TableName=d[0])["Table"]["TableStatus"] for d in definitions]
            if all(st == "ACTIVE" for st in statuses):
                return results
        time.sleep(0.5)
    raise RuntimeError("表未在时限内进入 ACTIVE")
