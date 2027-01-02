# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live Casdoor login for VS-AUTH-03 acceptance: real code + PKCE S256 exchange.

The login posts the same credential form the Casdoor sign-in page posts, with
the OAuth parameters the page puts in the query string, and exchanges the
returned authorization code at the token endpoint. Nothing bypasses the
application configuration: the independent API audience only exists when the
client sends the RFC 8707 ``resource`` parameter, and the access-use claim is
whatever the issuer writes into each token type.

Tokens are printed to stdout for the caller to hold in memory and are never
written to a file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

import requests

BASE = os.environ.get("COA_VSAUTH03_CASDOOR_BASE", "https://127.0.0.1:18443")
ORGANIZATION = "coa-local-test"
CLIENT_WEB = "coa-casdoor-web"
CLIENT_MCP = "coa-casdoor-mcp"
REDIRECT_WEB = "http://127.0.0.1:5173/authenticate/"
REDIRECT_MCP = "http://127.0.0.1:8902/callback"
API_AUDIENCE = "https://coa.local/api"
SCOPE = "openid profile email"
TEST_USER = "alice"
STATE_DIR = Path(os.environ.get("COA_VSAUTH03_STATE", str(Path.home() / ".coa-vs-auth03-casdoor")))


def default_ca_bundle() -> str | None:
    """The fixture certificate authority, when the state directory still holds it."""
    candidate = STATE_DIR / "ca.pem"
    return str(candidate) if candidate.is_file() else None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode(token: str) -> dict[str, object]:
    payload = token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


@dataclass(frozen=True)
class Tokens:
    access_token: str
    id_token: str
    claims: dict[str, object]


def _summary(claims: dict[str, object]) -> str:
    keys = ("iss", "sub", "aud", "azp", "tokenType", "token_use", "exp")
    return json.dumps({key: claims.get(key) for key in keys}, ensure_ascii=False)


def login(
    client_id: str,
    redirect_uri: str,
    *,
    username: str = TEST_USER,
    password: str | None = None,
    resource: str | None = API_AUDIENCE,
    ca_bundle: str | None = None,
) -> Tokens:
    """One real authorization-code + S256 PKCE login for one user."""
    password = password or os.environ.get("COA_VSAUTH03_TEST_PASSWORD", "")
    if not password:
        raise SystemExit("set COA_VSAUTH03_TEST_PASSWORD or pass --password")
    session = requests.Session()
    bundle = ca_bundle if ca_bundle is not None else default_ca_bundle()
    if bundle:
        session.verify = bundle

    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64url(secrets.token_bytes(16))
    nonce = _b64url(secrets.token_bytes(16))

    authorize_query = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    login_query = {
        "clientId": client_id,
        "responseType": "code",
        "redirectUri": redirect_uri,
        "type": "code",
        "scope": SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "organization": ORGANIZATION,
    }
    if resource:
        authorize_query["resource"] = resource
        login_query["resource"] = resource
    session.get(f"{BASE}/login/oauth/authorize", params=authorize_query, timeout=20)

    form = {
        "application": client_id,
        "organization": ORGANIZATION,
        "username": username,
        "password": password,
        "autoSignin": False,
        "signinMethod": "Password",
        "loginMethod": "Password",
        "language": "en",
        "type": "code",
    }
    resp = session.post(f"{BASE}/api/login", params=login_query, json=form, timeout=20)
    body = resp.json()
    code = body.get("data")
    if not isinstance(code, str) or len(code) < 20:
        raise SystemExit(f"login failed: {resp.status_code} {json.dumps(body, ensure_ascii=False)[:300]}")

    token_resp = session.post(
        f"{BASE}/api/login/oauth/access_token",
        params={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
        },
        timeout=20,
    )
    if token_resp.status_code != 200:
        raise SystemExit(f"token exchange failed: {token_resp.status_code} {token_resp.text[:300]}")
    tokens = token_resp.json()
    access_claims = decode(tokens["access_token"])
    id_claims = decode(tokens["id_token"])
    print(f"login[{client_id}/{username}] access={_summary(access_claims)}", file=sys.stderr)
    print(
        f"login[{client_id}/{username}] id_aud={id_claims.get('aud')} id_azp={id_claims.get('azp')}"
        f" id_tokenType={id_claims.get('tokenType')}",
        file=sys.stderr,
    )
    return Tokens(access_token=tokens["access_token"], id_token=tokens["id_token"], claims=access_claims)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", default=CLIENT_MCP, choices=[CLIENT_MCP, CLIENT_WEB])
    parser.add_argument("--user", default=TEST_USER)
    parser.add_argument("--password", default=None, help="account password; defaults to COA_VSAUTH03_TEST_PASSWORD")
    parser.add_argument(
        "--resource",
        default=API_AUDIENCE,
        help="RFC 8707 resource; pass an empty value to reproduce the client-id audience fallback",
    )
    parser.add_argument("--ca-bundle", default=None, help="certificate authority for the HTTPS issuer")
    args = parser.parse_args()
    redirect = REDIRECT_WEB if args.client == CLIENT_WEB else REDIRECT_MCP
    tokens = login(
        args.client,
        redirect,
        username=args.user,
        password=args.password,
        resource=args.resource or None,
        ca_bundle=args.ca_bundle,
    )
    json.dump(
        {"access_token": tokens.access_token, "id_token": tokens.id_token, "claims": tokens.claims},
        sys.stdout,
        indent=2,
    )


if __name__ == "__main__":
    main()
