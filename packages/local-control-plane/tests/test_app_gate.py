# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Gate tests: the per-request order from Host check to modeled response.

The gate is exercised through the real ASGI app with a fake validator, fake
identity provider and a recording operation runner, so the tests pin the order
(404/405 before credentials, 401 before any binding read, 403 identity before
Cedar) and the response headers (no-store, request id, error type).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from coa_local_control_plane.app import GateServices, LocalApiApp
from coa_local_control_plane.auditing import AuditLog
from coa_local_control_plane.config import LocalApiSettings
from coa_local_control_plane.contract import build_route_table
from coa_local_control_plane.handlers import OperationError, OperationResult
from coa_mcp.local_auth.oidc_token import LocalOidcError
from conftest import R
from starlette.testclient import TestClient as StarletteTestClient

WEB_ORIGIN = "http://127.0.0.1:8911"
API_HOSTPORT = "127.0.0.1:8912"

REPO_ROOT = None  # set lazily; the contract tests cover the real spec


def _settings(**overrides: Any) -> LocalApiSettings:
    from pathlib import Path

    values: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 8912,
        "web_origin": WEB_ORIGIN,
        "web_client_id": "coa-local-web",
        "api_audience": "coa-local-api",
        "oidc_config_path": Path("/tmp/oidc.json"),
        "trust_config_path": Path("/tmp/trust.json"),
        "namespaces_table": "ns-test",
        "openapi_dir": Path("/tmp/openapi"),
    }
    values.update(overrides)
    return LocalApiSettings(**values)


class FakeValidator:
    """Programmatic bearer validation outcome."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls = 0

    def validate(self, header: str | None) -> Any:
        self.calls += 1
        outcome = self.outcome
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeIdentityProvider:
    """Programmatic identity resolution outcome."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def resolve(self, verified: Any) -> Any:
        outcome = self.outcome
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class RecordingRunner:
    """Record gate inputs and return a canned result or error."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self.outcome
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _Sink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


def _bindings(management: bool = False):
    from pathlib import Path

    openapi_dir = Path(__file__).resolve().parents[3] / "smithy-generated" / "openapi" / "openapi"
    return build_route_table(openapi_dir, management=management)


def _client(
    validator: FakeValidator,
    identity: FakeIdentityProvider,
    runner: RecordingRunner,
    settings: LocalApiSettings | None = None,
    management: bool = False,
) -> tuple[StarletteTestClient, _Sink]:
    sink = _Sink()
    services = GateServices(
        validator=validator,
        identity_provider=identity,
        bindings=_bindings(management),
        operation_runner=runner,
        audit=AuditLog(sink),
    )
    app = LocalApiApp(settings or _settings(), services)
    return StarletteTestClient(app, base_url=f"http://{API_HOSTPORT}"), sink


def _verified(client_id: str = "coa-local-web") -> Any:
    from coa_mcp.local_auth.oidc_token import VerifiedAccessToken

    return VerifiedAccessToken(
        issuer="http://127.0.0.1:8081/realms/coa-local-test",
        subject="sub-123",
        client_id=client_id,
        audience="coa-local-api",
        expires_at=4102444800,
        namespaces=None,
    )


def _request_identity(user_id: str = "bob") -> Any:
    from coa_mcp.local_auth.identity import PrincipalIdentity
    from coa_mcp.local_auth.oidc_identity import RequestIdentity

    return RequestIdentity(principal=PrincipalIdentity(user_id=user_id), namespaces=None)


def _ok_result() -> OperationResult:
    return OperationResult(
        status=200, body={"grants": []}, counters={"candidate_reads": 0, "base_reads": 0, "review_skipped": 0}
    )


# ---------------------------------------------------------------------------
# Route resolution before credentials


def test_unregistered_path_404_without_credential_work():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/not-a-route", headers={"Host": API_HOSTPORT})
    assert response.status_code == 404
    assert validator.calls == 0
    assert runner.calls == []


def test_registered_path_wrong_method_405_with_allow():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.post("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 405
    assert response.headers.get("Allow") == "GET"
    assert validator.calls == 0
    # HEAD is not automatically open either.
    response = client.head("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 405


def test_wrong_host_rejected_before_credentials():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": "evil.example.com:8912"})
    assert response.status_code == 403
    assert validator.calls == 0


def test_wrong_origin_rejected():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT, "Origin": "http://evil.example.com"})
    assert response.status_code == 403
    assert validator.calls == 0


def test_matching_origin_accepted():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT, "Origin": WEB_ORIGIN})
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Credentials


@pytest.mark.parametrize(
    "outcome",
    [
        None,  # missing header raises LocalOidcError inside validate
    ],
)
def test_missing_bearer_401_challenge(outcome):
    from coa_mcp.local_auth.oidc_token import LocalOidcError

    validator = FakeValidator(LocalOidcError("missing_bearer"))
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 401
    assert response.headers.get("WWW-Authenticate") == "Bearer"
    assert sink.records[0]["reason"] == "authentication-failed"
    assert sink.records[0]["subject"] == ""
    assert response.headers.get("Cache-Control") == "no-store"
    assert runner.calls == []


def test_non_web_client_rejected_401():
    validator = FakeValidator(_verified(client_id="coa-local-mcp"))
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 401
    assert runner.calls == []


def test_jwks_unavailable_503():
    from coa_mcp.local_auth.oidc_token import JwksUnavailableError

    validator = FakeValidator(JwksUnavailableError("jwks_fetch_failed"))
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 503
    assert response.headers.get("X-Amzn-ErrorType") == "ServiceUnavailableError"
    assert sink.records[0]["stage"] == "identity"


# ---------------------------------------------------------------------------
# Identity


def test_unbound_identity_403_zero_operation_calls():
    from coa_mcp.local_auth.oidc_identity import IdentityDeniedError

    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(IdentityDeniedError("identity_not_bound")), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 403
    assert sink.records[0]["reason"] == "identity-denied"
    assert runner.calls == []


def test_binding_store_failure_503():
    from coa_mcp.local_auth.oidc_binding import BindingUnavailableError

    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(BindingUnavailableError("binding read failed")), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 503
    assert sink.records[0]["stage"] == "identity"


# ---------------------------------------------------------------------------
# Operation execution and error model


def test_success_carries_no_store_and_request_id():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 200
    assert response.headers.get("Cache-Control") == "no-store"
    assert response.headers.get("x-amzn-requestid")
    assert runner.calls[0]["request_identity"].principal.user_id == "bob"
    assert runner.calls[0]["binding"].operation_id == "ListPlatformRoles"


def test_operation_error_403_maps_to_access_denied():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(OperationError(status=403, reason="cedar-denied", message="Access denied."))
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 403
    assert response.headers.get("X-Amzn-ErrorType") == "AccessDeniedError"
    assert sink.records[0]["reason"] == "cedar-denied"
    assert response.json() == {"message": "Access denied."}


def test_operation_error_400_maps_to_validation_error():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(
        OperationError(status=400, reason="invalid-request", message="maxResults must be an integer.")
    )
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/principals/me/grants", headers={"Host": API_HOSTPORT})
    assert response.status_code == 400
    assert response.headers.get("X-Amzn-ErrorType") == "ValidationError"


def test_operation_error_404_keeps_role_not_found_in_audit_only():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(OperationError(status=404, reason="role-not-found", message="Role not found"))
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get(f"/namespaces/{R}/roles/data-analyst", headers={"Host": API_HOSTPORT})
    assert response.status_code == 404
    assert sink.records[0]["reason"] == "role-not-found"
    assert response.headers.get("X-Amzn-ErrorType") == "NotFoundError"
    assert response.json() == {"message": "Role not found"}


def test_operation_error_503_names_service_unavailable():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(
        OperationError(status=503, reason="service-unavailable", message="backend", stage="grants")
    )
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get("/roles", headers={"Host": API_HOSTPORT})
    assert response.status_code == 503
    assert response.headers.get("X-Amzn-ErrorType") == "ServiceUnavailableError"
    assert sink.records[0]["stage"] == "grants"


def test_path_params_reach_the_runner():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.get(f"/namespaces/{R}/roles/data-analyst", headers={"Host": API_HOSTPORT})
    assert response.status_code == 200
    assert runner.calls[0]["path_params"] == {"namespaceId": R, "roleId": "data-analyst"}


def test_audit_records_are_sanitized():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity("bob")), runner)
    client.get("/roles", headers={"Host": API_HOSTPORT})
    record = sink.records[0]
    assert record["subject"] == "bob"
    assert record["operation"] == "ListPlatformRoles"
    assert record["status"] == 200
    assert record["request_id"] and record["path_template"] == "/roles"
    serialized = json.dumps(record)
    assert "token" not in serialized.lower() or '"authorization"' not in serialized
    # The record never carries a bearer token, cursor or email value.
    assert "Bearer" not in serialized and "@" not in serialized


# ---------------------------------------------------------------------------
# Management extension: method-aware routing, POST body, replay header

_CREATE_BODY = {
    "name": "sales",
    "displayName": "Sales",
    "description": "Q3 revenue",
    "owner": "owner@example.com",
    "language": "en",
    "clientToken": "token-1",
}


def _created_result() -> OperationResult:
    return OperationResult(
        status=201,
        body={"namespace": {"namespaceId": "44444444-4444-4444-8444-444444444444", "name": "sales"}},
        headers={"X-Idempotent-Replay": "true"},
    )


def test_disabled_mode_post_namespaces_is_405_allow_get_with_zero_writes():
    """Profile-only mode: the create route is not registered, 405 precedes credentials."""
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner)
    response = client.post("/namespaces", json=_CREATE_BODY, headers={"Host": API_HOSTPORT})
    assert response.status_code == 405
    assert response.headers.get("Allow") == "GET"
    assert validator.calls == 0
    assert runner.calls == []
    # No modeled error type drift: 405 stays a plain method rejection.
    assert response.headers.get("X-Amzn-ErrorType") is None


def test_enabled_mode_advertises_both_methods_on_405():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.delete("/namespaces", headers={"Host": API_HOSTPORT})
    assert response.status_code == 405
    assert response.headers.get("Allow") == "GET, POST"
    # A detail path registered only for GET keeps listing GET alone.
    response = client.post(f"/namespaces/{R}", headers={"Host": API_HOSTPORT})
    assert response.status_code == 405
    assert response.headers.get("Allow") == "GET"


def test_enabled_mode_post_dispatches_parsed_body_and_replay_header():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, sink = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.post("/namespaces", json=_CREATE_BODY, headers={"Host": API_HOSTPORT})
    assert response.status_code == 201
    assert response.headers.get("X-Idempotent-Replay") == "true"
    assert response.headers.get("x-amzn-requestid")
    call = runner.calls[0]
    assert call["binding"].operation_id == "CreateNamespace"
    assert call["body"] == _CREATE_BODY
    assert call["path_params"] == {}
    record = sink.records[0]
    assert record["operation"] == "CreateNamespace"
    assert record["status"] == 201


def test_enabled_mode_get_namespace_dispatches_path_params():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_ok_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    ns_id = "44444444-4444-4444-8444-444444444444"
    response = client.get(f"/namespaces/{ns_id}", headers={"Host": API_HOSTPORT})
    assert response.status_code == 200
    call = runner.calls[0]
    assert call["binding"].operation_id == "GetNamespace"
    assert call["path_params"] == {"namespaceId": ns_id}
    assert call["body"] is None


def test_enabled_mode_missing_body_is_native_400():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.post("/namespaces", headers={"Host": API_HOSTPORT})
    assert response.status_code == 400
    assert response.json() == {"message": "Request body is required"}
    assert runner.calls == []


def test_enabled_mode_invalid_json_is_native_400():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.post(
        "/namespaces",
        content=b"{not-json",
        headers={"Host": API_HOSTPORT, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json() == {"message": "Invalid JSON in request body"}
    assert runner.calls == []


def test_enabled_mode_credentials_precede_body_parsing():
    """An unauthenticated POST with a broken body is 401, not 400: auth first."""
    validator = FakeValidator(LocalOidcError("bad token"))
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.post("/namespaces", content=b"{not-json", headers={"Host": API_HOSTPORT})
    assert response.status_code == 401
    assert runner.calls == []


def test_enabled_mode_non_object_json_reaches_the_runner_for_model_validation():
    """Native parity: any parsed JSON value goes to the processor, which models it."""
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    response = client.post(
        "/namespaces", content=b"[1,2,3]", headers={"Host": API_HOSTPORT, "Content-Type": "application/json"}
    )
    assert response.status_code == 201
    assert runner.calls[0]["body"] == [1, 2, 3]


def test_enabled_mode_oversized_body_refused_before_parse():
    validator = FakeValidator(_verified())
    runner = RecordingRunner(_created_result())
    client, _ = _client(validator, FakeIdentityProvider(_request_identity()), runner, management=True)
    huge = b'{"pad": "' + b"x" * (1024 * 1024 + 1) + b'"}'
    response = client.post("/namespaces", content=huge, headers={"Host": API_HOSTPORT})
    assert response.status_code == 400
    assert runner.calls == []
