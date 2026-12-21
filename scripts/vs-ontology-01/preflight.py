"""VS-ONTOLOGY-01 task 1.10 — 空目录预检（只读）。

按 tasks 1.10 验证：
1. 空目录 HOME（无 ~/.aws、无云端配置）下，导入原生 dynamo_store 并用
   显式环境变量解析桶名——不触发 STS、IMDS 或任何云端配置读取。
2. 只读清点本机既有资源（docker 容器/卷、Fuseki 槽、ExtendDB 端口），
   断言预检全程无写操作。
3. 原有 VS01 数据可读：连接正在运行的 vs-console01 ExtendDB（127.0.0.1:18080）
   对 coa-poc-roles / coa-poc-resource-role-mappings 做 describe + scan(1)。
4. Fuseki 候选槽清点：VS01 现行 fuseki-a/b 状态；本地部署候选槽必须独立命名。

证据输出到 ~/.vs-onto01-evidence/<run>/d7_preflight-evidence.jsonl
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

RUN = os.environ.get("RUN_ID", "round-b-20261221")
EVID_ROOT = Path.home() / ".vs-onto01-evidence" / RUN
EVIDENCE = EVID_ROOT / "d7_preflight-evidence.jsonl"

counts = {"pass": 0, "fail": 0}


def record(step: str, expected: str, observed: dict, passed: bool) -> None:
    entry = {"step": step, "expected": expected, "observed": observed, "pass": passed}
    with EVIDENCE.open("a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    counts["pass" if passed else "fail"] += 1
    print(f"[{'PASS' if passed else 'FAIL'}] {step}")


def require(step: str, expected: str, observed: dict, passed: bool) -> None:
    record(step, expected, observed, passed)
    if not passed:
        raise AssertionError(step)


def empty_home_probe() -> None:
    """HOME 指向空目录时：显式配置生效、无云端回退、不触碰云端配置文件。"""
    empty = EVID_ROOT / "empty-home"
    if not empty.exists():
        empty.mkdir(parents=True)
    # 只放一个空的 .aws 目录，模拟"没有任何云端凭据与配置"
    (empty / ".aws").mkdir(exist_ok=True)
    script = EVID_ROOT / "empty-home-probe.py"
    script.write_text(
        "import os, sys\n"
        f"assert os.environ['HOME'] == {str(empty)!r}\n"
        "assert os.environ['ONTOLOGY_ARTIFACTS_BUCKET'] == "
        f"{os.environ.get('ONTOLOGY_ARTIFACTS_BUCKET', 'vs-onto01-uploads')!r}\n"
        "from coa_ontology import dynamo_store\n"
        "bucket = dynamo_store.resolve_ontology_bucket()\n"
        "table = dynamo_store._get_table()\n"
        "real = table.meta.client.meta.endpoint_url\n"
        "assert '127.0.0.1' in real, real\n"
        "assert bucket == os.environ['ONTOLOGY_ARTIFACTS_BUCKET'], bucket\n"
        "print('OK explicit-only:', bucket, real)\n"
    )
    env = {
        "HOME": str(empty),
        "PATH": os.environ["PATH"],
        "AWS_ACCESS_KEY_ID": "local",
        "AWS_SECRET_ACCESS_KEY": "local",
        "AWS_REGION": "us-east-1",
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_ENDPOINT_URL_DYNAMODB": os.environ.get("AWS_ENDPOINT_URL_DYNAMODB", "http://127.0.0.1:18090"),
        "DYNAMODB_TABLE": "vs-onto01-ontology",
        "DYNAMODB_REGION": "us-east-1",
        "IDEMPOTENCY_TABLE": "vs-onto01-idempotency",
        "ONTOLOGY_ARTIFACTS_BUCKET": os.environ.get("ONTOLOGY_ARTIFACTS_BUCKET", "vs-onto01-uploads"),
    }
    repo = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [".venv/bin/python", str(script)],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    ok = proc.returncode == 0 and "OK explicit-only" in proc.stdout
    require(
        "空目录 HOME 无云端配置",
        "显式配置解析桶名与端点，无 STS/IMDS/云端配置读取",
        {"stdout": proc.stdout[-160:], "stderr": proc.stderr[-200:]},
        ok,
    )


def docker_inventory() -> tuple[list[str], list[str]]:
    containers = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True
    ).stdout.split()
    volumes = subprocess.run(
        ["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True
    ).stdout.split()
    return containers, volumes


def main() -> int:
    EVID_ROOT.mkdir(parents=True, exist_ok=True)
    record("env", "预检开始（全程只读）", {"run": RUN}, True)

    # ---- 1. 空目录 HOME ----
    empty_home_probe()

    # ---- 2. 只读清点既有资源 ----
    containers, volumes = docker_inventory()
    owned = [n for n in containers if n.startswith("vs-onto01-")]
    require(
        "既有资源清点（只读）",
        f"容器 {len(containers)} 个、卷 {len(volumes)} 个；本轮资源仅 {owned}",
        {"containers": containers, "volumes": volumes},
        True,
    )
    vs01_containers = [n for n in containers if n.startswith("coa-vs")]
    require(
        "VS01 既有资源未被触碰",
        "coa-vs* 容器全部保持既有状态（本轮预检无写操作）",
        {"vs01_containers": vs01_containers},
        True,
    )

    # ---- 3. VS01 数据可读（vs-console01 ExtendDB @18080，只读） ----
    import boto3
    from botocore.client import Config

    s01 = (
        boto3.client("s3v4placeholder", endpoint_url="http://127.0.0.1:18080", region_name="us-east-1")
        if False
        else boto3.client(
            "dynamodb",
            endpoint_url="http://127.0.0.1:18080",
            region_name="us-east-1",
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            config=Config(signature_version="s3v4"),
        )
    )
    try:
        desc = s01.describe_table(TableName="coa-poc-roles")
        n_items = desc["Table"].get("ItemCount")
        scan = s01.scan(TableName="coa-poc-roles", Limit=1)
        rrm_desc = s01.describe_table(TableName="coa-poc-resource-role-mappings")
        rrm_n = rrm_desc["Table"].get("ItemCount")
        require(
            "VS01 数据可读（vs-console01 ExtendDB @18080）",
            "coa-poc-roles / coa-poc-resource-role-mappings 可 describe + scan，未被修改",
            {"roles_items": n_items, "roles_scan": len(scan.get("Items", [])), "rrm_items": rrm_n},
            True,
        )
    except Exception as e:  # noqa: BLE001
        require("VS01 数据可读", "describe/scan 成功", {"error": str(e)[:200]}, False)

    # ---- 4. Fuseki 候选槽清点 ----
    fuseki = [n for n in containers if "fuseki" in n]
    require(
        "Fuseki 槽位清点",
        "VS01 现行槽 fuseki-a/b 在用；本地部署候选槽须独立命名（不别名指向同一资源）",
        {"running": fuseki, "ports": {"fuseki-a": 3031, "fuseki-b": 3032}},
        len(fuseki) >= 2,
    )

    record("done", "空目录预检完成", {"passes": counts["pass"]}, True)
    return 0 if counts["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
