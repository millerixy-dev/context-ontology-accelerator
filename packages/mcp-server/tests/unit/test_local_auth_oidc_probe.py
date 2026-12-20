# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the loopback acceptance probe's fixed rejection order."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import jwt
import pytest
from coa_mcp.local_auth.oidc_binding import BindingUnavailableError
from coa_mcp.local_auth.oidc_config import IssuerConfig, TrustedOidcConfig
from coa_mcp.local_auth.oidc_probe import (
    LAYER_AUTH_FAILED,
    LAYER_CEDAR_DENIED,
    LAYER_IDENTITY_DENIED,
    LAYER_INVALID_REQUEST,
    LAYER_NAMESPACE_RESTRICTED,
    LAYER_SERVICE_UNAVAILABLE,
    VerifyProbe,
    VerifyProbeServer,
)
from coa_mcp.local_auth.oidc_token import JwksUnavailableError, LocalAccessTokenValidator
from coa_mcp.local_auth.service import SERVICE_UNAVAILABLE, Decision
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
AUDIENCE = "coa-local-api"
CLIENT = "coa-local-web"
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"


def _rsa_key(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return private, jwk


KEY_A = _rsa_key("kid-a")


def _claims(**overrides: object) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": "user-abc",
        "aud": AUDIENCE,
        "azp": CLIENT,
        "exp": int(time.time()) + 3600,
        "coa_token_use": "access",
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _bearer(claims: dict[str, Any] | None = None) -> str:
    token = jwt.encode(claims or _claims(), KEY_A[0], algorithm="RS256", headers={"kid": "kid-a"})
    return "Bearer " + token


class FetchOne:
    def __init__(self, sequence: list[dict[str, Any]] | None = None) -> None:
        self.calls = 0
        self.sequence = list(sequence or [])
        self.error: Exception | None = None

    def __call__(self) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.sequence:
            index = min(self.calls - 1, len(self.sequence) - 1)
            return self.sequence[index]
        return {"kid-a": jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(KEY_A[1]))}


class FakeBindingStore:
    def __init__(self, result: str | None = None, *, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    def resolve(self, *, issuer: str, subject: str) -> str | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class FakeService:
    def __init__(self, decision: Decision) -> None:
        self.decision = decision
        self.calls: list[tuple[str, str, str]] = []

    def require(self, identity: Any, action: str, domain: str, **kwargs: Any) -> Decision:
        self.calls.append((identity.user_id, action, domain))
        probe = kwargs.get("probe")
        if self.decision.allowed and probe is not None:
            probe(domain)
            return dataclasses.replace(self.decision, probe_calls=1)
        return self.decision


def _trust_config(tmp_path: Path, *, bob_enabled: bool = True) -> Path:
    payload = {
        "version": 1,
        "principals": {
            "bob": {"user_id": "bob", "email": "", "email_verified": False, "enabled": bob_enabled},
        },
        "groups": {},
    }
    path = tmp_path / "trust.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _probe(
    tmp_path: Path,
    *,
    bound: str | None = None,
    store_error: Exception | None = None,
    decision: Decision | None = None,
    trust_config: Path | None = None,
    namespaces: tuple[str, ...] | None = None,
    fetch: FetchOne | None = None,
) -> tuple[VerifyProbe, FakeService, FakeBindingStore, FetchOne]:
    fetch = fetch or FetchOne()
    store = FakeBindingStore(bound, error=store_error)
    service = FakeService(decision or Decision("NAMESPACE_UNAVAILABLE", False, [], []))
    trusted = TrustedOidcConfig(
        issuers=(IssuerConfig(issuer=ISSUER, jwks_uri=f"{ISSUER}/certs", clients=(CLIENT,), audience=AUDIENCE),)
    )
    validator = LocalAccessTokenValidator(trusted, clock=lambda: time.time())
    for authorizer in validator._authorizers.values():
        authorizer._fetch_local_keys = fetch  # type: ignore[method-assign]
    probe = VerifyProbe(
        validator=validator,
        authorization_service=service,  # type: ignore[arg-type]
        binding_store_factory=lambda: store,  # type: ignore[arg-type]
        identity_config_path=trust_config or _trust_config(tmp_path),
        allowed_namespaces=frozenset({RETAIL, LOGISTICS}),
    )
    return probe, service, store, fetch


class TestRejectionOrder:
    def test_invalid_uuid_stops_before_auth(self, tmp_path: Path) -> None:
        probe, service, store, fetch = _probe(tmp_path)
        status, _body, audit = probe.handle(authorization_header=None, raw_namespace_id="retail")
        assert status == 400
        assert audit.reject_layer == LAYER_INVALID_REQUEST
        assert fetch.calls == 0
        assert store.calls == 0
        assert service.calls == []

    def test_non_allowlisted_uuid_rejected(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        status, _body, audit = probe.handle(authorization_header=None, raw_namespace_id=str(uuid.uuid4()))
        assert status == 400
        assert audit.reject_layer == LAYER_INVALID_REQUEST

    def test_missing_header_is_401_without_binding_or_roles(self, tmp_path: Path) -> None:
        probe, service, store, fetch = _probe(tmp_path)
        status, _body, audit = probe.handle(authorization_header=None, raw_namespace_id=RETAIL)
        assert status == 401
        assert audit.reject_layer == LAYER_AUTH_FAILED
        assert audit.binding_reads == 0
        assert audit.base_reads == 0
        assert audit.probe_calls == 0
        assert store.calls == 0
        assert service.calls == []

    def test_garbage_token_is_401(self, tmp_path: Path) -> None:
        probe, service, store, _fetch = _probe(tmp_path)
        status, _body, audit = probe.handle(authorization_header="Bearer not-a-jwt", raw_namespace_id=RETAIL)
        assert status == 401
        assert audit.reject_layer == LAYER_AUTH_FAILED
        assert store.calls == 0
        assert service.calls == []

    def test_key_source_outage_is_503(self, tmp_path: Path) -> None:
        fetch = FetchOne()
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        probe, service, store, _ = _probe(tmp_path, fetch=fetch)
        status, _body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 503
        assert audit.reject_layer == LAYER_SERVICE_UNAVAILABLE
        assert store.calls == 0
        assert service.calls == []

    def test_unbound_identity_is_403_after_one_binding_read(self, tmp_path: Path) -> None:
        probe, service, store, _fetch = _probe(tmp_path)
        status, _body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 403
        assert audit.reject_layer == LAYER_IDENTITY_DENIED
        assert audit.binding_reads == 1
        assert store.calls == 1
        assert service.calls == []

    def test_disabled_principal_is_403(self, tmp_path: Path) -> None:
        probe, service, _store, _fetch = _probe(
            tmp_path, bound="bob", trust_config=_trust_config(tmp_path, bob_enabled=False)
        )
        status, _body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 403
        assert audit.reject_layer == LAYER_IDENTITY_DENIED
        assert service.calls == []

    def test_binding_unavailable_is_503(self, tmp_path: Path) -> None:
        probe, service, _store, _fetch = _probe(tmp_path, store_error=BindingUnavailableError("read failed"))
        status, _body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 503
        assert audit.reject_layer == LAYER_SERVICE_UNAVAILABLE
        assert service.calls == []

    def test_namespace_restriction_stops_before_roles(self, tmp_path: Path) -> None:
        probe, service, _store, _fetch = _probe(tmp_path, bound="bob")
        status, _body, audit = probe.handle(
            authorization_header=_bearer(_claims(namespaces=[LOGISTICS])), raw_namespace_id=RETAIL
        )
        assert status == 403
        assert audit.reject_layer == LAYER_NAMESPACE_RESTRICTED
        assert audit.base_reads == 0
        assert service.calls == []

    def test_cedar_denial_is_403_with_zero_probe(self, tmp_path: Path) -> None:
        decision = Decision("NAMESPACE_UNAVAILABLE", False, [], [], candidate_count=2, base_reads=3)
        probe, service, _store, _fetch = _probe(tmp_path, bound="bob", decision=decision)
        status, body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 403
        assert audit.reject_layer == LAYER_CEDAR_DENIED
        assert audit.candidate_reads == 2
        assert audit.base_reads == 3
        assert audit.probe_calls == 0
        assert len(service.calls) == 1
        assert service.calls[0] == ("bob", "viewOntology", RETAIL)
        assert body["principal_alias"] == "bob"
        assert body["namespace_id"] == RETAIL

    def test_service_unavailable_decision_is_503(self, tmp_path: Path) -> None:
        decision = Decision(SERVICE_UNAVAILABLE, False, [], [])
        probe, _service, _store, _fetch = _probe(tmp_path, bound="bob", decision=decision)
        status, _body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 503
        assert audit.reject_layer == LAYER_SERVICE_UNAVAILABLE

    def test_allowed_request_calls_probe_once(self, tmp_path: Path) -> None:
        decision = Decision("ALLOWED", True, [], [], candidate_count=1, base_reads=2)
        probe, service, _store, _fetch = _probe(tmp_path, bound="bob", decision=decision)
        status, body, audit = probe.handle(authorization_header=_bearer(), raw_namespace_id=RETAIL)
        assert status == 200
        assert body["decision"] == "allowed"
        assert audit.reject_layer == ""
        assert audit.probe_calls == 1
        assert len(service.calls) == 1

    def test_responses_never_echo_credentials(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        header = "Bearer not-a-jwt"
        status, body, audit = probe.handle(authorization_header=header, raw_namespace_id=RETAIL)
        serialized = json.dumps({"body": body, "audit": audit.__dict__})
        assert status == 401
        assert header not in serialized
        assert "eyJ" not in serialized

    def test_request_ids_unique(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        _s, _b, audit_one = probe.handle(authorization_header=None, raw_namespace_id=RETAIL)
        _s, _b, audit_two = probe.handle(authorization_header=None, raw_namespace_id=RETAIL)
        assert audit_one.request_id != audit_two.request_id


class TestHttpShell:
    def test_loopback_server_end_to_end(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        server = VerifyProbeServer(probe, port=0)
        base = f"http://127.0.0.1:{server.port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"{base}{'/'.join(['', '_verify', 'namespaces'])}/retail") as resp:
                assert resp.status == 400
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        duplicate = urllib.request.Request(f"{base}/_verify/namespaces/{RETAIL}")
        duplicate.add_header("Authorization", "Bearer x")
        duplicate.add_header("Authorization", "Bearer y")
        try:
            urllib.request.urlopen(duplicate)
            pytest.fail("duplicate header should fail")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        finally:
            server.shutdown()

    def test_rejects_non_loopback_bind(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        with pytest.raises(ValueError):
            VerifyProbeServer(probe, host="0.0.0.0")

    def test_audit_sink_receives_sanitized_records(self, tmp_path: Path) -> None:
        probe, _service, _store, _fetch = _probe(tmp_path)
        received: list[Any] = []
        server = VerifyProbeServer(probe, port=0, audit_sink=received.append)
        base = f"http://127.0.0.1:{server.port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with contextlib.suppress(urllib.error.HTTPError):  # rejected without credentials
                urllib.request.urlopen(f"{base}/_verify/namespaces/{RETAIL}")
        finally:
            server.shutdown()
        assert len(received) == 1
        audit = received[0]
        serialized = json.dumps(audit.__dict__)
        assert audit.status == 401
        assert audit.reject_layer == "authentication-failed"
        assert "Bearer" not in serialized and "eyJ" not in serialized
