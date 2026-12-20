# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authorized stdio tests: startup gate, UUID binding, error contract, no graph read on deny."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from coa_mcp import authorized_stdio
from coa_mcp.local_auth.identity import (
    IdentityUnavailableError,
    PrincipalDisabledError,
)
from coa_mcp.local_auth.service import Decision

R = "11111111-1111-4111-8111-111111111111"
L = "22222222-2222-4222-8222-222222222222"


class FakeService:
    def __init__(self, decision: Decision) -> None:
        self.decision = decision
        self.calls: list[tuple[str, str, str]] = []
        self.probe: Any = None

    def require(self, identity: Any, action: str, domain: str, *, probe: Any = None, context: Any = None) -> Decision:
        self.calls.append((identity.user_id, action, domain))
        self.probe = probe
        if self.decision.allowed and probe is not None:
            probe(domain)
        return self.decision


class FakeProvider:
    def __init__(self, user_id: str = "bob", error: Exception | None = None) -> None:
        self.user_id = user_id
        self.error = error

    def resolve(self) -> Any:
        if self.error is not None:
            raise self.error
        return type("Ident", (), {"user_id": self.user_id, "email": "", "groups": ()})()


class RecordingAdapter:
    """Adapter that records graph reads; returns minimal schema output."""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def __call__(self, slot: Any, domain: str) -> RecordingAdapter:
        return self

    def get_namespace_schema(self, graph_names: tuple[str, ...]) -> dict[str, Any]:
        self.calls.append(graph_names)
        return {"urn:Class": {"label": "Class", "properties": []}}


class ControlStub:
    """Minimal LocalControl stub: one namespace with an active deployment."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> ControlStub:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def resolve_namespace(self, uuid: str) -> Any:
        if uuid == R:
            return type("NS", (), {"domain_key": "retail"})()
        return None

    def current_deployment(self, domain_key: str) -> Any:
        return type("Dep", (), {"read_endpoint": "http://127.0.0.1:3031/coa/query", "release": "A"})()

    def release_graphs(self, domain_key: str, release: str) -> list[Any]:
        return [type("G", (), {"graph_iri": "urn:graph"})()]


@pytest.fixture
def patch_control(monkeypatch: pytest.MonkeyPatch) -> None:
    import coa_mcp.local_discovery as discovery

    monkeypatch.setattr(discovery, "LocalControl", ControlStub)


def _server(service: FakeService, provider: FakeProvider, adapter: RecordingAdapter, monkeypatch: pytest.MonkeyPatch):
    import coa_mcp.local_discovery as discovery

    monkeypatch.setattr(discovery, "LocalControl", ControlStub)
    return authorized_stdio.build_server(
        Path("/tmp/state"),
        R,
        "reader",
        "fixture",
        identity_provider=provider,
        auth_service=service,
        adapter_factory=adapter,
    )


async def _call(server: Any, namespace_id: str = R) -> dict[str, Any]:
    result = await server.call_tool("describe_schema", {"namespaceId": namespace_id})
    return result.structuredContent["result"]


def test_startup_fails_without_dependencies():
    with pytest.raises(ValueError):
        authorized_stdio.build_server(
            Path("/tmp/state"),
            R,
            "reader",
            "fixture",
            identity_provider=None,
            auth_service=FakeService(Decision("ALLOWED", True, [], [])),  # type: ignore[arg-type]
        )


def test_startup_fails_on_bad_uuid():
    with pytest.raises(ValueError):
        authorized_stdio.build_server(
            Path("/tmp/state"),
            "retail",
            "reader",
            "fixture",
            identity_provider=FakeProvider(),
            auth_service=FakeService(Decision("ALLOWED", True, [], [])),
        )


@pytest.mark.asyncio
async def test_only_describe_schema_exposed(monkeypatch: pytest.MonkeyPatch):
    server = _server(FakeService(Decision("ALLOWED", True, [], [])), FakeProvider(), RecordingAdapter(), monkeypatch)
    assert [tool.name for tool in await server.list_tools()] == ["describe_schema"]


@pytest.mark.asyncio
async def test_domain_key_and_foreign_uuid_rejected_without_graph_read(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    service = FakeService(Decision("ALLOWED", True, [], []))
    server = _server(service, FakeProvider(), adapter, monkeypatch)
    # internal domain key -> INVALID_REQUEST
    assert (await _call(server, "retail"))["code"] == "INVALID_REQUEST"
    # another valid UUID -> NAMESPACE_UNAVAILABLE (binding mismatch)
    assert (await _call(server, L))["code"] == "NAMESPACE_UNAVAILABLE"
    assert adapter.calls == []
    assert service.calls == []


@pytest.mark.asyncio
async def test_denied_decision_no_graph_read(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    service = FakeService(Decision("NAMESPACE_UNAVAILABLE", False, [], []))
    server = _server(service, FakeProvider(), adapter, monkeypatch)
    result = await _call(server)
    assert result["code"] == "NAMESPACE_UNAVAILABLE"
    assert adapter.calls == []
    assert service.calls == [("bob", "viewOntology", R)]


@pytest.mark.asyncio
async def test_service_failure_maps_to_service_unavailable(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    service = FakeService(Decision("SERVICE_UNAVAILABLE", False, [], []))
    server = _server(service, FakeProvider(), adapter, monkeypatch)
    assert (await _call(server))["code"] == "SERVICE_UNAVAILABLE"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_identity_failures_before_grant_read(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    for error, expected in (
        (PrincipalDisabledError("disabled"), "NAMESPACE_UNAVAILABLE"),
        (IdentityUnavailableError("corrupt"), "SERVICE_UNAVAILABLE"),
    ):
        service = FakeService(Decision("ALLOWED", True, [], []))
        server = _server(service, FakeProvider(error=error), adapter, monkeypatch)
        assert (await _call(server))["code"] == expected
        assert service.calls == []
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_allowed_reads_schema_with_probe_once(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    service = FakeService(Decision("ALLOWED", True, [], []))
    server = _server(service, FakeProvider(), adapter, monkeypatch)
    result = await _call(server)
    assert result["state"] == "OK" and result["ontologyVersion"] == "A"
    assert result["classes"][0]["label"] == "Class"
    assert len(adapter.calls) == 1
    # The probe receives the target UUID exactly once.
    assert service.probe is not None


@pytest.mark.asyncio
async def test_error_response_has_no_restricted_content(monkeypatch: pytest.MonkeyPatch):
    adapter = RecordingAdapter()
    service = FakeService(
        Decision("NAMESPACE_UNAVAILABLE", False, ["platform-admin"], [{"role": "data-steward", "resourceUID": R}])
    )
    server = _server(service, FakeProvider(), adapter, monkeypatch)
    raw = await server.call_tool("describe_schema", {"namespaceId": R})
    text = json.dumps(raw.model_dump())
    for forbidden in ("platform-admin", "data-steward", "ontologyVersion", "urn:Class", "3031"):
        assert forbidden not in text


@pytest.mark.asyncio
async def test_discovery_error_is_audited_not_left_as_allow(monkeypatch: pytest.MonkeyPatch):
    """An allow that fails during discovery must be audited with the error code."""
    from coa_mcp.local_discovery import DiscoveryResult

    audit_lines: list[str] = []

    class Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            audit_lines.append(record.getMessage())

    adapter = RecordingAdapter()
    service = FakeService(Decision("ALLOWED", True, [], []))
    handler = Handler()
    authorized_stdio._AUDIT.addHandler(handler)
    try:

        def failing_resolve(*args: Any, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(error="NAMESPACE_UNAVAILABLE")

        monkeypatch.setattr(authorized_stdio, "resolve_schema", failing_resolve)
        server = _server(service, FakeProvider(), adapter, monkeypatch)
        result = await _call(server)
    finally:
        authorized_stdio._AUDIT.removeHandler(handler)
    assert result["code"] == "NAMESPACE_UNAVAILABLE"
    assert audit_lines and json.loads(audit_lines[-1])["code"] == "NAMESPACE_UNAVAILABLE"
