# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A4.1: the local Serve query app's independent admission gate.

Every test pins the boundary the forwarding edge must not weaken: the bearer
token is re-verified here, identity and Cedar are re-decided here, the raw
payload is gated before dispatch, the trusted profile is rebuilt from the
verified identity, and a controlled refusal reads no model and dispatches
nothing.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from coa_serve.exceptions import QueryAccessDeniedError
from coa_serve.local_query_app import (
    AdmissionUnavailable,
    IdentityDenied,
    LocalQueryServeDeps,
    build_local_query_app,
    loopback_allowed_hosts,
)
from coa_serve.models import ConfidenceScore, InvokeResponse, QueryResult

HOST, PORT = "127.0.0.1", 8902
NAMESPACE = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"


def payload(**overrides: Any) -> dict[str, Any]:
    """The one accepted pinned shape; the profile is forged on purpose."""
    base: dict[str, Any] = {
        "query": "订单 O001 的支付状态是什么？",
        "namespace": NAMESPACE,
        "profile": {"userId": "forged", "namespace": NAMESPACE},
        "options": {"strategy": "nl_to_cypher", "tierOverride": 2, "maxResults": 10},
        "requestId": "req-1",
    }
    base.update(overrides)
    return base


class StubValidator:
    """Record the presented header; answer with a token or a raised failure."""

    def __init__(self, outcome: Any = None) -> None:
        self._outcome = outcome
        self.headers: list[str] = []

    def validate(self, header: str) -> Any:
        self.headers.append(header)
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome if self._outcome is not None else SimpleNamespace(client_id="coa-local-mcp")


class StubIdentity:
    """The verified identity shape the guard produces on the MCP side."""

    principal = SimpleNamespace(user_id="alice")

    def __init__(self, allowed: bool = True) -> None:
        self._allowed = allowed

    def allows_namespace(self, namespace_id: str) -> bool:
        return self._allowed


class StubProvider:
    """Identity provider answering with a fixed identity or failure."""

    def __init__(self, outcome: Any = None) -> None:
        self._outcome = outcome
        self.resolved = 0

    def resolve(self, token: Any) -> Any:
        self.resolved += 1
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome if self._outcome is not None else StubIdentity()


class StubCedar:
    """Record the (principal, action, namespace) triples it decides on."""

    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str | None, str, str]] = []

    def require(self, principal: Any, action: str, namespace: str) -> Any:
        self.calls.append((getattr(principal, "user_id", None), action, namespace))
        return SimpleNamespace(allowed=self.allowed, code="ALLOWED" if self.allowed else "DENIED")


class FakeOrchestrator:
    """Capture the request and deadline; answer or raise as the test names."""

    def __init__(self, outcome: Any = None) -> None:
        self.outcome = outcome
        self.requests: list[Any] = []
        self.deadlines: list[Any] = []

    async def resolve(self, request: Any, *, deadline: Any = None, **kwargs: Any) -> Any:
        self.requests.append(request)
        self.deadlines.append(deadline)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return InvokeResponse(
            result=QueryResult(tier=2, confidence=ConfidenceScore(score=1.0), trace=[]),
            requestId=request.request_id,
        )


class RecordingSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def __call__(self, record: dict[str, Any]) -> None:
        self.records.append(dict(record))


def make_app(
    *,
    validator_outcome: Any = None,
    identity_outcome: Any = None,
    cedar: StubCedar | None = None,
    orchestrator: FakeOrchestrator | None = None,
    identity_allowed: bool = True,
    sink: RecordingSink | None = None,
    allowed_clients: frozenset[str] = frozenset({"coa-local-mcp"}),
):
    """Build the real app over stub dependencies; the admission pipeline is real."""
    validator = StubValidator(validator_outcome)
    provider = StubProvider(identity_outcome if identity_outcome is not None else StubIdentity(identity_allowed))
    cedar = cedar or StubCedar()
    orchestrator = orchestrator or FakeOrchestrator()
    pool = ThreadPoolExecutor(max_workers=2)
    deps = LocalQueryServeDeps(
        validator=validator,
        identity_provider_factory=lambda: provider,
        authorization_service_factory=lambda: cedar,
        orchestrator=orchestrator,
        executor=pool,
        request_timeout_s=2.0,
        query_budget_s=30.0,
        allowed_clients=allowed_clients,
        audit_sink=sink,
        correlation_factory=lambda: "corr-fixed",
    )
    return build_local_query_app(deps, host=HOST, port=PORT), validator, provider, cedar, orchestrator


def http_scope(
    body: Any = None,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    method: str = "POST",
    path: str = "/invoke",
) -> dict:
    """One ASGI scope carrying the JSON body and the given headers."""
    all_headers = list(headers or [])
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    return {"type": "http", "method": method, "path": path, "headers": all_headers, "state": {}, "body": raw}


async def call_app(app: Any, scope: dict) -> list[dict]:
    """Run the ASGI stack and collect the emitted response messages."""
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": scope.get("body") or b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    await app(scope, receive, send)
    return messages


def response_of(messages: list[dict]) -> tuple[int, dict[str, list[bytes]], dict[str, Any]]:
    """Return (status, headers by lower-case name, parsed JSON body)."""
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    headers: dict[str, list[bytes]] = {}
    for name, value in start.get("headers") or []:
        headers.setdefault(name.decode("latin-1").lower(), []).append(value)
    return start["status"], headers, json.loads(body)


def bearer_header() -> list[tuple[bytes, bytes]]:
    return [(b"authorization", b"Bearer token-value"), (b"host", f"{HOST}:{PORT}".encode())]


# ── transport-level admission (real HTTP statuses) ────────────────────────────


@pytest.mark.unit
class TestTransportAdmission:
    async def test_missing_bearer_is_401_before_any_dependency(self) -> None:
        app, validator, _provider, cedar, orchestrator = make_app()
        status, headers, body = response_of(
            await call_app(app, http_scope(payload(), headers=[(b"host", f"{HOST}:{PORT}".encode())]))
        )
        assert status == 401
        assert body["code"] == "AUTHENTICATION_REQUIRED"
        assert headers["x-coa-correlation-id"] == [b"corr-fixed"]
        assert validator.headers == []  # no credential to validate
        assert cedar.calls == []
        assert orchestrator.requests == []

    async def test_wrong_client_is_401(self) -> None:
        app, _validator, _provider, cedar, orchestrator = make_app(
            validator_outcome=SimpleNamespace(client_id="other-client")
        )
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 401
        assert body["code"] == "AUTHENTICATION_REQUIRED"
        assert cedar.calls == []
        assert orchestrator.requests == []

    async def test_identity_denied_is_403(self) -> None:
        app, _validator, provider, cedar, orchestrator = make_app(
            identity_outcome=IdentityDenied("principal_disabled_or_removed")
        )
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 403
        assert body["code"] == "NAMESPACE_UNAVAILABLE"
        assert provider.resolved == 1
        assert cedar.calls == []
        assert orchestrator.requests == []

    async def test_admission_dependency_failure_is_503(self) -> None:
        app, _validator, _provider, cedar, orchestrator = make_app(
            validator_outcome=AdmissionUnavailable("oidc_config_unreadable")
        )
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 503
        assert body["code"] == "SERVICE_UNAVAILABLE"
        assert cedar.calls == []
        assert orchestrator.requests == []

    async def test_namespace_restricted_identity_is_403_before_cedar(self) -> None:
        app, _validator, _provider, cedar, _orchestrator = make_app(identity_allowed=False)
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 403
        assert body["code"] == "NAMESPACE_UNAVAILABLE"
        assert cedar.calls == []

    async def test_cedar_denied_query_is_403_with_zero_dispatch(self) -> None:
        app, _validator, _provider, cedar, orchestrator = make_app(cedar=StubCedar(allowed=False))
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 403
        assert body["code"] == "NAMESPACE_UNAVAILABLE"
        assert cedar.calls == [("alice", "query", NAMESPACE)]
        # The refusal happened before any model read or dispatch.
        assert orchestrator.requests == []

    async def test_host_mismatch_is_421_before_credentials(self) -> None:
        app, validator, _provider, _cedar, _orchestrator = make_app()
        scope = http_scope(payload(), headers=[(b"host", b"127.0.0.1:9999"), (b"authorization", b"Bearer t")])
        status, _headers, body = response_of(await call_app(app, scope))
        assert status == 421
        assert body["code"] == "HOST_FORBIDDEN"
        assert validator.headers == []

    async def test_non_invoke_routes_are_404(self) -> None:
        app, _validator, _provider, _cedar, _orchestrator = make_app()
        status, _headers, body = response_of(
            await call_app(app, http_scope(None, headers=bearer_header(), path="/other"))
        )
        assert status == 404
        assert body["code"] == "NOT_FOUND"


# ── payload gating and dispatch ───────────────────────────────────────────────


@pytest.mark.unit
class TestDispatch:
    async def test_allowed_query_is_dispatched_with_the_rebuilt_profile(self) -> None:
        app, _validator, _provider, cedar, orchestrator = make_app()
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 200
        assert cedar.calls == [("alice", "query", NAMESPACE)]
        request = orchestrator.requests[0]
        # The forged profile never reaches the orchestrator: the trusted
        # profile is rebuilt from the verified identity.
        assert request.profile == {"userId": "alice", "namespace": NAMESPACE}
        assert request.request_id == "req-1"
        assert body["result"]["tier"] == 2
        assert body["requestId"] == "req-1"

    async def test_caller_request_id_without_one_uses_the_correlation_id(self) -> None:
        app, _validator, _provider, _cedar, orchestrator = make_app()
        sent = payload()
        sent.pop("requestId")
        await call_app(app, http_scope(sent, headers=bearer_header()))
        assert orchestrator.requests[0].request_id == "corr-fixed"

    async def test_timeout_ms_becomes_the_request_deadline_budget(self) -> None:
        app, _validator, _provider, _cedar, orchestrator = make_app()
        await call_app(
            app,
            http_scope(
                payload(options={"strategy": "nl_to_cypher", "tierOverride": 2, "timeoutMs": 5000}),
                headers=bearer_header(),
            ),
        )
        assert orchestrator.deadlines[0].budget_s == 5.0

    async def test_entry_budget_clamps_a_larger_caller_timeout(self) -> None:
        app, _validator, _provider, _cedar, orchestrator = make_app()
        await call_app(
            app,
            http_scope(
                payload(options={"strategy": "nl_to_cypher", "tierOverride": 2, "timeoutMs": 60000}),
                headers=bearer_header(),
            ),
        )
        assert orchestrator.deadlines[0].budget_s == 30.0

    async def test_unpinned_payload_is_invalid_request_before_dispatch(self) -> None:
        app, _validator, _provider, cedar, orchestrator = make_app()
        sent = payload(options={"maxResults": 10})
        status, _headers, body = response_of(await call_app(app, http_scope(sent, headers=bearer_header())))
        assert status == 200  # controlled error body under HTTP 200
        assert body["error"] == "ValidationError"
        assert body["statusCode"] == 400
        assert body["requestId"] == "req-1"
        assert cedar.calls  # admission ran
        assert orchestrator.requests == []  # dispatch never did

    async def test_controlled_serve_error_travels_under_http_200(self) -> None:
        app, _validator, _provider, _cedar, _orchestrator = make_app(
            orchestrator=FakeOrchestrator(outcome=QueryAccessDeniedError())
        )
        status, _headers, body = response_of(await call_app(app, http_scope(payload(), headers=bearer_header())))
        assert status == 200
        assert body == {
            "error": "QueryAccessDeniedError",
            "message": "Access denied",
            "requestId": "req-1",
            "statusCode": 403,
        }

    async def test_malformed_body_is_400(self) -> None:
        app, _validator, _provider, cedar, _orchestrator = make_app()
        messages: list[dict] = []

        async def receive() -> dict:
            return {"type": "http.request", "body": b"{not json", "more_body": False}

        async def send(message: dict) -> None:
            messages.append(message)

        await app(http_scope(None, headers=bearer_header()), receive, send)
        start = next(m for m in messages if m["type"] == "http.response.start")
        assert start["status"] == 400
        assert cedar.calls == []

    async def test_host_aliases_of_the_same_listener_are_allowed(self) -> None:
        assert "localhost:8902" in loopback_allowed_hosts("127.0.0.1", 8902)
        assert "127.0.0.1:8902" in loopback_allowed_hosts("localhost", 8902)
        assert "[::1]:8902" in loopback_allowed_hosts("::1", 8902)
        assert "example.com:8902" not in loopback_allowed_hosts("127.0.0.1", 8902)


# ── sanitized admission audit ────────────────────────────────────────────────


@pytest.mark.unit
class TestAdmissionAudit:
    async def test_success_denial_and_error_leave_sanitized_records(self) -> None:
        sink = RecordingSink()
        app, _validator, _provider, _cedar, _orchestrator = make_app(sink=sink)
        await call_app(app, http_scope(payload(), headers=bearer_header()))
        denied_app, *_rest = make_app(cedar=StubCedar(allowed=False), sink=sink)
        await call_app(denied_app, http_scope(payload(), headers=bearer_header()))
        error_app, *_rest = make_app(orchestrator=FakeOrchestrator(outcome=QueryAccessDeniedError()), sink=sink)
        await call_app(error_app, http_scope(payload(), headers=bearer_header()))

        outcomes = {record["outcome"] for record in sink.records}
        assert outcomes == {"admitted", "denied", "error"}
        for record in sink.records:
            # Sanitized fields only: no query text, no profile, no token.
            assert set(record) <= {"correlationId", "requestId", "outcome", "stage", "reason"}
        # A dispatch answer correlates on the caller's validated request id; a
        # refused request never validated it, so the server's id stands.
        admitted = next(record for record in sink.records if record["outcome"] == "admitted")
        assert admitted["requestId"] == "req-1"
        denied = next(record for record in sink.records if record["outcome"] == "denied")
        assert denied["requestId"] == "corr-fixed"
        assert denied["stage"] == "cedar"
