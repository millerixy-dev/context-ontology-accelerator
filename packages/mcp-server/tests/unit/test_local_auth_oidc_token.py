# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for local access-token validation and the strict key cache."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import jwt
import pytest
import requests
from coa_mcp.local_auth import oidc_token
from coa_mcp.local_auth.oidc_config import IssuerConfig, TrustedOidcConfig
from coa_mcp.local_auth.oidc_token import (
    CachedJwksAuthorizer,
    JwksUnavailableError,
    LocalAccessTokenValidator,
    LocalOidcError,
    VerifiedAccessToken,
    _keys_from_document,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
ISSUER_2 = "http://127.0.0.1:8082/realms/coa-local-test"
AUDIENCE = "coa-local-api"
CLIENT_WEB = "coa-local-web"
CLIENT_MCP = "coa-local-mcp"
T = 1000.0

TRUSTED = TrustedOidcConfig(
    issuers=(
        IssuerConfig(
            issuer=ISSUER,
            jwks_uri=f"{ISSUER}/protocol/openid-connect/certs",
            clients=(CLIENT_WEB, CLIENT_MCP),
            audience=AUDIENCE,
        ),
    )
)


def _trusted_two_issuers() -> TrustedOidcConfig:
    return TrustedOidcConfig(
        issuers=(
            TRUSTED.issuers[0],
            IssuerConfig(
                issuer=ISSUER_2,
                jwks_uri=f"{ISSUER_2}/certs",
                clients=(CLIENT_WEB, CLIENT_MCP),
                audience=AUDIENCE,
            ),
        )
    )


def _rsa_key(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return private, jwk


KEY_A = _rsa_key("kid-a")
KEY_B = _rsa_key("kid-b")


def _sign(private: rsa.RSAPrivateKey, claims: dict[str, Any], kid: str = "kid-a") -> str:
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


def _claims(**overrides: object) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": "user-abc",
        "aud": AUDIENCE,
        "azp": CLIENT_WEB,
        "exp": int(time.time()) + 3600,
        "coa_token_use": "access",
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _bearer(private: rsa.RSAPrivateKey = KEY_A[0], claims: dict[str, Any] | None = None, kid: str = "kid-a") -> str:
    return "Bearer " + _sign(private, claims if claims is not None else _claims(), kid)


def _pub(key_and_jwk: tuple[rsa.RSAPrivateKey, dict[str, Any]]) -> Any:
    return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key_and_jwk[1]))


class FetchController:
    """Programmable JWKS fetch: counts calls, then yields key sets or faults."""

    def __init__(self, sequence: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.calls = 0
        self.sequence = list(sequence or [])
        self.error = error

    def __call__(self) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        index = min(self.calls - 1, len(self.sequence) - 1)
        return self.sequence[index] if self.sequence else {}


def _validator(
    fetch: FetchController | None = None,
    *,
    clock: Callable[[], float] | None = None,
    trusted: TrustedOidcConfig = TRUSTED,
) -> LocalAccessTokenValidator:
    validator = LocalAccessTokenValidator(trusted, clock=clock or (lambda: T))
    if fetch is not None:
        for authorizer in validator._authorizers.values():
            authorizer._fetch_local_keys = fetch  # type: ignore[method-assign]
    return validator


def _clock_state() -> dict[str, float]:
    return {"now": T}


class TestBearerExtraction:
    @pytest.mark.parametrize(
        "header", [None, "", "  ", "Token abc", "Bearer ", "Bearer   ", "Bearer tok en", "Bearer tok\n"]
    )
    def test_rejects_malformed_header(self, header: str | None) -> None:
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(header)

    def test_accepts_single_well_formed_bearer(self) -> None:
        result = _validator(_controller_one_key()).validate(_bearer())
        assert result.subject == "user-abc"


def _controller_one_key() -> FetchController:
    return FetchController(sequence=[{"kid-a": _pub(KEY_A)}])


class TestSignaturePath:
    def test_valid_token_returns_verified_claims(self) -> None:
        claims = _claims()
        result = _validator(_controller_one_key()).validate(_bearer(claims=claims))
        assert isinstance(result, VerifiedAccessToken)
        assert result.issuer == ISSUER
        assert result.client_id == CLIENT_WEB
        assert result.audience == AUDIENCE
        assert result.expires_at == int(claims["exp"])
        assert result.namespaces is None

    def test_wrong_key_signature_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(_bearer(private=KEY_B[0]))

    @pytest.mark.parametrize("header", ["Bearer not-a-jwt", "Bearer a.b.c"])
    def test_malformed_token_rejected(self, header: str) -> None:
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(header)

    def test_hs256_confusion_rejected(self) -> None:
        token = jwt.encode(_claims(), "symmetric-secret", algorithm="HS256", headers={"kid": "kid-a"})
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate("Bearer " + token)

    def test_untrusted_issuer_rejected_before_signature(self) -> None:
        claims = _claims(iss="http://10.0.0.9/realms/evil")
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(_bearer(claims=claims))

    def test_trailing_slash_issuer_normalizes_in_strict_check(self) -> None:
        claims = _claims(iss=ISSUER + "/")
        validator = _validator(_controller_one_key(), clock=lambda: T)
        result = validator._strict_check(claims, TRUSTED.issuers[0], None)
        assert result.issuer == ISSUER

    def test_id_token_shape_rejected(self) -> None:
        claims = _claims(aud=CLIENT_WEB, azp=CLIENT_WEB)
        claims.pop("coa_token_use")
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(_bearer(claims=claims))


class TestStrictClaims:
    """Zero-tolerance claim re-check, tested directly on the frozen clock.

    The native decode keeps a 30 second leeway against the real clock, so the
    T-29 boundary here proves the local re-check rejects tokens the native
    layer would still accept.
    """

    def _check(self, claims: dict[str, Any], now: float = T) -> VerifiedAccessToken:
        validator = _validator(_controller_one_key(), clock=lambda: now)
        return validator._strict_check(claims, TRUSTED.issuers[0], None)

    @pytest.mark.parametrize("exp", [T + 1, T + 10, T + 3600])
    def test_future_exp_passes(self, exp: float) -> None:
        assert self._check(_claims(exp=exp)).expires_at == int(exp)

    @pytest.mark.parametrize("exp", [T, T - 1, T - 29, T - 3600])
    def test_expired_and_boundary_exp_rejected(self, exp: float) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(exp=exp))

    def test_missing_exp_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(exp=None))

    @pytest.mark.parametrize("exp", ["1000", True])
    def test_non_numeric_exp_rejected(self, exp: object) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(exp=exp))

    def test_nbf_present_and_past_passes(self) -> None:
        assert self._check(_claims(nbf=T - 5)).subject == "user-abc"

    def test_nbf_exactly_now_passes(self) -> None:
        assert self._check(_claims(nbf=T)).subject == "user-abc"

    def test_nbf_future_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(nbf=T + 1))

    def test_single_value_audience_passes(self) -> None:
        assert self._check(_claims(aud=AUDIENCE)).audience == AUDIENCE

    def test_multi_value_audience_containing_target_passes(self) -> None:
        assert self._check(_claims(aud=[CLIENT_WEB, AUDIENCE])).audience == AUDIENCE

    def test_client_only_audience_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(aud=CLIENT_WEB))

    def test_missing_aud_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(aud=None))

    def test_non_string_audience_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(aud=42))

    def test_blank_multi_audience_entry_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(aud=[AUDIENCE, ""]))

    def test_missing_azp_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(azp=None))

    def test_unknown_client_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(azp="coa-rogue-client"))

    def test_allowed_clients_narrowing(self) -> None:
        validator = _validator(_controller_one_key())
        with pytest.raises(LocalOidcError):
            validator._strict_check(_claims(), TRUSTED.issuers[0], frozenset({CLIENT_MCP}))
        result = validator._strict_check(_claims(), TRUSTED.issuers[0], frozenset({CLIENT_WEB}))
        assert result.client_id == CLIENT_WEB

    def test_missing_token_use_rejected(self) -> None:
        claims = _claims()
        claims.pop("coa_token_use")
        with pytest.raises(LocalOidcError):
            self._check(claims)

    def test_wrong_token_use_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(coa_token_use="id"))

    def test_native_token_use_conflict_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(coa_token_use="access", token_use="id"))

    def test_matching_native_token_use_passes(self) -> None:
        assert self._check(_claims(token_use="access")).subject == "user-abc"

    def test_missing_sub_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(sub=None))

    def test_end_to_end_expired_token_rejected(self) -> None:
        claims = _claims(exp=int(time.time()) - 100)
        with pytest.raises(LocalOidcError):
            _validator(_controller_one_key()).validate(_bearer(claims=claims))


class TestKeyCache:
    def test_first_use_fetches_once_then_hits_cache(self) -> None:
        fetch = _controller_one_key()
        validator = _validator(fetch)
        validator.validate(_bearer())
        first_calls = fetch.calls
        validator.validate(_bearer())
        assert fetch.calls == first_calls

    def test_rotation_fetches_new_key(self) -> None:
        fetch = FetchController(sequence=[{"kid-a": _pub(KEY_A)}, {"kid-a": _pub(KEY_A), "kid-b": _pub(KEY_B)}])
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        clock_state["now"] = T + 10
        result = validator.validate(_bearer(private=KEY_B[0], kid="kid-b"))
        assert result.subject == "user-abc"
        assert fetch.calls == 2

    def test_retired_key_rejected_after_rotation(self) -> None:
        fetch = FetchController(sequence=[{"kid-a": _pub(KEY_A)}, {"kid-b": _pub(KEY_B)}])
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        clock_state["now"] = T + 10
        validator.validate(_bearer(private=KEY_B[0], kid="kid-b"))
        with pytest.raises(LocalOidcError):
            validator.validate(_bearer())

    def test_unknown_kid_after_successful_refresh_is_401(self) -> None:
        fetch = FetchController(sequence=[{"kid-a": _pub(KEY_A)}, {"kid-a": _pub(KEY_A)}])
        validator = _validator(fetch)
        validator.validate(_bearer())
        with pytest.raises(LocalOidcError):
            validator.validate(_bearer(private=KEY_B[0], kid="kid-unknown"))

    def test_valid_hit_survives_jwks_outage(self) -> None:
        fetch = _controller_one_key()
        validator = _validator(fetch)
        validator.validate(_bearer())
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        clock_state = _clock_state()
        validator2 = validator
        validator2._clock = lambda: clock_state["now"]  # type: ignore[assignment]
        for authorizer in validator2._authorizers.values():
            authorizer._clock = lambda: clock_state["now"]  # type: ignore[assignment]
        result = validator2.validate(_bearer())
        assert result.subject == "user-abc"
        calls_before = fetch.calls
        clock_state["now"] = T + 100
        validator2.validate(_bearer())
        assert fetch.calls == calls_before

    def test_expired_cache_with_outage_is_503(self) -> None:
        fetch = _controller_one_key()
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        clock_state["now"] = T + 400
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer())

    def test_rate_limited_expired_cache_stays_503_without_network(self) -> None:
        fetch = _controller_one_key()
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        clock_state["now"] = T + 400
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer())
        calls_after_first_failure = fetch.calls
        clock_state["now"] = T + 400.5
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer())
        assert fetch.calls == calls_after_first_failure

    def test_refresh_attempt_resumes_after_interval(self) -> None:
        fetch = _controller_one_key()
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        clock_state["now"] = T + 400
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer())
        clock_state["now"] = T + 401.5
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer())
        assert fetch.calls == 3

    def test_failed_refresh_does_not_extend_cache_life(self) -> None:
        fetch = FetchController(
            sequence=[{"kid-a": _pub(KEY_A)}, {"kid-a": _pub(KEY_A), "kid-b": _pub(KEY_B)}],
        )
        clock_state = _clock_state()
        validator = _validator(fetch, clock=lambda: clock_state["now"])
        validator.validate(_bearer())
        fetch.error = JwksUnavailableError("jwks_fetch_failed:down")
        clock_state["now"] = T + 301
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer(private=KEY_B[0], kid="kid-b"))
        clock_state["now"] = T + 301.5
        with pytest.raises(JwksUnavailableError):
            validator.validate(_bearer(private=KEY_B[0], kid="kid-b"))
        assert fetch.calls == 2
        fetch.error = None
        clock_state["now"] = T + 302.5
        result = validator.validate(_bearer(private=KEY_B[0], kid="kid-b"))
        assert result.subject == "user-abc"
        assert fetch.calls == 3

    def test_same_kid_across_issuers_is_isolated(self) -> None:
        fetch = FetchController(
            sequence=[
                {"kid-a": _pub(KEY_A)},
                {"kid-a": _pub(KEY_A)},
                {"kid-a": _pub(KEY_A)},
            ]
        )
        validator = _validator(fetch, trusted=_trusted_two_issuers())
        issuer_one = _claims(iss=ISSUER)
        issuer_two = _claims(iss=ISSUER_2)
        assert validator.validate(_bearer(claims=issuer_one)).issuer == ISSUER
        assert validator.validate(_bearer(claims=issuer_two)).issuer == ISSUER_2
        assert fetch.calls == 2


UUID_A = "00000000-0000-4000-8000-000000000001"
UUID_B = "00000000-0000-4000-8000-000000000002"


class TestNamespaceClaims:
    def _validate(self, claims: dict[str, Any]) -> VerifiedAccessToken:
        return _validator(_controller_one_key()).validate(_bearer(claims=claims))

    def test_missing_is_unrestricted(self) -> None:
        assert self._validate(_claims()).namespaces is None

    def test_empty_arrays_are_unrestricted(self) -> None:
        assert self._validate(_claims(namespaces=[])).namespaces is None

    def test_valid_uuid_set(self) -> None:
        result = self._validate(_claims(namespaces=[UUID_B, UUID_A]))
        assert result.namespaces == (UUID_A, UUID_B)

    def test_consistent_aliases_pass(self) -> None:
        result = self._validate(_claims(namespaces=[UUID_A], **{"custom:namespaces": [UUID_A]}))
        assert result.namespaces == (UUID_A,)

    def test_conflicting_aliases_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._validate(_claims(namespaces=[UUID_A], **{"custom:namespaces": [UUID_B]}))

    def test_non_uuid_member_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._validate(_claims(namespaces=["retail"]))

    def test_non_v4_uuid_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._validate(_claims(namespaces=["00000000-0000-1000-8000-000000000001"]))

    def test_non_string_member_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._validate(_claims(namespaces=[42]))

    def test_non_list_claim_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._validate(_claims(namespaces="retail"))


class TestRegisteredTokenUseClaim:
    """The access-use claim name and value are registered per trusted issuer entry."""

    def _entry(self) -> IssuerConfig:
        return IssuerConfig(
            issuer=ISSUER,
            jwks_uri=f"{ISSUER}/certs",
            clients=(CLIENT_WEB,),
            audience=AUDIENCE,
            token_use_claim="tokenType",
            token_use_value="access-token",
        )

    def _check(self, claims: dict[str, Any]) -> VerifiedAccessToken:
        entry = self._entry()
        validator = _validator(_controller_one_key(), trusted=TrustedOidcConfig(issuers=(entry,)))
        return validator._strict_check(claims, entry, None)

    def test_registered_claim_and_value_pass(self) -> None:
        assert self._check(_claims(coa_token_use=None, tokenType="access-token")).subject == "user-abc"

    def test_id_token_shape_is_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(coa_token_use=None, tokenType="id-token"))

    def test_fixed_claim_alone_does_not_satisfy_registered_entry(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(tokenType=None))

    def test_native_token_use_conflict_still_rejected(self) -> None:
        with pytest.raises(LocalOidcError):
            self._check(_claims(coa_token_use=None, tokenType="access-token", token_use="id"))


class _FakeResponse:
    def __init__(
        self, *, status_code: int = 200, payload: dict[str, Any] | None = None, redirect: bool = False
    ) -> None:
        self.status_code = status_code
        self.is_redirect = redirect
        self.is_permanent_redirect = False
        self._payload = payload if payload is not None else {"keys": [KEY_A[1]]}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class TestJwksFetchHardening:
    """The operator-configured key source is fetched without redirects and with a pinned trust anchor."""

    def _authorizer(self, ca_bundle: str | None = None) -> CachedJwksAuthorizer:
        return CachedJwksAuthorizer(
            entry=IssuerConfig(
                issuer=ISSUER,
                jwks_uri=f"{ISSUER}/certs",
                clients=(CLIENT_WEB,),
                audience=AUDIENCE,
                ca_bundle=ca_bundle,
            )
        )

    def test_fetch_pins_trust_anchor_and_blocks_redirects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: dict[str, Any] = {}

        def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
            captured.update(url=url, **kwargs)
            return _FakeResponse()

        monkeypatch.setattr(oidc_token.requests, "get", fake_get)
        keys = self._authorizer(ca_bundle="/etc/coa/ca.pem")._fetch_local_keys()
        assert set(keys) == {"kid-a"}
        assert captured["url"] == f"{ISSUER}/certs"
        assert captured["allow_redirects"] is False
        assert captured["verify"] == "/etc/coa/ca.pem"

    def test_loopback_entry_uses_default_verification(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: dict[str, Any] = {}

        def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
            captured.update(url=url, **kwargs)
            return _FakeResponse()

        monkeypatch.setattr(oidc_token.requests, "get", fake_get)
        self._authorizer()._fetch_local_keys()
        assert captured["verify"] is True
        assert captured["allow_redirects"] is False

    def test_redirect_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(oidc_token.requests, "get", lambda url, **kwargs: _FakeResponse(redirect=True))
        with pytest.raises(JwksUnavailableError, match="jwks_redirect_rejected"):
            self._authorizer()._fetch_local_keys()

    def test_certificate_failure_is_dependency_fault(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
            raise requests.exceptions.SSLError("certificate verify failed")

        monkeypatch.setattr(oidc_token.requests, "get", fake_get)
        with pytest.raises(JwksUnavailableError, match="jwks_fetch_failed"):
            self._authorizer(ca_bundle="/etc/coa/ca.pem")._fetch_local_keys()


class TestKeysFromDocument:
    def test_indexes_valid_entries(self) -> None:
        keys = _keys_from_document({"keys": [KEY_A[1], KEY_B[1]]})
        assert set(keys) == {"kid-a", "kid-b"}

    def test_skips_malformed_entries(self) -> None:
        keys = _keys_from_document({"keys": [{"kid": "bad"}, {"nope": 1}, KEY_A[1]]})
        assert set(keys) == {"kid-a"}

    @pytest.mark.parametrize("document", [None, {}, {"keys": "nope"}])
    def test_invalid_document_raises(self, document: object) -> None:
        with pytest.raises(JwksUnavailableError):
            _keys_from_document(document)

    def test_public_key_material_roundtrips(self) -> None:
        key = _keys_from_document({"keys": [KEY_A[1]]})["kid-a"]
        pem = key.public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        assert b"BEGIN PUBLIC KEY" in pem
