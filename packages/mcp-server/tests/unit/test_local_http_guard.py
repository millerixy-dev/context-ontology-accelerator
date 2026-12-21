# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the ASGI guard: source checks, per-request auth, isolation."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from coa_mcp.local_auth.identity import (
    IdentityUnavailableError,
    PrincipalIdentity,
)
from coa_mcp.local_auth.oidc_identity import (
    IdentityDeniedError,
    OidcIdentityUnavailableError,
    RequestIdentity,
)
from coa_mcp.local_auth.oidc_token import (
    LocalOidcDependencyError,
    LocalOidcError,
    VerifiedAccessToken,
)
from coa_mcp.local_http.audit import (
    LAYER_AUTH_FAILED,
    LAYER_HOST_FORBIDDEN,
    LAYER_ORIGIN_FORBIDDEN,
    LAYER_SERVICE_UNAVAILABLE,
)
from coa_mcp.local_http.guard import (
    CALL_CONTEXT_KEY,
    GuardMiddleware,
    allowed_host_values,
    allowed_origin_values,
    is_loopback_host,
)

RETAIL = "11111111-1111-4111-8111-111111111111"
HOST = "127.0.0.1"
PORT = 8901
ALLOWED_HOSTS = allowed_host_values(HOST, PORT)
ALLOWED_ORIGINS = allowed_origin_values(HOST, PORT)
BEARER = [(b"authorization", b"Bearer token-value")]
GOOD_HOST = [(b"host", f"{HOST}:{PORT}".encode())]


def make_token(client_id: str = "coa-local-mcp") -> VerifiedAccessToken:
    return VerifiedAccessToken(
        issuer="http://127.0.0.1:9/realms/test",
        subject="subject-a",
        client_id=client_id,
        audience="coa-local-api",
        expires_at=1,
        namespaces=None,
    )


class StubValidator:
    """Record the presented header; answer with a token or a raised failure."""

    def __init__(self, outcome: Any = None) -> None:
        self._outcome = outcome
        self.headers: list[str] = []

    def validate(self, authorization_header: str | None) -> VerifiedAccessToken:
        self.headers.append(authorization_header or "")
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome if isinstance(self._outcome, VerifiedAccessToken) else make_token()


class SlowValidator:
    """A validator that blocks longer than the guard timeout."""

    def validate(self, authorization_header: str | None) -> VerifiedAccessToken:
        time.sleep(0.5)
        return make_token()


class StubProvider:
    """Identity provider answering with a fixed identity or failure."""

    def __init__(self, outcome: Any = None) -> None:
        self._outcome = outcome

    def resolve(self, token: VerifiedAccessToken) -> RequestIdentity:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return RequestIdentity(principal=PrincipalIdentity(user_id="alice"), namespaces=token.namespaces)


class RecordingSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class Downstream:
    """Minimal ASGI app: responds 200 and captures the guarded scope."""

    def __init__(self) -> None:
        self.scopes: list[dict] = []

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        self.scopes.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})


def make_guard(
    validator: Any | None = None,
    identity_outcome: Any | None = None,
    *,
    sink: RecordingSink | None = None,
    mcp_clients: frozenset[str] = frozenset({"coa-local-mcp"}),
    timeout: float = 2.0,
    executor: ThreadPoolExecutor | None = None,
    downstream: Downstream | None = None,
) -> tuple[GuardMiddleware, Downstream, RecordingSink]:
    """Build a guard with stub dependencies and the real error types."""
    sink = sink or RecordingSink()
    downstream = downstream or Downstream()
    pool = executor or ThreadPoolExecutor(max_workers=2)
    guard = GuardMiddleware(
        downstream,
        validator=validator if validator is not None else StubValidator(),
        identity_provider_factory=lambda: StubProvider(identity_outcome),
        allowed_hosts=ALLOWED_HOSTS,
        allowed_origins=ALLOWED_ORIGINS,
        mcp_allowed_clients=mcp_clients,
        executor=pool,
        request_timeout_s=timeout,
        audit_sink=sink,
        correlation_factory=lambda: "corr-fixed",
    )
    return guard, downstream, sink


def http_scope(headers: list[tuple[bytes, bytes]]) -> dict:
    return {"type": "http", "method": "POST", "path": "/mcp", "headers": headers, "state": {}}


async def call_app(app: Any, scope: dict) -> list[dict]:
    """Run the ASGI stack and collect the emitted response messages."""
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    await app(scope, receive, send)
    return messages


def response_of(messages: list[dict]) -> tuple[int, dict[str, list[bytes]], bytes]:
    """Return (status, headers by lower-case name, body bytes)."""
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    headers: dict[str, list[bytes]] = {}
    for name, value in start.get("headers") or []:
        headers.setdefault(name.decode("latin-1").lower(), []).append(value)
    return start["status"], headers, body


@pytest.mark.unit
class TestPassthrough:
    async def test_lifespan_scope_skips_the_guard(self) -> None:
        guard, downstream, sink = make_guard()
        await call_app(guard, {"type": "lifespan"})
        assert len(downstream.scopes) == 1
        assert downstream.scopes[0]["type"] == "lifespan"
        assert sink.records == []


@pytest.mark.unit
class TestSourceChecks:
    async def test_missing_host_is_421_before_credentials(self) -> None:
        validator = StubValidator()
        guard, downstream, sink = make_guard(validator)
        status, headers, body = response_of(await call_app(guard, http_scope(BEARER)))
        assert status == 421
        assert json.loads(body)["code"] == "HOST_FORBIDDEN"
        assert headers["x-coa-correlation-id"] == [b"corr-fixed"]
        assert validator.headers == []  # credentials never examined
        assert downstream.scopes == []
        assert sink.records[0]["reject_layer"] == LAYER_HOST_FORBIDDEN
        assert sink.records[0]["status"] == 421

    async def test_duplicate_host_headers_rejected(self) -> None:
        guard, _, _ = make_guard()
        scope = http_scope([(b"host", b"127.0.0.1:8901"), (b"host", b"127.0.0.1:8901")])
        status, _, body = response_of(await call_app(guard, scope))
        assert status == 421
        assert json.loads(body)["code"] == "HOST_FORBIDDEN"

    async def test_mismatched_host_port_rejected(self) -> None:
        guard, _, sink = make_guard()
        scope = http_scope([(b"host", b"127.0.0.1:9999")])
        status, _, _ = response_of(await call_app(guard, scope))
        assert status == 421
        assert sink.records[0]["detail"] == "host_mismatch"

    async def test_localhost_alias_accepted(self) -> None:
        guard, downstream, _ = make_guard()
        scope = http_scope([(b"host", b"localhost:8901"), *BEARER])
        await call_app(guard, scope)
        assert len(downstream.scopes) == 1

    async def test_disallowed_origin_rejected_even_without_token(self) -> None:
        validator = StubValidator()
        guard, downstream, sink = make_guard(validator)
        scope = http_scope([*GOOD_HOST, (b"origin", b"http://evil.example")])
        status, _, body = response_of(await call_app(guard, scope))
        assert status == 403
        assert json.loads(body)["code"] == "ORIGIN_FORBIDDEN"
        assert validator.headers == []
        assert sink.records[0]["reject_layer"] == LAYER_ORIGIN_FORBIDDEN

    async def test_duplicate_origin_headers_rejected(self) -> None:
        guard, _, _ = make_guard()
        origin = (b"origin", f"http://{HOST}:{PORT}".encode())
        scope = http_scope([*GOOD_HOST, origin, origin])
        status, _, body = response_of(await call_app(guard, scope))
        assert status == 403
        assert json.loads(body)["code"] == "ORIGIN_FORBIDDEN"

    async def test_approved_origin_passes_source_checks(self) -> None:
        guard, downstream, _ = make_guard()
        scope = http_scope([*GOOD_HOST, (b"origin", f"http://{HOST}:{PORT}".encode()), *BEARER])
        await call_app(guard, scope)
        assert len(downstream.scopes) == 1

    async def test_missing_origin_reaches_authentication(self) -> None:
        validator = StubValidator()
        guard, _, _ = make_guard(validator)
        status, _, body = response_of(await call_app(guard, http_scope(GOOD_HOST)))
        assert status == 401  # authentication stage, not origin
        assert json.loads(body)["code"] == "AUTHENTICATION_REQUIRED"
        assert validator.headers == []  # missing credential never reaches the validator


@pytest.mark.unit
class TestAuthentication:
    async def test_missing_authorization_is_401_with_challenge(self) -> None:
        guard, downstream, sink = make_guard()
        status, headers, body = response_of(await call_app(guard, http_scope(GOOD_HOST)))
        assert status == 401
        assert headers["www-authenticate"] == [b"Bearer"]
        payload = json.loads(body)
        assert payload["code"] == "AUTHENTICATION_REQUIRED"
        assert payload["correlationId"] == "corr-fixed"
        assert headers["x-coa-correlation-id"] == [b"corr-fixed"]
        assert sink.records[0]["reject_layer"] == LAYER_AUTH_FAILED
        assert downstream.scopes == []

    async def test_duplicate_authorization_headers_rejected_before_validator(self) -> None:
        validator = StubValidator()
        guard, _, _ = make_guard(validator)
        scope = http_scope([*GOOD_HOST, *BEARER, (b"authorization", b"Bearer second")])
        status, _, _ = response_of(await call_app(guard, scope))
        assert status == 401
        assert validator.headers == []

    async def test_invalid_token_maps_to_401(self) -> None:
        guard, downstream, sink = make_guard(StubValidator(LocalOidcError("token_expired")))
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 401
        assert json.loads(body)["code"] == "AUTHENTICATION_REQUIRED"
        assert sink.records[0]["detail"] == "token_expired"
        assert downstream.scopes == []

    async def test_key_dependency_fault_maps_to_503(self) -> None:
        guard, _, sink = make_guard(StubValidator(LocalOidcDependencyError("jwks_fetch_failed:down")))
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 503
        assert json.loads(body)["code"] == "SERVICE_UNAVAILABLE"
        assert sink.records[0]["reject_layer"] == LAYER_SERVICE_UNAVAILABLE

    async def test_web_client_token_rejected_for_mcp_route(self) -> None:
        validator = StubValidator(make_token(client_id="coa-local-api"))
        guard, _, sink = make_guard(validator)
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 401
        assert json.loads(body)["code"] == "AUTHENTICATION_REQUIRED"
        assert sink.records[0]["detail"] == "client_not_permitted_for_mcp"

    async def test_identity_denied_maps_to_403_namespace_unavailable(self) -> None:
        guard, _, _ = make_guard(StubValidator(), IdentityDeniedError("identity_not_bound"))
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 403
        assert json.loads(body)["code"] == "NAMESPACE_UNAVAILABLE"

    async def test_identity_dependency_fault_maps_to_503(self) -> None:
        guard, _, _ = make_guard(StubValidator(), OidcIdentityUnavailableError("binding_lookup_failed:down"))
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 503
        assert json.loads(body)["code"] == "SERVICE_UNAVAILABLE"

    async def test_identity_source_unavailable_maps_to_503(self) -> None:
        guard, _, _ = make_guard(StubValidator(), IdentityUnavailableError("cannot read trusted identity config"))
        status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
        assert status == 503
        assert json.loads(body)["code"] == "SERVICE_UNAVAILABLE"

    async def test_blocking_timeout_maps_to_503(self) -> None:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            guard, _, sink = make_guard(SlowValidator(), timeout=0.05, executor=pool)
            status, _, body = response_of(await call_app(guard, http_scope([*GOOD_HOST, *BEARER])))
            assert status == 503
            assert json.loads(body)["code"] == "SERVICE_UNAVAILABLE"
            assert sink.records[0]["detail"] == "authentication_timeout"
        finally:
            pool.shutdown(wait=False)


@pytest.mark.unit
class TestSuccessPath:
    async def test_identity_and_correlation_reach_request_state(self) -> None:
        guard, downstream, _ = make_guard()
        scope = http_scope([*GOOD_HOST, *BEARER])
        status, headers, body = response_of(await call_app(guard, scope))
        assert status == 200 and body == b"ok"
        assert headers["x-coa-correlation-id"] == [b"corr-fixed"]
        context = downstream.scopes[0]["state"][CALL_CONTEXT_KEY]
        assert context.identity.principal.user_id == "alice"
        assert context.correlation_id == "corr-fixed"

    async def test_token_namespaces_flow_into_identity(self) -> None:
        token = VerifiedAccessToken(
            issuer="i", subject="s", client_id="coa-local-mcp", audience="a", expires_at=1, namespaces=(RETAIL,)
        )
        guard, downstream, _ = make_guard(StubValidator(token))
        await call_app(guard, http_scope([*GOOD_HOST, *BEARER]))
        context = downstream.scopes[0]["state"][CALL_CONTEXT_KEY]
        assert context.identity.allows_namespace(RETAIL)
        assert not context.identity.allows_namespace("22222222-2222-4222-8222-222222222222")

    async def test_audit_records_never_contain_credentials(self) -> None:
        guard, _, sink = make_guard(StubValidator(LocalOidcError("signature_or_claims_rejected:boom")))
        await call_app(guard, http_scope([*GOOD_HOST, *BEARER]))
        raw = json.dumps(sink.records)
        assert "token-value" not in raw


@pytest.mark.unit
class TestHelpers:
    def test_loopback_host_acceptance(self) -> None:
        assert is_loopback_host("127.0.0.1")
        assert is_loopback_host("::1")
        assert is_loopback_host("localhost")
        assert not is_loopback_host("0.0.0.0")
        assert not is_loopback_host("::")
        assert not is_loopback_host("example.com")

    def test_allowed_hosts_include_localhost_alias_and_port(self) -> None:
        assert allowed_host_values("127.0.0.1", 8901) == frozenset({"127.0.0.1:8901", "localhost:8901"})
        assert allowed_host_values("::1", 8901) == frozenset({"[::1]:8901", "localhost:8901"})

    def test_port_80_allows_bare_host(self) -> None:
        assert "127.0.0.1" in allowed_host_values("127.0.0.1", 80)
        assert "localhost" in allowed_host_values("127.0.0.1", 80)

    def test_allowed_origins_are_loopback_urls(self) -> None:
        assert allowed_origin_values("127.0.0.1", 8901) == frozenset({"http://127.0.0.1:8901", "http://localhost:8901"})
