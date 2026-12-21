"""VS-ONTOLOGY-01 task 1.8 — S3 兼容候选（SeaweedFS S3）隔离环境。

与 storage_env.py 同模式：
- 进程级隔离（weed server 单机模式），仅绑定回环端口。
- 专用凭据写进 s3.config：admin 用于建桶；upload-user 仅对 uploads 前缀读写。
- 持久数据目录 + restart 保留（支撑重启读回）。
- 固定候选版本：tag 4.58、tarball md5 d6a0d30786a6425c0cd1c6a30b57041c、
  二进制 sha256 见 BIN_SHA256（实施时实测记录）。

使用：run_s3.py up / down / restart / case（见 run_s3.py）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

RUN_ROOT = Path.home() / ".vs-onto01-evidence"
S3_PORT = 18333
MASTER_PORT = 19333
VOLUME_PORT = 18081
BINARY = Path("/tmp/seaweedfs-458/weed")
VERSION_TAG = "4.58"
VERSION_BUILD = "de24ffb097c85e6db7facb198439db38c8952b3a"
# 允许的 Web Origin（精确匹配，design 第 5 节：服务端固定允许的 Web Origin）
ALLOWED_ORIGIN = "http://127.0.0.1:15173"
BUCKET = "ontology-uploads-local"
ADMIN_AK = "onto01-admin"
ADMIN_SK = "onto01-admin-secret"
UPLOAD_AK = "onto01-upload"
UPLOAD_SK = "onto01-upload-secret"


def run_id_dir(run_id: str) -> Path:
    return RUN_ROOT / run_id


def spec(run_id: str) -> dict:
    d = run_id_dir(run_id)
    return {
        "dir": d,
        "data": d / "weed-data",
        "pid": d / "weed.pid",
        "log": d / "weed.log",
        "s3config": d / "s3.config",
        "endpoint": f"http://127.0.0.1:{S3_PORT}",
        "port": S3_PORT,
        "binary": str(BINARY),
    }


def _probe(port: int, timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.4)
    return False


def _write_s3config(path: Path) -> None:
    """专用凭据最小权限：admin 可建桶；uploader 仅本桶读写。

    4.58 proto 格式：Identity{name, credentials[{accessKey, secretKey}], actions[]}。
    """
    cfg = {
        "identities": [
            {
                "name": "admin",
                "credentials": [{"accessKey": ADMIN_AK, "secretKey": ADMIN_SK}],
                "actions": ["Admin", "Read", "Write", "List", "Tagging"],
            },
            {
                "name": "uploader",
                "credentials": [{"accessKey": UPLOAD_AK, "secretKey": UPLOAD_SK}],
                # Action:namespace 字符串（namespace 为桶或桶/前缀）
                "actions": [f"Read:{BUCKET}", f"Write:{BUCKET}"],
            },
        ]
    }
    path.write_text(json.dumps(cfg, indent=1))


def _cors_xml() -> str:
    return f"""<CORSConfiguration>
  <CORSRule>
    <AllowedOrigin>{ALLOWED_ORIGIN}</AllowedOrigin>
    <AllowedMethod>PUT</AllowedMethod>
    <AllowedMethod>GET</AllowedMethod>
    <AllowedHeader>if-none-match</AllowedHeader>
    <AllowedHeader>content-type</AllowedHeader>
    <ExposeHeader>ETag</ExposeHeader>
  </CORSRule>
</CORSConfiguration>"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def up(run_id: str) -> dict:
    s = spec(run_id)
    if not BINARY.exists():
        raise RuntimeError(f"候选二进制缺失: {BINARY}")
    if (s["pid"]).exists() and _pid_alive(int(s["pid"].read_text().strip())):
        raise RuntimeError("weed 进程已在运行，拒绝重复启动")
    if _probe(S3_PORT, timeout_s=1):
        raise RuntimeError(f"端口 {S3_PORT} 已被占用")
    s["dir"].mkdir(parents=True, exist_ok=True)
    s["data"].mkdir(parents=True, exist_ok=True)
    _write_s3config(s["s3config"])
    cmd = [
        str(BINARY),
        "server",
        "-dir",
        str(s["data"]),
        "-ip.bind",
        "127.0.0.1",
        "-ip",
        "127.0.0.1",
        "-ip",
        "127.0.0.1",
        "-master.port",
        str(MASTER_PORT),
        "-volume.port",
        str(VOLUME_PORT),
        "-volume.max",
        "8",
        "-master.volumeSizeLimitMB",
        "1024",
        "-s3",
        "-s3.allowedOrigins",
        ALLOWED_ORIGIN,
        "-s3.port",
        str(S3_PORT),
        "-s3.config",
        str(s["s3config"]),
        "-s3.port.https",
        "0",
    ]
    log = s["log"].open("ab")
    proc = subprocess.Popen(
        cmd,
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=str(s["dir"]),
        start_new_session=True,
    )
    s["pid"].write_text(str(proc.pid))
    if not _probe(S3_PORT):
        raise RuntimeError("S3 端口未就绪（见 weed.log）")
    bin_sha = _sha256(BINARY)
    env = {
        "endpoint": s["endpoint"],
        "port": S3_PORT,
        "bucket": BUCKET,
        "allowed_origin": ALLOWED_ORIGIN,
        "admin_access_key": ADMIN_AK,
        "upload_access_key": UPLOAD_AK,
        "upload_secret": UPLOAD_SK,
        "candidate": f"seaweedfs/{VERSION_TAG} build {VERSION_BUILD}",
        "binary_sha256": bin_sha,
        "pid": proc.pid,
        "data_dir": str(s["data"]),
    }
    (run_id_dir(run_id) / "s3-env.json").write_text(json.dumps(env, indent=1))
    return env


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _running_pid(s: dict) -> int | None:
    if not s["pid"].exists():
        return None
    pid = int(s["pid"].read_text().strip())
    return pid if _pid_alive(pid) else None


def down(run_id: str) -> None:
    s = spec(run_id)
    pid = _running_pid(s)
    if pid is not None:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        for _ in range(30):
            if not _pid_alive(pid):
                break
            time.sleep(0.3)
        if _pid_alive(pid):
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    s["pid"].unlink(missing_ok=True)
    if s["data"].exists():
        shutil.rmtree(s["data"])


def restart(run_id: str) -> dict:
    """只重启进程、保留数据目录（支撑重启读回）。

    weed 优雅退出可能超过数秒，必须等到端口真正释放再启动新进程。
    """
    s = spec(run_id)
    pid = _running_pid(s)
    if pid is not None:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        for _ in range(100):
            if not _pid_alive(pid) and not _probe(S3_PORT, timeout_s=0.5):
                break
            time.sleep(0.3)
        if _pid_alive(pid) or _probe(S3_PORT, timeout_s=0.5):
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            for _ in range(50):
                if not _probe(S3_PORT, timeout_s=0.5):
                    break
                time.sleep(0.3)
    s["pid"].unlink(missing_ok=True)
    if not s["data"].exists():
        raise RuntimeError("数据目录不存在，无法 restart（请 up）")
    cmd = [
        str(BINARY),
        "server",
        "-dir",
        str(s["data"]),
        "-ip.bind",
        "127.0.0.1",
        "-ip",
        "127.0.0.1",
        "-ip",
        "127.0.0.1",
        "-master.port",
        str(MASTER_PORT),
        "-volume.port",
        str(VOLUME_PORT),
        "-volume.max",
        "8",
        "-master.volumeSizeLimitMB",
        "1024",
        "-s3",
        "-s3.allowedOrigins",
        ALLOWED_ORIGIN,
        "-s3.port",
        str(S3_PORT),
        "-s3.config",
        str(s["s3config"]),
        "-s3.port.https",
        "0",
    ]
    log = s["log"].open("ab")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(s["dir"]), start_new_session=True)
    s["pid"].write_text(str(proc.pid))
    if not _probe(S3_PORT):
        raise RuntimeError("重启后 S3 端口未就绪")
    return {"pid": proc.pid, "data_dir": str(s["data"])}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    rid = sys.argv[2]
    if action == "up":
        print(json.dumps(up(rid), indent=1))
    elif action == "down":
        down(rid)
        print("down ok")
    elif action == "restart":
        print(json.dumps(restart(rid), indent=1))
    else:
        s = spec(rid)
        print("running" if _running_pid(s) else "stopped", s["endpoint"])
