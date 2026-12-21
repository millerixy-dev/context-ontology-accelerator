# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parameterized real login for VS-MCP-01 acceptance (tasks 4.1/4.2 evidence).

Reuses the proven VS-AUTH-02 form-login flow and parameterizes the account:
one process performs exactly one authorization-code + PKCE S256 login for one
user against the pre-registered ``coa-local-mcp`` client and prints the token
response to stdout (never to a file). The access token lives in the caller's
memory only; this script neither retries nor refreshes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-02/acceptance"))

import login as login_mod  # noqa: E402

REALM = "coa-local-test"
CLIENT_MCP = "coa-local-mcp"
REDIRECT_MCP = "http://127.0.0.1:8902/callback"


def login_as(username: str, password: str, *, client: str = CLIENT_MCP) -> SimpleNamespace:
    """One real form login for one user; module globals carry the account."""
    login_mod.BASE = login_mod.BASE  # keep the module's own base
    login_mod.TEST_USER = username
    login_mod.TEST_PASSWORD = password
    redirect = login_mod.REDIRECT_WEB if client == login_mod.CLIENT_WEB else REDIRECT_MCP
    return login_mod.login(REALM, client, redirect)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True, help="Keycloak username (alice | david | bob | vs-auth02-acceptance)")
    parser.add_argument("--password", default=None, help="account password; defaults to COA_VSAUTH02_TEST_PASSWORD")
    parser.add_argument("--client", default=CLIENT_MCP, choices=[CLIENT_MCP, login_mod.CLIENT_WEB])
    args = parser.parse_args()
    password = args.password or __import__("os").environ.get("COA_VSAUTH02_TEST_PASSWORD", "")
    if not password:
        parser.error("provide --password or COA_VSAUTH02_TEST_PASSWORD")
    tokens = login_as(args.user, password, client=args.client)
    # Claims are printed once for evidence; the token itself goes to stdout for
    # the acceptance driver to hold in memory.
    json.dump(
        {
            "access_token": tokens.access_token,
            "id_token": tokens.id_token,
            "claims": tokens.claims,
        },
        sys.stdout,
        indent=2,
    )


if __name__ == "__main__":
    main()
