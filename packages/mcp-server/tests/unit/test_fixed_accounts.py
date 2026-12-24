# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for the loopback credential source and startup selection."""

import json
from pathlib import Path

import pytest
from coa_mcp.local_auth.fixed_accounts import FixedAccounts
from coa_mcp.local_auth.http_identity import build_http_identity
from coa_mcp.local_auth.oidc_token import LocalOidcError
from coa_mcp.local_query_serve import _AdmittedValidator
from coa_serve.local_query_app import AuthenticationRequired

QUERY_TOKEN = "q" * 32
VIEWER_TOKEN = "v" * 32


@pytest.fixture
def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"retail-query": QUERY_TOKEN, "retail-viewer": VIEWER_TOKEN}))
    return path


def test_fixed_bearers_select_only_configured_identity(accounts: Path) -> None:
    validator, provider = build_http_identity(
        oidc_config=None, trust_config=None, test_accounts=accounts, allowed_clients=frozenset({"coa-local-mcp"})
    )
    for token, user_id in ((QUERY_TOKEN, "retail-query"), (VIEWER_TOKEN, "retail-viewer")):
        principal = provider().resolve(validator.validate(f"Bearer {token}")).principal
        assert principal.user_id == user_id
        assert principal.email == ""
        assert not principal.groups


@pytest.mark.parametrize("header", ["", "Bearer retail-query", f"Bearer {QUERY_TOKEN} extra", f"Bearer {'x' * 32}"])
def test_invalid_bearer_is_rejected_by_both_contracts(accounts: Path, header: str) -> None:
    validator = FixedAccounts(accounts)
    with pytest.raises(LocalOidcError, match="invalid_test_bearer"):
        validator.validate(header)
    with pytest.raises(AuthenticationRequired, match="invalid_test_bearer"):
        _AdmittedValidator(validator).validate(header)


@pytest.mark.parametrize(
    "contents",
    [
        "{}",
        json.dumps({"retail-query": QUERY_TOKEN, "retail-viewer": QUERY_TOKEN}),
        json.dumps({"retail-query": QUERY_TOKEN, "retail-viewer": 42}),
        '{"retail-query": "value", "retail-query": "other", "retail-viewer": "value"}',
    ],
)
def test_invalid_file_fails_closed(accounts: Path, contents: str) -> None:
    accounts.write_text(contents)
    with pytest.raises(ValueError, match="test account"):
        FixedAccounts(accounts)


def test_oidc_and_fixed_mode_are_mutually_exclusive(accounts: Path) -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        build_http_identity(
            oidc_config=Path("oidc.json"),
            trust_config=None,
            test_accounts=accounts,
            allowed_clients=frozenset({"coa-local-mcp"}),
        )
