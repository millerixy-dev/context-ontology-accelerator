# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixed bearer credentials for explicitly configured loopback test servers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from secrets import compare_digest

from .identity import PrincipalIdentity
from .oidc_identity import RequestIdentity
from .oidc_token import LocalOidcError

TEST_ACCOUNTS = frozenset({"retail-query", "retail-viewer"})
TEST_CLIENT_ID = "coa-local-mcp"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,}")


@dataclass(frozen=True)
class FixedAccountToken:
    """Identity selected by a configured credential, with no embedded grants."""

    user_id: str
    client_id: str = TEST_CLIENT_ID


class FixedAccounts:
    """Implement the local validator and identity provider contracts."""

    def __init__(self, path: Path) -> None:
        """Load both credentials as a single validated startup snapshot."""
        try:
            accounts = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except (OSError, ValueError):
            raise ValueError("could not read test accounts configuration") from None
        if not isinstance(accounts, dict) or accounts.keys() != TEST_ACCOUNTS:
            raise ValueError("test accounts must contain retail-query and retail-viewer")
        if any(not isinstance(token, str) or not _TOKEN.fullmatch(token) for token in accounts.values()):
            raise ValueError("test account tokens must contain at least 32 URL-safe characters")
        if len(set(accounts.values())) != len(TEST_ACCOUNTS):
            raise ValueError("test account tokens must be distinct")
        self._accounts: dict[str, str] = accounts

    def validate(self, header: str | None) -> FixedAccountToken:
        """Select only the account whose configured bearer matches the request."""
        if header and header.startswith("Bearer "):
            token = header.removeprefix("Bearer ")
            if _TOKEN.fullmatch(token):
                for user_id, expected in self._accounts.items():
                    if compare_digest(token, expected):
                        return FixedAccountToken(user_id)
        raise LocalOidcError("invalid_test_bearer")

    def resolve(self, token: FixedAccountToken) -> RequestIdentity:
        """Use only the stable user ID. Cedar resolves rights independently."""
        return RequestIdentity(PrincipalIdentity(user_id=token.user_id), namespaces=None)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous configuration before Python can collapse duplicate keys."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate test account")
    return result
