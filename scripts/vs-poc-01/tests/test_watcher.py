# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""F01 预启动观察进程的信号协议单测。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from poc_driver import watcher


def test_signal_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "ready.json"
    watcher.write_signal(target, {"at_ms": 123, "modules": ["a", "b"]})
    assert watcher.read_signal(target) == {"at_ms": 123, "modules": ["a", "b"]}
    assert not (tmp_path / "ready.json.tmp").exists()


def test_wait_for_file_timeout_and_success(tmp_path: Path) -> None:
    target = tmp_path / "trigger.json"
    assert watcher.wait_for_file(target, timeout_s=0.01, interval_s=0.001) is False
    watcher.write_signal(target)
    assert watcher.wait_for_file(target, timeout_s=0.1, interval_s=0.001) is True


def test_serve_waits_for_trigger_and_records_timings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(watcher, "warm_native_modules", lambda: ["fake.module"])
    ready = tmp_path / "ready.json"
    trigger = tmp_path / "trigger.json"
    result = tmp_path / "result.json"
    order: list[str] = []

    def fire_after_ready() -> None:
        assert watcher.wait_for_file(ready, timeout_s=1.0)
        order.append("trigger")
        watcher.write_signal(trigger, {"at_ms": watcher.now_ms()})

    def decide(subject: str, domain: str) -> dict[str, object]:
        order.append("decision")
        return {"allowed": False, "reject_layer": "empty-grant", "probe_calls": 0, "subject": subject, "domain": domain}

    thread = threading.Thread(target=fire_after_ready)
    thread.start()
    outcome = watcher.serve(
        ready=ready,
        trigger=trigger,
        result=result,
        subject="bob",
        domain="R",
        decide=decide,
        timeout_s=1.0,
    )
    thread.join(timeout=1.0)
    assert order == ["trigger", "decision"]
    assert outcome["allowed"] is False
    assert outcome["modules"] == ["fake.module"]
    assert outcome["decision_started_at_ms"] >= outcome["triggered_at_ms"]
    assert outcome["decided_at_ms"] >= outcome["decision_started_at_ms"]
    assert watcher.read_signal(result)["reject_layer"] == "empty-grant"


def test_serve_records_timeout_without_trigger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(watcher, "warm_native_modules", lambda: ["fake.module"])
    outcome = watcher.serve(
        ready=tmp_path / "ready.json",
        trigger=tmp_path / "trigger.json",
        result=tmp_path / "result.json",
        subject="bob",
        domain="R",
        decide=lambda _subject, _domain: {"allowed": True},
        timeout_s=0.02,
    )
    assert outcome["reject_layer"] == "watcher-timeout"
    assert outcome["allowed"] is False
