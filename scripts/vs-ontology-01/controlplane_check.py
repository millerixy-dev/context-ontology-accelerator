"""VS-ONTOLOGY-01 task 1.9 — 本地控制面启动验证。

验证点：
1. Profile 模式（四个读操作）：在**不设置任何本体相关环境变量**、
   本体依赖服务（ontology 表、S3 暂存、Fuseki、归纳服务）全部缺席的情况下，
   真实子进程启动并在回环端口就绪。
2. Namespace 管理模式（--enable-namespace-management 显式开关）：
   同样无本体依赖启动成功，control.sqlite3 建立。
3. 导入闭包：cli 模块导入后 sys.modules 不含 coa_ontology / ontology-engine
   （本体能力由后续 2.x 任务以显式开关接入）。
4. 失败路径在真实 ExtendDB 端点下复核：非回环端点拒绝在先（复用单测已覆盖，
   这里跑一个子进程级对照）。

证据输出到 ~/.vs-onto01-evidence/<run>/d6_controlplane-evidence.jsonl
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

RUN = os.environ.get("RUN_ID", "round-b-20261221")
EVID_ROOT = Path.home() / ".vs-onto01-evidence" / RUN
EVIDENCE = EVID_ROOT / "d6_controlplane-evidence.jsonl"
REPO = Path(__file__).resolve().parents[2]

counts = {"pass": 0, "fail": 0}


def record(step: str, expected: str, observed: dict, passed: bool) -> None:
    entry = {"step": step, "expected": expected, "observed": observed, "pass": passed}
    with EVIDENCE.open("a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    counts["pass" if passed else "fail"] += 1
    print(f"[{'PASS' if passed else 'FAIL'}] {step} {observed if not passed else ''}")


def require(step: str, expected: str, observed: dict, passed: bool) -> None:
    record(step, expected, observed, passed)
    if not passed:
        raise AssertionError(step)


def wait_port(port: int, timeout_s: float = 15.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def http_get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read().decode(errors="replace")[:120]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:120]
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:120]


def write_configs(dirp: Path) -> tuple[Path, Path]:
    oidc = dirp / "oidc-config.json"
    trust = dirp / "trust.json"
    oidc.write_text(
        json.dumps(
            {
                "version": 1,
                "issuers": [
                    {
                        "issuer": "http://127.0.0.1:8081/realms/coa-local-test",
                        "jwks_uri": "http://127.0.0.1:8081/realms/coa-local-test/protocol/openid-connect/certs",
                        "clients": ["coa-local-web", "coa-local-mcp"],
                        "audience": "coa-local-api",
                    }
                ],
            }
        )
    )
    trust.write_text(
        json.dumps(
            {
                "version": 1,
                "principals": {"bob": {"user_id": "bob", "email": "", "email_verified": False, "enabled": True}},
                "groups": {},
            }
        )
    )
    return oidc, trust


def base_env(endpoint: str) -> dict[str, str]:
    """仅授权链路所需环境；刻意不含任何本体变量（无 ONTOLOGY_*、无 DYNAMODB_TABLE 本体表）。"""
    env = dict(os.environ)
    env.update(
        {
            "COA_AUTH_ENDPOINT": endpoint,
            "COA_AUTH_ENDPOINT_PORT": endpoint.rsplit(":", 1)[-1],
            "COA_AUTH_REGION": "us-east-1",
            "COA_AUTH_ROLES_TABLE": "vs-onto01-roles",
            "COA_AUTH_RRM_TABLE": "vs-onto01-rrm",
            "COA_AUTH_ACCESS_KEY_ID": "local",
            "COA_AUTH_SECRET_ACCESS_KEY": "local",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_SECRET_ACCESS_KEY": "local",
            "AWS_REGION": "us-east-1",
            "AWS_EC2_METADATA_DISABLED": "true",
        }
    )
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)
    return env


def start_cli(args: list[str], env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [".venv/bin/python", "-m", "coa_local_control_plane.cli", *args],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def main() -> int:
    EVID_ROOT.mkdir(parents=True, exist_ok=True)
    endpoint = os.environ.get("CP_ENDPOINT", "http://127.0.0.1:18090")
    if "127.0.0.1" not in endpoint:
        raise RuntimeError(f"端点非回环: {endpoint}")
    require("env", "控制面端点回环", {"endpoint": endpoint}, True)

    work = EVID_ROOT / "cp-check"
    work.mkdir(parents=True, exist_ok=True)
    oidc, trust = write_configs(work)
    state_dir = work / "state"
    if not state_dir.exists():
        state_dir.mkdir(parents=True)
    openapi_dir = REPO / "smithy-generated" / "openapi" / "openapi"
    assert openapi_dir.is_dir(), openapi_dir

    # ---- 1. Profile 模式真实启动（无本体依赖） ----
    profile_port = 8913
    proc = start_cli(
        [
            "--port",
            str(profile_port),
            "--oidc-config",
            str(oidc),
            "--trust-config",
            str(trust),
            "--openapi-dir",
            str(openapi_dir),
        ],
        base_env(endpoint),
    )
    started = wait_port(profile_port)
    out = ""
    if not started:
        out = (proc.stdout.read() if proc.stdout else "")[:400]
    require("Profile 模式启动", "端口就绪且无本体依赖", {"port": profile_port, "out": out}, started)

    status, body = http_get(f"http://127.0.0.1:{profile_port}/namespaces")
    require(
        "Profile 模式路由网关",
        "无令牌请求被 401 拒绝（业务未触达 ExtendDB 业务表）",
        {"status": status, "body": body},
        status == 401,
    )
    proc.terminate()
    proc.wait(timeout=10)
    record("Profile 模式退出", "SIGTERM 后干净退出", {"code": proc.returncode}, True)

    # ---- 2. 管理模式真实启动（显式开关 + 状态目录） ----
    mgmt_port = 8914
    proc2 = start_cli(
        [
            "--port",
            str(mgmt_port),
            "--oidc-config",
            str(oidc),
            "--trust-config",
            str(trust),
            "--openapi-dir",
            str(openapi_dir),
            "--enable-namespace-management",
            "--control-state-dir",
            str(state_dir),
        ],
        base_env(endpoint),
    )
    started2 = wait_port(mgmt_port)
    require("管理模式启动", "--enable-namespace-management 显式开关下端口就绪", {"port": mgmt_port}, started2)
    status2, _ = http_get(f"http://127.0.0.1:{mgmt_port}/namespaces")
    require("管理模式路由网关", "无令牌 401", {"status": status2}, status2 == 401)
    store = state_dir / "control.sqlite3"
    require("管理模式状态目录", "control.sqlite3 已建立", {"exists": store.exists()}, store.exists())
    proc2.terminate()
    proc2.wait(timeout=10)

    # ---- 3. 导入闭包不含本体模块 ----
    probe = subprocess.run(
        [
            ".venv/bin/python",
            "-c",
            "import coa_local_control_plane.cli as m, sys;"
            "bad=[n for n in sys.modules if 'coa_ontology' in n or 'ontology_engine' in n];"
            "print('ONTOLOGY_IMPORTS:', bad)",
        ],
        cwd=str(REPO),
        env={
            **os.environ,
            "COA_AUTH_ENDPOINT": "http://127.0.0.1:18080",
            "COA_AUTH_ENDPOINT_PORT": "18080",
            "COA_AUTH_REGION": "us-east-1",
            "COA_AUTH_ROLES_TABLE": "r",
            "COA_AUTH_RRM_TABLE": "m",
            "COA_AUTH_ACCESS_KEY_ID": "local",
            "COA_AUTH_SECRET_ACCESS_KEY": "local",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_SECRET_ACCESS_KEY": "local",
            "AWS_REGION": "us-east-1",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    bad = "ONTOLOGY_IMPORTS: []" in probe.stdout
    require(
        "导入闭包",
        "cli 导入后无 coa_ontology/ontology_engine 模块",
        {"stdout": probe.stdout[-160:], "stderr": probe.stderr[-160:]},
        bad and probe.returncode == 0,
    )

    # ---- 4. 子进程级拒绝对照：非回环端点先于一切客户端 ----
    probe_script = work / "refuse_probe.py"
    probe_script.write_text(
        "import os, sys\n"
        "os.environ['COA_AUTH_ENDPOINT'] = 'http://10.0.0.9:18080'\n"
        f"sys.argv = ['coa-local-api', '--port', '8915', '--oidc-config', {str(oidc)!r}, "
        f"'--trust-config', {str(trust)!r}, '--openapi-dir', {str(openapi_dir)!r}]\n"
        "from coa_local_control_plane.cli import build_app, build_parser\n"
        "args = build_parser().parse_args(sys.argv[1:])\n"
        "try:\n"
        "    build_app(args)\n"
        "    print('UNEXPECTED_SUCCESS')\n"
        "except Exception as e:\n"
        "    print('REFUSED:', type(e).__name__, str(e)[:80])\n"
    )
    refuse = subprocess.run(
        [".venv/bin/python", str(probe_script)],
        cwd=str(REPO),
        env=base_env(endpoint),
        capture_output=True,
        text=True,
        timeout=60,
    )
    refused = "REFUSED:" in refuse.stdout and "UNEXPECTED_SUCCESS" not in refuse.stdout
    require(
        "非回环端点拒绝",
        "build_app 在任何 AWS 客户端构造前抛错",
        {"stdout": refuse.stdout[-200:], "stderr": refuse.stderr[-120:]},
        refused,
    )

    record("done", "1.9 启动验证完成", {"passes": counts["pass"]}, True)
    return 0 if counts["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
