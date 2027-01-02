# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the trusted OIDC issuer configuration boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from coa_mcp.local_auth.oidc_config import (
    DEFAULT_TOKEN_USE_CLAIM,
    DEFAULT_TOKEN_USE_VALUE,
    IssuerConfig,
    TrustedConfigError,
    load_trusted_config,
)

LOOPBACK_ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
HTTPS_ISSUER = "https://sso.example.internal"


def _entry(**overrides: object) -> IssuerConfig:
    fields: dict[str, object] = {
        "issuer": LOOPBACK_ISSUER,
        "jwks_uri": f"{LOOPBACK_ISSUER}/protocol/openid-connect/certs",
        "clients": ("coa-local-web", "coa-local-mcp"),
        "audience": "coa-local-api",
    }
    fields.update(overrides)
    return IssuerConfig(**fields)  # type: ignore[arg-type]


def _write_config(path: Path, issuers: list[dict[str, object]]) -> Path:
    path.write_text(json.dumps({"version": 1, "issuers": issuers}), encoding="utf-8")
    return path


class TestLoopbackMode:
    def test_existing_loopback_entry_stays_valid(self) -> None:
        assert _entry().validate() == []

    def test_remote_http_issuer_rejected(self) -> None:
        assert "issuer_not_loopback" in _entry(issuer="http://10.0.0.9/realms/x").validate()

    def test_https_without_trust_anchor_rejected(self) -> None:
        errors = _entry(issuer=HTTPS_ISSUER, jwks_uri=f"{HTTPS_ISSUER}/.well-known/jwks").validate()
        assert "issuer_not_loopback" in errors
        assert "jwks_uri_not_loopback" in errors

    def test_jwks_uri_extra_components_rejected(self) -> None:
        assert "jwks_uri_extra_components" in _entry(jwks_uri=f"{LOOPBACK_ISSUER}/certs?x=1").validate()


class TestExplicitHttpsMode:
    def test_trusted_anchor_accepts_https_endpoints(self, tmp_path: Path) -> None:
        anchor = tmp_path / "ca.pem"
        anchor.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        entry = _entry(issuer=HTTPS_ISSUER, jwks_uri=f"{HTTPS_ISSUER}/.well-known/jwks", ca_bundle=str(anchor))
        assert entry.validate() == []

    def test_missing_anchor_file_rejected(self, tmp_path: Path) -> None:
        entry = _entry(
            issuer=HTTPS_ISSUER,
            jwks_uri=f"{HTTPS_ISSUER}/.well-known/jwks",
            ca_bundle=str(tmp_path / "absent.pem"),
        )
        assert "ca_bundle_not_found" in entry.validate()

    def test_anchor_does_not_permit_plain_http(self, tmp_path: Path) -> None:
        anchor = tmp_path / "ca.pem"
        anchor.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        errors = _entry(ca_bundle=str(anchor)).validate()
        assert "issuer_not_loopback" in errors
        assert "jwks_uri_not_loopback" in errors

    def test_mixed_endpoints_rejected(self, tmp_path: Path) -> None:
        anchor = tmp_path / "ca.pem"
        anchor.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        entry = _entry(issuer=HTTPS_ISSUER, jwks_uri=f"{LOOPBACK_ISSUER}/certs", ca_bundle=str(anchor))
        assert "jwks_uri_not_loopback" in entry.validate()


class TestTokenUseRegistration:
    def test_defaults_are_the_fixed_local_claim(self) -> None:
        entry = _entry()
        assert entry.token_use_claim == DEFAULT_TOKEN_USE_CLAIM
        assert entry.token_use_value == DEFAULT_TOKEN_USE_VALUE

    @pytest.mark.parametrize("field", ["token_use_claim", "token_use_value"])
    def test_blank_registration_rejected(self, field: str) -> None:
        assert f"{field}_blank" in _entry(**{field: ""}).validate()

    def test_registered_claim_serialized_and_reloaded(self) -> None:
        entry = _entry(token_use_claim="tokenType", token_use_value="access-token")
        assert entry.to_dict()["token_use_claim"] == "tokenType"
        assert IssuerConfig.from_dict(entry.to_dict()) == entry

    def test_defaults_are_omitted_from_serialization(self) -> None:
        assert _entry().to_dict() == {
            "issuer": LOOPBACK_ISSUER,
            "jwks_uri": f"{LOOPBACK_ISSUER}/protocol/openid-connect/certs",
            "clients": ["coa-local-web", "coa-local-mcp"],
            "audience": "coa-local-api",
        }

    @pytest.mark.parametrize("field", ["token_use_claim", "token_use_value", "ca_bundle"])
    def test_non_string_registration_rejected(self, field: str) -> None:
        data = _entry().to_dict()
        data[field] = 42
        with pytest.raises(TrustedConfigError):
            IssuerConfig.from_dict(data)


class TestLoadTrustedConfig:
    def test_old_config_file_loads(self, tmp_path: Path) -> None:
        path = _write_config(tmp_path / "oidc.json", [_entry().to_dict()])
        assert load_trusted_config(path).issuers[0].issuer == LOOPBACK_ISSUER

    def test_untrusted_https_file_is_refused_at_startup(self, tmp_path: Path) -> None:
        path = _write_config(
            tmp_path / "oidc.json",
            [_entry(issuer=HTTPS_ISSUER, jwks_uri=f"{HTTPS_ISSUER}/.well-known/jwks").to_dict()],
        )
        with pytest.raises(TrustedConfigError, match="issuer_not_loopback"):
            load_trusted_config(path)
