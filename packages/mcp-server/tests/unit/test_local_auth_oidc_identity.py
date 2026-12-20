# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for request identity resolution bridging OIDC and Cedar."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from coa_mcp.local_auth.identity import IdentityUnavailableError
from coa_mcp.local_auth.oidc_binding import (
    BindingStore,
    BindingUnavailableError,
)
from coa_mcp.local_auth.oidc_identity import (
    IdentityDeniedError,
    OidcIdentityProvider,
)
from coa_mcp.local_auth.oidc_token import VerifiedAccessToken

ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
ISSUER_2 = "http://127.0.0.1:8082/realms/coa-local-test"
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"


def _conditional_failure() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "the conditional request failed"}},
        "PutItem",
    )


def _missing_table() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "Requested resource not found"}},
        "GetItem",
    )


class FakeBindingDAO:
    """Minimal DAO stand-in for binding reads with controllable faults."""

    def __init__(
        self, items: dict[tuple[str, str], dict[str, str]] | None = None, *, missing_table: bool = False
    ) -> None:
        self.items = dict(items or {})
        self.missing_table = missing_table
        self.delay_s = 0.0

    def put(self, item: dict[str, str], *, condition: object = None, auto_timestamp: bool = True) -> None:
        key = (item["PK"], item["SK"])
        if condition is not None and key in self.items:
            raise _conditional_failure()
        self.items[key] = dict(item)

    def get(
        self,
        key: dict[str, str],
        *,
        consistent_read: bool = False,
        raise_on_missing_table: bool = False,
        projection: list[str] | None = None,
    ) -> dict[str, str] | None:
        del raise_on_missing_table
        if self.missing_table:
            raise _missing_table()
        if self.delay_s:
            time.sleep(self.delay_s)
        return self.items.get((key["PK"], key["SK"]))


def _row(issuer: str, subject: str, principal: str) -> dict[str, str]:
    return {"PK": issuer, "SK": subject, "principal_id": principal, "bound_by": "op", "createdAt": "t"}


def _token(**overrides: object) -> VerifiedAccessToken:
    values: dict[str, Any] = {
        "issuer": ISSUER,
        "subject": "user-abc",
        "client_id": "coa-local-web",
        "audience": "coa-local-api",
        "expires_at": 1900000000,
        "namespaces": None,
    }
    values.update(overrides)
    return VerifiedAccessToken(**values)  # type: ignore[arg-type]


def _trust_config_path(tmp_path: Path, *, alice_enabled: bool = True) -> Path:
    payload = {
        "version": 1,
        "principals": {
            "bob": {"user_id": "bob", "email": "bob@example.com", "email_verified": True, "enabled": True},
            "alice": {"user_id": "alice", "email": "", "email_verified": False, "enabled": alice_enabled},
        },
        "groups": {
            "retail-stewards": {
                "name": "retail-stewards",
                "enabled": True,
                "members": ["bob"],
            },
            "logistics-stewards": {
                "name": "logistics-stewards",
                "enabled": True,
                "members": ["alice"],
            },
        },
    }
    path = tmp_path / "coa-auth-trust.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _provider(
    tmp_path: Path,
    items: dict[tuple[str, str], dict[str, str]] | None = None,
    *,
    missing_table: bool = False,
    identity_config: Path | None = None,
) -> OidcIdentityProvider:
    dao = FakeBindingDAO(items, missing_table=missing_table)
    return OidcIdentityProvider(
        binding_store_factory=lambda: BindingStore(dao),  # type: ignore[arg-type]
        identity_config_path=identity_config or _trust_config_path(tmp_path),
    )


class TestResolve:
    def test_bound_enabled_principal_resolves(self, tmp_path: Path) -> None:
        provider = _provider(tmp_path, {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob")})
        identity = provider.resolve(_token(namespaces=(RETAIL,)))
        assert identity.principal.user_id == "bob"
        assert identity.principal.groups == ("retail-stewards",)
        assert identity.principal.email == "bob@example.com"
        assert identity.namespaces == (RETAIL,)
        assert identity.allows_namespace(RETAIL) is True
        assert identity.allows_namespace(LOGISTICS) is False

    def test_unrestricted_token_allows_any_namespace(self, tmp_path: Path) -> None:
        provider = _provider(tmp_path, {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob")})
        identity = provider.resolve(_token())
        assert identity.allows_namespace(LOGISTICS) is True

    def test_unbound_identity_denied(self, tmp_path: Path) -> None:
        with pytest.raises(IdentityDeniedError):
            _provider(tmp_path).resolve(_token())

    def test_other_issuer_same_subject_does_not_borrow(self, tmp_path: Path) -> None:
        provider = _provider(tmp_path, {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob")})
        with pytest.raises(IdentityDeniedError):
            provider.resolve(_token(issuer=ISSUER_2))

    def test_disabled_principal_denied(self, tmp_path: Path) -> None:
        provider = _provider(
            tmp_path,
            {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "alice")},
            identity_config=_trust_config_path(tmp_path, alice_enabled=False),
        )
        with pytest.raises(IdentityDeniedError):
            provider.resolve(_token())

    def test_removed_principal_denied(self, tmp_path: Path) -> None:
        path = _trust_config_path(tmp_path)
        provider = _provider(tmp_path, {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "ghost")}, identity_config=path)
        with pytest.raises(IdentityDeniedError):
            provider.resolve(_token())

    def test_binding_store_unavailable_propagates(self, tmp_path: Path) -> None:
        provider = _provider(tmp_path, missing_table=True)
        with pytest.raises(BindingUnavailableError):
            provider.resolve(_token())

    def test_missing_trusted_config_is_unavailable(self, tmp_path: Path) -> None:
        provider = _provider(
            tmp_path,
            {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob")},
            identity_config=tmp_path / "absent.json",
        )
        with pytest.raises(IdentityUnavailableError):
            provider.resolve(_token())

    def test_request_identity_is_immutable(self, tmp_path: Path) -> None:
        provider = _provider(tmp_path, {(ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob")})
        identity = provider.resolve(_token(namespaces=(RETAIL,)))
        with pytest.raises(Exception):  # noqa: B017  # frozen dataclass raises
            identity.namespaces = (LOGISTICS,)  # type: ignore[misc]


class TestConcurrency:
    def test_interleaved_principals_stay_isolated(self, tmp_path: Path) -> None:
        dao = FakeBindingDAO(
            {
                (ISSUER, "user-abc"): _row(ISSUER, "user-abc", "bob"),
                (ISSUER, "user-xyz"): _row(ISSUER, "user-xyz", "alice"),
            }
        )
        dao.delay_s = 0.01
        provider = OidcIdentityProvider(
            binding_store_factory=lambda: BindingStore(dao),  # type: ignore[arg-type]
            identity_config_path=_trust_config_path(tmp_path),
        )
        results: dict[str, str] = {}
        errors: list[Exception] = []

        def worker(token: VerifiedAccessToken) -> None:
            try:
                results[token.subject] = provider.resolve(token).principal.user_id
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(_token(subject="user-abc"),)),
            threading.Thread(target=worker, args=(_token(subject="user-xyz"),)),
            threading.Thread(target=worker, args=(_token(subject="user-abc"),)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors
        assert results == {"user-abc": "bob", "user-xyz": "alice"}
