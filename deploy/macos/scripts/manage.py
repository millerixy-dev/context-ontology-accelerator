#!/usr/bin/env python3
"""Manage foreground application commands and Docker dependencies on one Mac."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve()
DEFAULT_CONFIG = REPO / "deploy/macos/config.local.toml"
LEGACY = REPO / "scripts/vs-onto-engine-local.sh"


class DevError(RuntimeError):
    """An actionable configuration or lifecycle failure."""


def private_json(path: Path, value: Any) -> None:
    """Publish one complete state record without widening file permissions."""
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream)
    temp.replace(path)


def listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def process_info(pid: int) -> tuple[str, str]:
    def field(name: str) -> str:
        return subprocess.run(
            ["ps", "-p", str(pid), "-o", name], capture_output=True, text=True, check=False
        ).stdout.strip()

    return field("lstart="), field("command=")


def owned(record: dict[str, Any]) -> bool:
    """PID reuse or an unrelated listener never authorizes a signal."""
    pid = record.get("pid", 0)
    if not isinstance(pid, int) or pid <= 1 or not re.fullmatch(r"[a-f0-9]{32}", record.get("token", "")):
        return False
    try:
        if os.getpgid(pid) != pid:
            return False
        started, command = process_info(pid)
        return (
            started == record.get("started")
            and str(SCRIPT) in command
            and "_serve" in command
            and record.get("token", "missing-token") in command
        )
    except ProcessLookupError:
        return False


class Manager:
    def __init__(self, config: Path) -> None:
        self.config = config.resolve()
        if not self.config.is_file():
            raise DevError("缺少私有配置；先执行 deploy/macos/dev.sh init")
        with self.config.open("rb") as stream:
            self.raw = tomllib.load(stream)
        repo_id = hashlib.sha256(str(REPO).encode()).hexdigest()[:12]
        default_state = str(Path.home() / ".local/state/coa-macos" / repo_id)
        state_path = self.raw.get("state_dir", default_state).replace("${HOME}", str(Path.home()))
        self.state_dir = Path(os.path.expanduser(state_path))
        if not self.state_dir.is_absolute():
            raise DevError("state_dir 必须是绝对路径")
        self.variables = {
            "REPO": str(REPO),
            "STATE": str(self.state_dir),
            "HOME": str(Path.home()),
            "PYTHON": str(REPO / ".venv/bin/python"),
        }
        self.raw = self.expand(self.raw)
        self.services = {k: v for k, v in self.raw.get("services", {}).items() if v.get("enabled", True)}
        self.infra = self.raw.get("infrastructure", {})
        if not all(re.fullmatch(r"[a-z][a-z0-9_-]*", name) for name in self.services):
            raise DevError("服务名只能包含小写字母、数字、连字符和下划线")

    def expand(self, value: Any) -> Any:
        if isinstance(value, str):
            for key, replacement in self.variables.items():
                value = value.replace("${" + key + "}", replacement)
            return os.path.expanduser(value)
        if isinstance(value, dict):
            return {key: self.expand(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.expand(item) for item in value]
        return value

    def setup_state(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.chmod(0o700)
        (self.state_dir / "logs").mkdir(exist_ok=True, mode=0o700)

    @contextlib.contextmanager
    def lock(self):
        self.setup_state()
        with (self.state_dir / "manager.lock").open("a") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DevError("另一个构建或启停命令正在运行") from None
            yield

    def state(self) -> dict[str, Any]:
        path = self.state_dir / "runtime.json"
        return json.loads(path.read_text()) if path.exists() else {"processes": {}, "containers": []}

    def save(self, state: dict[str, Any]) -> None:
        private_json(self.state_dir / "runtime.json", state)

    def environment(self, service: dict[str, Any] | None = None) -> dict[str, str]:
        env = {**os.environ, **self.raw.get("env", {}), **(service or {}).get("env", {})}
        if not all(isinstance(v, str) for v in env.values()):
            raise DevError("env 值必须是字符串")
        return env

    def command(self, service: dict[str, Any]) -> list[str]:
        command = service.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(v, str) for v in command):
            raise DevError("command 必须是非空字符串数组")
        env_files = [*self.raw.get("env_files", []), *service.get("env_files", [])]
        for path in env_files:
            if not Path(path).is_file():
                raise DevError("env_files 中的私有文件不存在；检查配置")
        if env_files:
            # Operator-owned shell env files; paths and command remain separate argv.
            command = [
                "bash",
                "-c",
                'set -e; set -a; count="$1"; shift; '
                'while [ "$count" -gt 0 ]; do source "$1"; shift; count=$((count - 1)); done; '
                'set +a; exec "$@"',
                "coa-macos-env",
                str(len(env_files)),
                *env_files,
                *command,
            ]
        return command

    def order(self) -> list[str]:
        result: list[str] = []
        visiting: set[str] = set()

        def visit(name: str) -> None:
            if name in result:
                return
            if name in visiting or name not in self.services:
                raise DevError("services 存在循环依赖或依赖了未启用的服务")
            visiting.add(name)
            for dependency in self.services[name].get("depends_on", []):
                visit(dependency)
            visiting.remove(name)
            result.append(name)

        for name in self.services:
            visit(name)
        return result

    def check(self, check_ports: bool = True) -> list[str]:
        errors: list[str] = []
        state = self.state()
        self.order()
        reserved: set[int] = set()
        for name, service in self.services.items():
            self.command(service)
            for path in service.get("required_files", []):
                if not Path(path).is_file():
                    errors.append(f"{name}: 缺少 required_files 中的配置文件")
            for port in service.get("ports", []):
                if not isinstance(port, int) or not 1 <= port <= 65535 or port in reserved:
                    raise DevError("服务端口无效或重复")
                reserved.add(port)
                if check_ports and listening(port) and not owned(state["processes"].get(name, {})):
                    errors.append(f"{name}: 端口 {port} 已由非本入口管理的进程占用")
        return errors

    def run(self, command: list[str], label: str) -> None:
        print(label, flush=True)
        result = subprocess.run(command, cwd=REPO, env=self.environment(), check=False)
        if result.returncode:
            raise DevError(f"{label} 失败，退出码 {result.returncode}")

    def compose(self, *args: str) -> list[str]:
        config = self.infra
        command = ["docker", "compose", "--project-name", config["project"], "--file", config["file"], *args]
        # Reuse existing generated credentials without printing their contents.
        return self.command({"command": command, "env_files": [config["env_file"]]})

    def running_containers(self) -> set[str]:
        result = subprocess.run(
            self.compose("ps", "--status", "running", "-q"),
            cwd=REPO,
            env=self.environment(),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise DevError("无法读取 Compose 项目状态")
        return set(result.stdout.split())

    def borrowed_services(self, state: dict[str, Any], running: set[str]) -> set[str]:
        names: set[str] = set()
        for container_id in running - set(state["containers"]):
            result = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    '{{index .Config.Labels "com.docker.compose.service"}}',
                    container_id,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                raise DevError("无法确认既有容器归属；停止启动操作")
            names.add(result.stdout.strip())
        return names

    def remove_stopped_containers(self, ids: list[str]) -> set[str]:
        removed: set[str] = set()
        for container_id in ids:
            result = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Running}}", container_id],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                removed.add(container_id)
            elif result.stdout.strip() == "false":
                project = subprocess.run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "com.docker.compose.project"}}',
                        container_id,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                # External identity/database instances retain their names and configuration.
                if project.returncode == 0 and project.stdout.strip() == self.infra["project"]:
                    self.run(["docker", "rm", container_id], "recreate stopped owned container (keep volumes)")
                    removed.add(container_id)
        return removed

    def build(self, force: bool = False) -> None:
        stamps_path = self.state_dir / "build.json"
        stamps = json.loads(stamps_path.read_text()) if stamps_path.exists() else {}
        for step in self.raw.get("build", {}).get("steps", []):
            name = step["name"]
            digest = hashlib.sha256(json.dumps(step, sort_keys=True).encode())
            for pattern in step.get("inputs", []):
                for path in sorted(REPO.glob(pattern)):
                    if path.is_file():
                        digest.update(str(path.relative_to(REPO)).encode())
                        digest.update(path.read_bytes())
            fingerprint = digest.hexdigest()
            ready = all((REPO / p).exists() for p in step.get("outputs", []))
            if not force and ready and stamps.get(name) == fingerprint:
                print(f"build {name}: unchanged")
                continue
            self.run(step["command"], f"build {name}")
            if not all((REPO / p).exists() for p in step.get("outputs", [])):
                raise DevError(f"build {name} 未生成声明的 outputs，不记录构建成功")
            stamps[name] = fingerprint
            private_json(stamps_path, stamps)
        if self.infra.get("enabled", False):
            self.run([str(LEGACY), "prepare"], "prepare Docker configuration")
            self.run(self.compose("build", *self.infra["services"]), "build Docker dependencies (layer cache)")

    def start_infrastructure(self, state: dict[str, Any]) -> None:
        if self.infra.get("enabled", False):
            self.run([str(LEGACY), "prepare"], "prepare Docker configuration")
            before = self.running_containers()
            borrowed = self.borrowed_services(state, before)
            selected = [name for name in self.infra["services"] if name not in borrowed]
            stopped_owned = set(state["containers"]) - before
            removed = self.remove_stopped_containers(sorted(stopped_owned)) or set()
            state["containers"] = sorted(set(state["containers"]) - removed)
            try:
                if selected:
                    self.run(
                        self.compose("up", "-d", "--no-deps", "--no-recreate", *selected),
                        "start Docker dependencies",
                    )
                if borrowed:
                    print("保留借用的 Compose 服务：" + ", ".join(sorted(borrowed)))
            finally:
                # A partially successful compose up also needs ownership tracking.
                state["containers"] = sorted(set(state["containers"]) | (self.running_containers() - before))
                self.save(state)
            for command in self.infra.get("after_up", []):
                self.run(command, "initialize Docker dependencies")
        for external in self.raw.get("external", []):
            if not listening(external["port"]) and external.get("start_existing", False):
                container = external.get("container")
                if not container:
                    raise DevError("start_existing 必须指定现有容器名")
                result = subprocess.run(
                    ["docker", "inspect", "--format", "{{.Id}} {{.State.Running}}", container],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode:
                    raise DevError(f"{external['name']}: 指定容器不存在，不会自动创建或初始化身份/数据库")
                container_id, running = result.stdout.split()
                if running != "true":
                    self.run(["docker", "start", container_id], f"start {external['name']}")
                    state["containers"].append(container_id)
                    self.save(state)
            deadline = time.monotonic() + float(external.get("timeout", 30))
            while not listening(external["port"]):
                if not external.get("start_existing", False) or time.monotonic() >= deadline:
                    raise DevError(f"外部依赖 {external['name']}:{external['port']} 不可达；不会自动重建共享实例")
                time.sleep(0.2)

    def start_service(self, name: str, service: dict[str, Any], state: dict[str, Any]) -> None:
        if owned(state["processes"].get(name, {})):
            print(f"{name}: already managed (代码变更后使用 restart)")
            return
        token = secrets.token_hex(16)
        log_path = self.state_dir / "logs" / f"{name}.log"
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab", buffering=0) as log:
            process = subprocess.Popen(
                [sys.executable, str(SCRIPT), "--config", str(self.config), "_serve", name, token],
                cwd=REPO,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        # The child is our own supervisor, whose identity persists until the app exits.
        started, _ = process_info(process.pid)
        record = {"pid": process.pid, "token": token, "started": started}
        state["processes"][name] = record
        self.save(state)
        deadline = time.monotonic() + float(service.get("timeout", 30))
        time.sleep(float(service.get("startup_grace", 0.5)))
        while True:
            if not owned(record):
                raise DevError(f"{name} 启动退出；使用 logs {name} 查看私有日志")
            if all(listening(port) for port in service.get("ports", [])):
                print(f"{name}: running", flush=True)
                return
            if time.monotonic() >= deadline:
                raise DevError(f"{name} 等待端口超时")
            time.sleep(0.2)

    def stop_process(self, name: str, record: dict[str, Any]) -> None:
        if not owned(record):
            return
        try:
            os.killpg(record["pid"], signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + float(self.raw.get("stop_timeout", 20))
        while owned(record) and time.monotonic() < deadline:
            time.sleep(0.1)
        if owned(record):
            os.killpg(record["pid"], signal.SIGKILL)
        print(f"{name}: stopped")

    def stop_containers(self, ids: list[str]) -> None:
        for container_id in ids:
            # IDs refer to instances started by this entry, never to a replacement by name.
            result = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Running}}", container_id],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip() == "true":
                self.run(["docker", "stop", container_id], "stop owned Docker dependency")

    def up(self, no_build: bool = False, force: bool = False) -> None:
        errors = self.check()
        if errors:
            raise DevError("\n".join(errors))
        if not no_build:
            self.build(force)
        state = self.state()
        previous = {name for name, record in state["processes"].items() if owned(record)}
        old_containers = set(state["containers"])
        try:
            self.start_infrastructure(state)
            for name in self.order():
                self.start_service(name, self.services[name], state)
        except (Exception, KeyboardInterrupt):
            for name, record in reversed(list(state["processes"].items())):
                if name not in previous:
                    self.stop_process(name, record)
                    state["processes"].pop(name, None)
            added = set(state["containers"]) - old_containers
            self.stop_containers(sorted(added))
            state["containers"] = sorted(old_containers)
            self.save(state)
            raise

    def down(self) -> None:
        state = self.state()
        for name, record in reversed(list(state["processes"].items())):
            self.stop_process(name, record)
        self.stop_containers(state["containers"])
        # Retain ownership of stopped instances so the next up can apply rebuilt images.
        self.save({"processes": {}, "containers": state["containers"]})
        print("已停止本入口启动的资源；数据卷与借用的服务保留")

    def status(self) -> None:
        state = self.state()
        for name in dict.fromkeys([*self.services, *state["processes"]]):
            record = state["processes"].get(name, {})
            managed = owned(record)
            ports = self.services.get(name, {}).get("ports", [])
            status = "managed" if managed else ("external-listener" if any(map(listening, ports)) else "stopped")
            print(f"{name}: {status}")
        for external in self.raw.get("external", []):
            print(f"{external['name']}: {'reachable' if listening(external['port']) else 'unreachable'} (external)")
        print(f"状态和日志：{self.state_dir}")


def serve(manager: Manager, name: str) -> int:
    """Stay as the owned process-group leader while the foreground command runs."""
    stopping = False

    def on_term(*_: Any) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, on_term)
    service = manager.services[name]
    child = subprocess.Popen(
        manager.command(service), cwd=service.get("cwd", str(REPO)), env=manager.environment(service)
    )
    if stopping:
        child.terminate()
    return child.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(os.getenv("COA_MACOS_CONFIG", str(DEFAULT_CONFIG))))
    parser.add_argument(
        "action", choices=["init", "doctor", "build", "up", "down", "restart", "status", "logs", "_serve"]
    )
    parser.add_argument("service", nargs="?")
    parser.add_argument("token", nargs="?")
    parser.add_argument("--force", action="store_true", help="force all build steps")
    parser.add_argument("--no-build", action="store_true", help="skip automatic build on up/restart")
    parser.add_argument("--lines", type=int, default=80)
    args = parser.parse_args()
    if args.action == "init":
        args.config.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(args.config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            print("已有私有配置，保持原值")
        else:
            with os.fdopen(fd, "w") as stream:
                stream.write((REPO / "deploy/macos/config.example.toml").read_text())
            print(f"已创建私有配置：{args.config}")
        return 0
    manager = Manager(args.config)
    if args.action == "_serve":
        return serve(manager, args.service)
    if args.action == "status":
        manager.status()
    elif args.action == "doctor":
        errors = manager.check()
        for tool in manager.raw.get("tools", []):
            if not shutil.which(tool):
                errors.append(f"缺少工具 {tool}")
            elif tool in {"uv", "pnpm", "node"}:
                result = subprocess.run([tool, "--version"], capture_output=True, text=True, check=False)
                if result.returncode:
                    errors.append(f"{tool} --version 失败；按 .mise.toml 校准工具，保留锁文件校验")
        for external in manager.raw.get("external", []):
            if not listening(external["port"]):
                if external.get("start_existing") and external.get("container") and shutil.which("docker"):
                    result = subprocess.run(
                        ["docker", "inspect", external["container"]], capture_output=True, text=True, check=False
                    )
                    if result.returncode == 0:
                        print(f"{external['name']}: up 将启动已存在的容器")
                        continue
                errors.append(f"外部依赖 {external['name']} 不可达")
        if manager.infra.get("enabled", False) and (
            not shutil.which("docker")
            or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode
        ):
            errors.append("Docker Desktop 未就绪")
        print("\n".join(errors) if errors else "预检通过（端口存活不代表业务已验收）")
        return int(bool(errors))
    elif args.action == "logs":
        if args.service not in manager.services and args.service not in manager.state()["processes"]:
            raise DevError("指定一个已配置的服务名")
        path = manager.state_dir / "logs" / f"{args.service}.log"
        if not path.is_file():
            raise DevError("该服务还没有日志")
        subprocess.run(["tail", "-n", str(max(1, args.lines)), str(path)], check=True)
    else:
        with manager.lock():
            if args.action == "build":
                manager.build(args.force)
            elif args.action == "down":
                manager.down()
            else:
                if args.action == "restart":
                    if not args.no_build:
                        manager.build(args.force)
                    manager.down()
                    manager.up(no_build=True)
                else:
                    manager.up(args.no_build, args.force)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (DevError, OSError, ValueError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from None
