# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Identity contract tests: atomic save, per-request refresh, email binding, isolation."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from coa_mcp.local_auth.identity import (
    FileIdentityProvider,
    GroupRecord,
    IdentityUnavailableError,
    InMemoryIdentityProvider,
    PrincipalDisabledError,
    PrincipalIdentity,
    PrincipalRecord,
    TrustConfig,
    atomic_save,
    load_config,
    normalize_email,
    validate_config,
)


def _config() -> TrustConfig:
    return TrustConfig(
        principals={
            "alice": PrincipalRecord("alice", "Alice@Example.com", True),
            "bob": PrincipalRecord("bob", "", False),
        },
        groups={
            "retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"})),
            "disabled-group": GroupRecord("disabled-group", False, frozenset({"bob"})),
        },
    )


def test_atomic_save_restrictive_permissions_and_reload(tmp_path: Path):
    path = tmp_path / "trust.json"
    atomic_save(_config(), path)
    assert path.exists()
    assert not list(tmp_path.glob(".coa-auth-*"))
    if os.name != "nt":
        assert os.stat(path).st_mode & 0o077 == 0
    loaded = load_config(path)
    assert loaded.principals["alice"].email == "Alice@Example.com"


def test_email_normalization_and_plus_encoding_key():
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"
    assert validate_config(TrustConfig(principals={"a": PrincipalRecord("a", "foo+1@example.com", True)})) == []


def test_verified_email_key_conflict_rejected():
    config = TrustConfig(
        principals={
            "a": PrincipalRecord("a", "same@example.com", True),
            "b": PrincipalRecord("b", "  SAME@example.com ", True),
        }
    )
    assert any("principal_key_conflict" in e for e in validate_config(config))


def test_user_id_and_email_key_collision_rejected():
    # principal id "x" and another principal's verified email "x" would both map to User::x
    config = TrustConfig(
        principals={
            "theuser": PrincipalRecord("theuser", "x", True),
            "x": PrincipalRecord("x", "", False),
        }
    )
    assert any("principal_key_conflict" in e for e in validate_config(config))


def test_unverified_email_does_not_participate_in_binding():
    config = TrustConfig(
        principals={
            "a": PrincipalRecord("a", "shared@example.com", False),
            "b": PrincipalRecord("b", "shared@example.com", False),
        }
    )
    assert validate_config(config) == []


def test_corrupt_config_raises_identity_unavailable(tmp_path: Path):
    path = tmp_path / "trust.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(IdentityUnavailableError):
        load_config(path)


def test_provider_refreshes_config_each_request(tmp_path: Path):
    path = tmp_path / "trust.json"
    config = _config()
    atomic_save(config, path)
    provider = FileIdentityProvider(path, "bob")
    assert "retail-stewards" in provider.resolve().groups
    # remove group membership and reload on next request
    config.groups["retail-stewards"] = GroupRecord("retail-stewards", True, frozenset())
    atomic_save(config, path)
    assert "retail-stewards" not in provider.resolve().groups
    # disable group
    config.groups["retail-stewards"] = GroupRecord("retail-stewards", False, frozenset({"bob"}))
    atomic_save(config, path)
    assert "retail-stewards" not in provider.resolve().groups


def test_disabled_principal_raises_before_grant_read(tmp_path: Path):
    path = tmp_path / "trust.json"
    config = TrustConfig(principals={"bob": PrincipalRecord("bob", enabled=False)})
    atomic_save(config, path)
    with pytest.raises(PrincipalDisabledError):
        FileIdentityProvider(path, "bob").resolve()


def test_concurrent_requests_keep_identity_isolated():
    config = _config()
    alice = InMemoryIdentityProvider(config, "alice")
    bob = InMemoryIdentityProvider(config, "bob")

    def resolve(provider: InMemoryIdentityProvider) -> PrincipalIdentity:
        return provider.resolve()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(resolve, [alice, bob] * 20))
    for index, identity in enumerate(results):
        if index % 2 == 0:
            assert identity.user_id == "alice" and identity.email == "alice@example.com"
            assert identity.groups == ()
        else:
            assert identity.user_id == "bob" and identity.email == ""
            assert identity.groups == ("retail-stewards",)
