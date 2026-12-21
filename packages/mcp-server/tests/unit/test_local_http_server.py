# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for server assembly and the raw-argument adapter."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from coa_mcp.local_http.audit import LAYER_INVALID_REQUEST, LAYER_SERVICE_UNAVAILABLE
from coa_mcp.local_http.server import (
    DISCOVERY_TOOL_NAME,
    ServerDeps,
    build_server,
    validate_raw_arguments,
)

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"


@pytest.mark.unit
class TestRawArgumentAdapter:
    def test_valid_minimal_arguments_pass(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL}) is None

    def test_valid_full_arguments_pass(self) -> None:
        arguments = {
            "namespaceId": RETAIL,
            "maxResults": 250,
            "includeProperties": False,
            "classFilter": "http://example.com/retail#",
        }
        assert validate_raw_arguments(arguments) is None

    def test_class_filter_explicit_null_is_allowed(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "classFilter": None}) is None

    def test_missing_arguments_object_is_missing_namespace(self) -> None:
        assert validate_raw_arguments(None) == "missing_namespace_id"
        assert validate_raw_arguments("not-a-dict") == "missing_namespace_id"
        assert validate_raw_arguments({}) == "missing_namespace_id"

    def test_domain_key_is_invalid_namespace(self) -> None:
        assert validate_raw_arguments({"namespaceId": "retail"}) == "invalid_namespace_id"

    def test_uppercase_and_non_v4_uuids_are_invalid(self) -> None:
        mixed_case = "A1B2C3D4-1111-4111-8111-111111111111"
        assert validate_raw_arguments({"namespaceId": mixed_case}) == "invalid_namespace_id"
        assert validate_raw_arguments({"namespaceId": "11111111-1111-1111-8111-111111111111"}) == "invalid_namespace_id"

    def test_boolean_max_results_rejected(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": True}) == "invalid_max_results"

    def test_non_positive_max_results_rejected(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": 0}) == "invalid_max_results"
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": -3}) == "invalid_max_results"
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": 600}) is None  # clamped later

    def test_float_max_results_rejected(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": 1.5}) == "invalid_max_results"

    def test_non_boolean_include_properties_rejected(self) -> None:
        assert (
            validate_raw_arguments({"namespaceId": RETAIL, "includeProperties": "yes"}) == "invalid_include_properties"
        )

    def test_non_string_class_filter_rejected(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "classFilter": 5}) == "invalid_class_filter"

    def test_extra_identity_or_grant_fields_rejected(self) -> None:
        for extra in ("subject", "roles", "action", "graphName", "endpoint"):
            arguments = {"namespaceId": RETAIL, extra: "x"}
            assert validate_raw_arguments(arguments) == "unexpected_arguments", extra

    def test_explicit_null_scalar_parameters_rejected(self) -> None:
        assert validate_raw_arguments({"namespaceId": RETAIL, "maxResults": None}) == "invalid_max_results"
        assert (
            validate_raw_arguments({"namespaceId": RETAIL, "includeProperties": None}) == "invalid_include_properties"
        )


class RecordingSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


def make_deps(tmp_path: Path, sink: RecordingSink, executor: ThreadPoolExecutor) -> ServerDeps:
    return ServerDeps(
        validator=object(),
        identity_provider_factory=lambda: None,
        service_factory=lambda: None,
        state_dir=tmp_path,
        username="reader",
        password="reader-pass",
        audit_sink=sink,
        executor=executor,
        request_timeout_s=5.0,
        mcp_allowed_clients=frozenset({"coa-local-mcp"}),
    )


@pytest.mark.unit
class TestServerAssembly:
    async def test_only_the_discovery_tool_is_registered(self, tmp_path: Path) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            _mcp, guard = build_server(make_deps(tmp_path, RecordingSink(), pool), host="127.0.0.1", port=8901)
            tools = await _mcp.list_tools()
        assert [tool.name for tool in tools] == [DISCOVERY_TOOL_NAME]

    def test_guard_allow_lists_follow_the_listener(self, tmp_path: Path) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            _mcp, guard = build_server(
                make_deps(tmp_path, RecordingSink(), pool),
                host="127.0.0.1",
                port=8902,
                extra_allowed_origins=("http://localhost:9999",),
            )
        assert "127.0.0.1:8902" in guard._allowed_hosts
        assert "localhost:8902" in guard._allowed_hosts
        assert guard._allowed_origins == {"http://127.0.0.1:8902", "http://localhost:8902", "http://localhost:9999"}
        assert guard._mcp_allowed_clients == frozenset({"coa-local-mcp"})

    def test_sdk_transport_protection_stays_enabled(self, tmp_path: Path) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            mcp, _guard = build_server(make_deps(tmp_path, RecordingSink(), pool), host="127.0.0.1", port=8903)
        settings = mcp.settings.transport_security
        assert settings.enable_dns_rebinding_protection is True
        assert "127.0.0.1:8903" in settings.allowed_hosts

    async def test_call_tool_without_guarded_context_is_service_unavailable(self, tmp_path: Path) -> None:
        sink = RecordingSink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            mcp, _guard = build_server(make_deps(tmp_path, sink, pool), host="127.0.0.1", port=8904)
            result = await mcp.call_tool(DISCOVERY_TOOL_NAME, {"namespaceId": RETAIL})
        assert result.isError is True
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "SERVICE_UNAVAILABLE"
        records = [record for record in sink.records if record["reject_layer"] == LAYER_SERVICE_UNAVAILABLE]
        assert records and records[0]["detail"] == "missing_request_context"

    async def test_adapter_rejection_carries_invalid_request_layer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With a guarded context present, invalid raw input answers INVALID_REQUEST."""
        sink = RecordingSink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            mcp, _guard = build_server(make_deps(tmp_path, sink, pool), host="127.0.0.1", port=8905)
        # Inject a guarded call context directly into the FastMCP request-context
        # var so the adapter sees a dispatched call with a correlation id.

        from coa_mcp.local_auth.identity import PrincipalIdentity
        from coa_mcp.local_auth.oidc_identity import RequestIdentity
        from coa_mcp.local_http.guard import LocalHttpCallContext

        identity = RequestIdentity(principal=PrincipalIdentity(user_id="alice"), namespaces=None)
        context = LocalHttpCallContext(identity=identity, correlation_id="corr-adapter")

        class FakeRequest:
            def __init__(self) -> None:
                self.state = {  # attribute access via Starlette State reads this dict
                    "coa_local_http_call": context,
                }

        from starlette.datastructures import State

        class FakeRequestContext:
            request = None

        class FakeContext:
            def __init__(self) -> None:
                self._state = State({"coa_local_http_call": context})

            @property
            def request_context(self) -> Any:
                request = type("R", (), {"state": self._state})()
                holder = type("RC", (), {"request": request})()
                return holder

        original_get_context = mcp.get_context

        def fake_get_context() -> Any:
            return FakeContext()

        monkeypatch.setattr(mcp, "get_context", fake_get_context)
        try:
            result = await mcp.call_tool(DISCOVERY_TOOL_NAME, {"namespaceId": RETAIL, "roles": ["admin"]})
        finally:
            monkeypatch.setattr(mcp, "get_context", original_get_context, raising=False)
        assert result.isError is True
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INVALID_REQUEST"
        assert payload["correlationId"] == "corr-adapter"
        records = [record for record in sink.records if record["reject_layer"] == LAYER_INVALID_REQUEST]
        assert records and records[0]["detail"] == "unexpected_arguments"
