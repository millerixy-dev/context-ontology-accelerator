"""VS-ONTOLOGY-01 存储验证驱动入口。

用法（repo venv，每轮新进程）::

    .venv/bin/python scripts/vs-ontology-01/run_storage.py up --run-id round-a
    .venv/bin/python scripts/vs-ontology-01/run_storage.py verify-net --run-id round-a
    .venv/bin/python scripts/vs-ontology-01/run_storage.py restart --run-id round-a
    .venv/bin/python scripts/vs-ontology-01/run_storage.py down --run-id round-a

证据目录：``~workspace/.vs-onto01-evidence/<RUN_ID>/``。
凭据使用 extenddb-dev 内置的 AWS 文档示例凭据，不写代码、清单或日志之外的任何位置。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import storage_env as env  # noqa: E402

EVIDENCE_ROOT = Path("/Users/liji/workspace/.vs-onto01-evidence")

# case 进程在导入任何原生模块前需要的环境（design 第 1 节隔离环境）。
CASE_ENV_VARS = {
    "AWS_ENDPOINT_URL_DYNAMODB": env.spec().endpoint_url,
    "DYNAMODB_TABLE": env.ONTOLOGY_TABLE,
    "DYNAMODB_REGION": env.REGION,
    "IDEMPOTENCY_TABLE": env.IDEMPOTENCY_TABLE,
    # 合成对象引用：存储验证不依赖真实桶内容，但必须设置以避免 STS 查询
    # （dynamo_store._artifact_bucket 未配置时会调用 get_caller_identity）。
    "ONTOLOGY_ARTIFACTS_BUCKET": "vs-onto01-artifacts",
    "AWS_ACCESS_KEY_ID": env.EXAMPLE_ACCESS_KEY_ID,
    "AWS_SECRET_ACCESS_KEY": env.EXAMPLE_SECRET_ACCESS_KEY,
    "AWS_EC2_METADATA_DISABLED": "true",
    "NO_PROXY": "127.0.0.1,localhost",
}


def manifest_path(run_id: str) -> Path:
    return EVIDENCE_ROOT / run_id / "manifest-extenddb.json"


def cmd_up(run_id: str) -> int:
    m = env.Manifest(manifest_path(run_id))
    s = env.start(m, run_id)
    tables = env.ensure_tables(s.endpoint_url)
    record = {
        "run_id": run_id,
        "endpoint": s.endpoint_url,
        "image_digest": env.IMAGE_DIGEST,
        "region": env.REGION,
        "container": s.container,
        "volume": s.volume,
        "tables": tables,
    }
    out = manifest_path(run_id).parent / "env-up.json"
    out.write_text(json.dumps(record, indent=2))
    print(json.dumps(record, indent=2))
    return 0


def cmd_down(run_id: str) -> int:
    m = env.Manifest(manifest_path(run_id))
    env.down(m)
    print(f"cleaned {manifest_path(run_id)}")
    return 0


def cmd_restart(run_id: str) -> int:
    m = env.Manifest(manifest_path(run_id))
    s = env.restart_container(m, run_id)
    print(f"restarted container, volume kept: {s.volume}")
    return 0


def cmd_case(run_id: str, case: str, phase: str | None = None) -> int:
    """在设置了隔离环境的新进程中运行 D1-D4 用例。"""
    manifest = manifest_path(run_id)
    if not manifest.exists():
        print(f"环境未启动，先执行 up（缺少 {manifest}）", file=sys.stderr)
        return 2
    case_path = Path(__file__).parent / "cases" / f"{case}.py"
    if not case_path.exists():
        print(f"未知用例: {case}", file=sys.stderr)
        return 2
    child_env = dict(os.environ)
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        child_env.pop(var, None)
    child_env.update(CASE_ENV_VARS)
    child_env["VS_ONTO01_RUN_ID"] = run_id
    child_env["VS_ONTO01_EVIDENCE"] = str(manifest_path(run_id).parent)
    out_dir = manifest_path(run_id).parent
    suffix = f"-{phase}" if phase else ""
    out_path = out_dir / f"{case}{suffix}-evidence.jsonl"
    extra = [f"--phase={phase}"] if phase else []
    with out_path.open("wb") as out:
        proc = subprocess.run(
            [sys.executable, str(case_path), *extra],
            env=child_env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    print(f"evidence: {out_path} (exit={proc.returncode})")
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("up", "down", "restart"):
        p = sub.add_parser(name)
        p.add_argument("--run-id", required=True)
    case_parser = sub.add_parser("case")
    case_parser.add_argument("name", choices=["d1_registry", "d2_ingest_job", "d3_idempotency", "d4_combined"])
    case_parser.add_argument("--run-id", required=True)
    case_parser.add_argument("--phase", default=None)
    args = parser.parse_args()
    if args.cmd == "up":
        return cmd_up(args.run_id)
    if args.cmd == "down":
        return cmd_down(args.run_id)
    if args.cmd == "restart":
        return cmd_restart(args.run_id)
    return cmd_case(args.run_id, args.name, args.phase)


if __name__ == "__main__":
    raise SystemExit(main())
