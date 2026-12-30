# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Native VKG handover: ordering, retries, isolation and real health confirmation."""

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def consumer():
    return load("vkg_consumer_test", "deploy/macos/vs-onto-engine-local/vkg_consumer.py")


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv("NAMESPACE", "ns-a")
    return load("vkg_runtime_test", "deploy/macos/vs-onto-engine-local/vkg_runtime.py")


def event(did="d1"):
    return {
        "source": "coa.ontology",
        "detailType": "ontology.deployed",
        "detail": {"namespace": "ns-a", "deploymentId": did, "version": "v1"},
    }


def test_failure_can_be_retried_and_success_is_deduplicated(consumer, monkeypatch):
    monkeypatch.setattr(consumer, "_check_native_state", lambda *args: (True, "ok"))
    reload = Mock(side_effect=[(False, None), (True, "v1")])
    monkeypatch.setattr(consumer, "_reload_vkg", reload)
    assert consumer.handle_event(event())["action"] == "reload-failed"
    assert consumer.handle_event(event())["action"] == "reloaded"
    assert consumer.handle_event(event())["action"] == "duplicate-dropped"
    assert reload.call_count == 2


def test_stale_event_does_not_reload(consumer, monkeypatch):
    monkeypatch.setattr(consumer, "_check_native_state", lambda *args: (False, "stale"))
    reload = Mock()
    monkeypatch.setattr(consumer, "_reload_vkg", reload)
    assert consumer.handle_event(event())["action"] == "stale-dropped"
    reload.assert_not_called()


def test_notify_before_deployed_waits_for_commit(consumer, monkeypatch):
    check = Mock(side_effect=[(False, "event deployment status is DEPLOYING, not DEPLOYED"), (True, "ok")])
    monkeypatch.setattr(consumer, "_check_native_state", check)
    monkeypatch.setattr(consumer.time, "sleep", lambda _: None)
    handled = Mock()
    monkeypatch.setattr(consumer, "handle_event", handled)
    consumer.process_queued_event(event())
    assert check.call_count == 2
    handled.assert_called_once()


def test_cross_namespace_restart_refused(runtime, monkeypatch):
    start = Mock()
    monkeypatch.setattr(runtime, "start_native", start)
    assert runtime.reload_native("ns-b", "v1")[0] == 409
    start.assert_not_called()


def test_restart_waits_for_native_health_and_expected_version(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "start_native", Mock())
    monkeypatch.setattr(runtime, "_process", Mock(poll=lambda: None))
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    health = Mock(
        side_effect=[(503, {}), (200, {"ontologyVersion": "v1"}), (200, {"ontologyVersion": "v2", "status": "healthy"})]
    )
    monkeypatch.setattr(runtime, "native_request", health)
    status, body = runtime.reload_native("ns-a", "v2")
    assert status == 200 and body["ontologyVersion"] == "v2" and body["reloaded"]
    assert health.call_count == 3


def test_failed_native_start_is_not_reported_as_reloaded(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "start_native", Mock())
    monkeypatch.setattr(runtime, "_process", Mock(poll=lambda: 1))
    monkeypatch.setattr(runtime, "native_request", lambda _: (503, {}))
    assert runtime.reload_native("ns-a", "v1")[0] == 503
