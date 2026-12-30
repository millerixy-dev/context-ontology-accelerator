"""Exercise the Mac supervisor without Docker, credentials or business services."""

from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/macos/scripts/manage.py"
SPEC = importlib.util.spec_from_file_location("macos_dev_manager", SCRIPT)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def configuration(tmp_path: Path, services: dict[str, dict[str, Any]]) -> Path:
    lines = [f"state_dir = {json.dumps(str(tmp_path / 'state'))}", "stop_timeout = 2"]
    for name, service in services.items():
        lines.append(f"[services.{name}]")
        for key, value in service.items():
            lines.append(f"{key} = {json.dumps(value)}")
    path = tmp_path / "dev.toml"
    path.write_text("\n".join(lines))
    return path


def server(port: int) -> dict[str, Any]:
    return {
        "command": [sys.executable, "-u", "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        "ports": [port],
        "timeout": 4,
        "startup_grace": 0.1,
    }


def test_up_is_idempotent_and_down_stops_the_process_group(tmp_path: Path) -> None:
    port = free_port()
    manager = mod.Manager(configuration(tmp_path, {"web": server(port)}))
    with manager.lock():
        try:
            manager.up(no_build=True)
            first = manager.state()["processes"]["web"]
            assert mod.owned(first) and mod.listening(port)
            assert (manager.state_dir / "runtime.json").stat().st_mode & 0o777 == 0o600
            manager.up(no_build=True)
            assert manager.state()["processes"]["web"]["pid"] == first["pid"]
        finally:
            manager.down()
    assert not mod.owned(first)
    assert not mod.listening(port)


def test_conflicting_unmanaged_listener_is_not_adopted_or_stopped(tmp_path: Path) -> None:
    port = free_port()
    process = subprocess.Popen(server(port)["command"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    manager = mod.Manager(configuration(tmp_path, {"web": server(port)}))
    try:
        deadline = time.monotonic() + 5
        while not mod.listening(port) and time.monotonic() < deadline:
            time.sleep(0.05)
        with manager.lock():
            with pytest.raises(mod.DevError, match="非本入口"):
                manager.up(no_build=True)
            manager.down()
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_failed_start_rolls_back_new_services(tmp_path: Path) -> None:
    port = free_port()
    manager = mod.Manager(
        configuration(
            tmp_path,
            {
                "web": server(port),
                "broken": {"command": [sys.executable, "-c", "raise SystemExit(7)"], "depends_on": ["web"]},
            },
        )
    )
    with manager.lock():
        try:
            with pytest.raises(mod.DevError, match="启动退出"):
                manager.up(no_build=True)
            assert manager.state()["processes"] == {}
            assert not mod.listening(port)
        finally:
            manager.down()


def test_failed_extension_preserves_previously_managed_service(tmp_path: Path) -> None:
    port = free_port()
    config = configuration(tmp_path, {"web": server(port)})
    manager = mod.Manager(config)
    with manager.lock():
        manager.up(no_build=True)
    configuration(
        tmp_path,
        {"web": server(port), "broken": {"command": [sys.executable, "-c", "raise SystemExit(7)"]}},
    )
    updated = mod.Manager(config)
    with updated.lock():
        try:
            with pytest.raises(mod.DevError):
                updated.up(no_build=True)
            assert mod.owned(updated.state()["processes"]["web"])
            assert mod.listening(port)
        finally:
            updated.down()


def test_down_reaches_grandchildren_in_the_owned_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import subprocess,sys,time; from pathlib import Path; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"Path({str(pid_file)!r}).write_text(str(child.pid)); time.sleep(60)"
    )
    manager = mod.Manager(configuration(tmp_path, {"tree": {"command": [sys.executable, "-c", code]}}))
    with manager.lock():
        try:
            manager.up(no_build=True)
            assert pid_file.exists()
            pid = int(pid_file.read_text())
            assert mod.process_info(pid)[1]
        finally:
            manager.down()
    # On systems that briefly retain an orphan zombie, it is no longer executing.
    result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    assert not result.stdout.strip() or result.stdout.strip().startswith("Z")


def test_stale_pid_record_cannot_stop_another_process(tmp_path: Path) -> None:
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    manager = mod.Manager(configuration(tmp_path, {}))
    try:
        started, _ = mod.process_info(process.pid)
        record = {"pid": process.pid, "started": started, "token": "a" * 32}
        assert not mod.owned(record)
        with manager.lock():
            manager.save({"processes": {"stale": record}, "containers": []})
            manager.down()
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_build_cache_tracks_content_outputs_and_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "REPO", tmp_path)
    source = tmp_path / "input.txt"
    source.write_text("one")
    manager = mod.Manager(configuration(tmp_path, {}))
    calls = []

    def run(command: list[str], label: str) -> None:
        calls.append(label)
        (tmp_path / "output.txt").write_text(source.read_text())

    manager.raw["build"] = {
        "steps": [{"name": "fixture", "command": ["fake-build"], "inputs": ["input.txt"], "outputs": ["output.txt"]}]
    }
    monkeypatch.setattr(manager, "run", run)
    with manager.lock():
        manager.build()
        manager.build()
        assert len(calls) == 1
        source.write_text("two")
        manager.build()
        assert len(calls) == 2
        (tmp_path / "output.txt").unlink()
        manager.build()
        assert len(calls) == 3
        manager.build(force=True)
        assert len(calls) == 4
        source.write_text("three")

        def fail(*_: Any) -> None:
            raise mod.DevError("build failed")

        monkeypatch.setattr(manager, "run", fail)
        with pytest.raises(mod.DevError):
            manager.build()
        monkeypatch.setattr(manager, "run", run)
        manager.build()
        assert len(calls) == 5


def test_success_without_declared_outputs_is_not_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "REPO", tmp_path)
    manager = mod.Manager(configuration(tmp_path, {}))
    manager.raw["build"] = {"steps": [{"name": "missing", "command": ["true"], "outputs": ["missing"]}]}
    monkeypatch.setattr(manager, "run", lambda *args: None)
    with manager.lock():
        with pytest.raises(mod.DevError, match="outputs"):
            manager.build()
        assert not (manager.state_dir / "build.json").exists()


def test_cycle_and_disabled_dependency_are_configuration_errors(tmp_path: Path) -> None:
    manager = mod.Manager(
        configuration(
            tmp_path,
            {"one": {"command": ["true"], "depends_on": ["two"]}, "two": {"command": ["true"], "enabled": False}},
        )
    )
    with pytest.raises(mod.DevError, match="依赖"):
        manager.order()
    manager.services["two"] = {"command": ["true"], "depends_on": ["one"]}
    with pytest.raises(mod.DevError, match="循环"):
        manager.order()


def test_doctor_is_read_only(tmp_path: Path) -> None:
    config = configuration(tmp_path, {"idle": {"command": [sys.executable, "-c", "pass"]}})
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--config", str(config), "doctor"], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "state").exists()


def test_partial_compose_failure_tracks_only_new_container_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = mod.Manager(configuration(tmp_path, {}))
    manager.infra = {"enabled": True, "services": ["storage"]}
    states = iter([{"borrowed"}, {"borrowed", "new"}])
    monkeypatch.setattr(manager, "running_containers", lambda: next(states))
    monkeypatch.setattr(manager, "borrowed_services", lambda *args: set())
    monkeypatch.setattr(manager, "remove_stopped_containers", lambda *args: None)
    monkeypatch.setattr(manager, "compose", lambda *args: list(args))

    def run(command: list[str], label: str) -> None:
        if "up" in command:
            raise mod.DevError("compose failed")

    monkeypatch.setattr(manager, "run", run)
    with manager.lock():
        state = manager.state()
        with pytest.raises(mod.DevError):
            manager.start_infrastructure(state)
        assert manager.state()["containers"] == ["new"]


def test_compose_up_does_not_recreate_borrowed_services(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = mod.Manager(configuration(tmp_path, {}))
    manager.infra = {"enabled": True, "services": ["shared", "new"]}
    states = iter([{"borrowed"}, {"borrowed", "new-id"}])
    monkeypatch.setattr(manager, "running_containers", lambda: next(states))
    monkeypatch.setattr(manager, "borrowed_services", lambda *args: {"shared"})
    monkeypatch.setattr(manager, "remove_stopped_containers", lambda *args: None)
    monkeypatch.setattr(manager, "compose", lambda *args: list(args))
    calls = []
    monkeypatch.setattr(manager, "run", lambda command, label: calls.append(command))
    with manager.lock():
        state = manager.state()
        manager.start_infrastructure(state)
        assert calls[-1] == ["up", "-d", "--no-deps", "--no-recreate", "new"]
        assert state["containers"] == ["new-id"]


def test_existing_external_container_is_owned_only_when_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = mod.Manager(configuration(tmp_path, {}))
    manager.raw["external"] = [{"name": "identity", "port": 8081, "container": "fixture", "start_existing": True}]
    online = False
    calls = []
    monkeypatch.setattr(mod, "listening", lambda port: online)
    monkeypatch.setattr(
        mod.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "fixture-id false\n")
    )

    def run(command: list[str], label: str) -> None:
        nonlocal online
        calls.append(command)
        online = True

    monkeypatch.setattr(manager, "run", run)
    with manager.lock():
        state = manager.state()
        manager.start_infrastructure(state)
        assert state["containers"] == ["fixture-id"]
        assert calls == [["docker", "start", "fixture-id"]]
        state = {"processes": {}, "containers": []}
        manager.start_infrastructure(state)
        assert state["containers"] == []  # Already running means borrowed.
        assert len(calls) == 1


def test_rebuild_does_not_remove_external_identity_containers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = mod.Manager(configuration(tmp_path, {}))
    manager.infra = {"project": "local-app"}
    calls = []

    def inspect(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "State.Running" in command[-2]:
            return subprocess.CompletedProcess(command, 0, "false\n")
        project = "local-app" if command[-1] == "app-id" else "shared-identity"
        return subprocess.CompletedProcess(command, 0, project + "\n")

    monkeypatch.setattr(mod.subprocess, "run", inspect)
    monkeypatch.setattr(manager, "run", lambda command, label: calls.append(command))
    assert manager.remove_stopped_containers(["app-id", "identity-id"]) == {"app-id"}
    assert calls == [["docker", "rm", "app-id"]]
