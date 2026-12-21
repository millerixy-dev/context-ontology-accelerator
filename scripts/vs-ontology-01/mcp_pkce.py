# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One authorization-code + PKCE login for the local HTTP MCP acceptance.

The VS-AUTH-02 login helper requires an admin password at import time, which
is not part of the VS-ONTOLOGY-01 regression credentials. This helper performs
the same real Keycloak form login and S256 exchange without any admin call.
The access token is written only to stdout for the caller to hold in memory;
stderr receives a non-sensitive claim summary for acceptance evidence.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
import secrets
import sys
import urllib.parse
from dataclasses import dataclass

import requests

REALM = "coa-local-test"
CLIENT = "coa-local-mcp"
REDIRECT = "http://127.0.0.1:8902/callback"


@dataclass(frozen=True)
class Tokens:
    """The token pair and the verified access token claims."""

    access_token: str
    id_token: str
    claims: dict[str, object]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(token: str) -> dict[str, object]:
    payload = token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    loaded = json.loads(base64.urlsafe_b64decode(padded))
    if not isinstance(loaded, dict):
        raise ValueError("token claims are not a JSON object")
    return loaded


def login(username: str, password: str, base: str = "http://127.0.0.1:8081") -> Tokens:
    """Run one real authorization-code + S256 PKCE login for one account."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(16)
    session = requests.Session()
    auth_url = (
        f"{base}/realms/{REALM}/protocol/openid-connect/auth"
        f"?client_id={CLIENT}&response_type=code&redirect_uri={urllib.parse.quote(REDIRECT)}"
        f"&scope=openid&state={state}&nonce={secrets.token_urlsafe(16)}"
        f"&code_challenge={challenge}&code_challenge_method=S256"
    )
    page = session.get(auth_url, timeout=15)
    page.raise_for_status()
    match = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if match is None:
        raise RuntimeError("Keycloak login form action not found")
    action = html.unescape(match.group(1)).replace("&amp;", "&")
    cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in session.cookies)
    posted = session.post(
        action,
        data={"username": username, "password": password, "credentialId": "", "login": "Sign in"},
        headers={"Cookie": cookie_header} if cookie_header else {},
        timeout=15,
        allow_redirects=False,
    )
    location = posted.headers.get("Location", "")
    if not location:
        raise RuntimeError(f"login did not redirect (status {posted.status_code})")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        raise RuntimeError(f"login rejected: {query['error'][0]}")
    if query.get("state", [None])[0] != state:
        raise RuntimeError("login state mismatch")
    token_response = session.post(
        f"{base}/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": REDIRECT,
            "client_id": CLIENT,
            "code_verifier": verifier,
        },
        timeout=15,
    )
    token_response.raise_for_status()
    body = token_response.json()
    claims = _decode(body["access_token"])
    summary = {key: claims.get(key) for key in ("iss", "sub", "aud", "azp", "coa_token_use", "token_use", "typ", "exp")}
    print(f"mcp login {CLIENT}: {json.dumps(summary, ensure_ascii=False)}", file=sys.stderr)
    return Tokens(
        access_token=body["access_token"],
        id_token=body["id_token"],
        claims=claims,
    )


def main() -> None:
    """Print one token response to stdout; never write it to a file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True, help="Keycloak username")
    parser.add_argument(
        "--password-env",
        default="COA_MCP_LOGIN_PASSWORD",
        help="environment variable holding the account password",
    )
    args = parser.parse_args()
    password = os.environ.get(args.password_env, "")
    if not password:
        parser.error(f"{args.password_env} is not set")
    tokens = login(args.user, password, os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081"))
    json.dump(
        {"access_token": tokens.access_token, "id_token": tokens.id_token, "claims": tokens.claims},
        sys.stdout,
        separators=(",", ":"),
    )


if __name__ == "__main__":
    main()
