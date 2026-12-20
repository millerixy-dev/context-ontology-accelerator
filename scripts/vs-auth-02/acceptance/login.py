# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live acceptance helpers for VS-AUTH-02: admin API and real code+PKCE logins.

The login performs the full authorization-code flow with S256 PKCE against the
real Keycloak login form (cookies, session and CSRF included) and exchanges the
code at the token endpoint. Nothing here bypasses the realm configuration.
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

BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
ALT_REALM = "coa-local-alt"
ADMIN = ("admin", os.environ["COA_VSAUTH02_ADMIN_PASSWORD"])
TEST_USER = "vs-auth02-acceptance"
TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]

REDIRECT_WEB = "http://127.0.0.1:8901/callback"
REDIRECT_MCP = "http://127.0.0.1:8902/callback"
CLIENT_WEB = "coa-local-web"
CLIENT_MCP = "coa-local-mcp"
API_AUDIENCE = "coa-local-api"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def admin_token() -> str:
    resp = requests.post(
        f"{BASE}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": ADMIN[0], "password": ADMIN[1]},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def admin_get(path: str) -> object:
    resp = requests.get(f"{BASE}/admin/realms/{path}", headers={"Authorization": f"Bearer {admin_token()}"}, timeout=15)
    resp.raise_for_status()
    return resp.json()


def user_sub(realm: str, username: str) -> str:
    users = admin_get(f"{realm}/users?exact=true&username={urllib.parse.quote(username)}")
    assert isinstance(users, list) and users, f"user not found: {username}"
    sub = users[0]["id"]
    print(f"sub[{realm}/{username}] = {sub}")
    return sub


def _mapper(client_audience: str) -> list[dict[str, object]]:
    return [
        {
            "name": f"{client_audience}-audience",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-audience-mapper",
            "consentRequired": False,
            "config": {
                "included.custom.audience": API_AUDIENCE,
                "access.token.claim": "true",
                "id.token.claim": "false",
            },
        },
        {
            "name": "coa-token-use-access",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-hardcoded-claim-mapper",
            "consentRequired": False,
            "config": {
                "claim.name": "coa_token_use",
                "claim.value": "access",
                "jsonType.label": "String",
                "access.token.claim": "true",
                "id.token.claim": "false",
            },
        },
    ]


def _client(client_id: str, redirect: str) -> dict[str, object]:
    port = urllib.parse.urlparse(redirect).port
    return {
        "clientId": client_id,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "redirectUris": [redirect],
        "webOrigins": [f"http://127.0.0.1:{port}"],
        "attributes": {"pkce.code.challenge.method": "S256"},
        "protocolMappers": _mapper(client_id),
    }


def create_alt_realm() -> None:
    """Second trusted issuer for I03: same realm-name pattern, different issuer."""
    realm = {
        "realm": ALT_REALM,
        "enabled": True,
        "sslRequired": "external",
        "accessTokenLifespan": 300,
        "registrationAllowed": False,
        "loginWithEmailAllowed": False,
        "clients": [_client(CLIENT_WEB, REDIRECT_WEB), _client(CLIENT_MCP, REDIRECT_MCP)],
        "users": [
            {
                "username": TEST_USER,
                "enabled": True,
                "emailVerified": True,
                "email": "vs-auth02-acceptance@coa-local.invalid",
                # KC 26.4 verifies the declarative profile on first login for
                # API-created realms; missing names would force VERIFY_PROFILE.
                "firstName": "Acceptance",
                "lastName": "AltRealm",
                "credentials": [{"type": "password", "value": TEST_PASSWORD, "temporary": False}],
            }
        ],
    }
    resp = requests.post(
        f"{BASE}/admin/realms",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        data=json.dumps(realm),
        timeout=15,
    )
    if resp.status_code in (201, 409):
        print(f"alt realm ready: {BASE}/realms/{ALT_REALM} ({resp.status_code})")
    else:
        raise SystemExit(f"alt realm create failed: {resp.status_code} {resp.text[:200]}")


def set_token_lifespan(realm: str, seconds: int) -> None:
    resp = requests.put(
        f"{BASE}/admin/realms/{realm}",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        data=json.dumps({"accessTokenLifespan": seconds}),
        timeout=15,
    )
    resp.raise_for_status()
    print(f"token lifespan[{realm}] = {seconds}s")


@dataclass(frozen=True)
class Tokens:
    access_token: str
    id_token: str
    claims: dict[str, object]


def decode(token: str) -> dict[str, object]:
    payload = token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def _summary(claims: dict[str, object]) -> str:
    keys = ("iss", "sub", "aud", "azp", "coa_token_use", "token_use", "typ", "exp")
    return json.dumps({key: claims.get(key) for key in keys}, ensure_ascii=False)


def login(realm: str, client_id: str, redirect_uri: str) -> Tokens:
    """Full authorization-code + S256 PKCE login against the real login form."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(16)
    session = requests.Session()
    auth_url = (
        f"{BASE}/realms/{realm}/protocol/openid-connect/auth"
        f"?client_id={client_id}&response_type=code&redirect_uri={urllib.parse.quote(redirect_uri)}"
        f"&scope=openid&state={state}&nonce={secrets.token_urlsafe(16)}"
        f"&code_challenge={challenge}&code_challenge_method=S256"
    )
    page = session.get(auth_url, timeout=15)
    page.raise_for_status()
    match = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if not match:
        raise SystemExit("login form action not found")
    action = html.unescape(match.group(1)).replace("&amp;", "&")
    # Keycloak 26.4 marks the session cookies Secure even on plain HTTP, and
    # browsers exempt localhost from that rule. requests honors the flag and
    # drops them, so the POST carries them explicitly to match browser behavior.
    cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in session.cookies)
    posted = session.post(
        action,
        data={"username": TEST_USER, "password": TEST_PASSWORD, "credentialId": "", "login": "Sign in"},
        headers={"Cookie": cookie_header} if cookie_header else {},
        timeout=15,
        allow_redirects=False,
    )
    location = posted.headers.get("Location", "")
    if not location:
        raise SystemExit(f"login did not redirect (status {posted.status_code}); wrong credentials?")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        raise SystemExit(f"login error: {query['error']}")
    assert query.get("state", [None])[0] == state, "state mismatch"
    code = query["code"][0]
    token_resp = session.post(
        f"{BASE}/realms/{realm}/protocol/openid-connect/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        },
        timeout=15,
    )
    token_resp.raise_for_status()
    body = token_resp.json()
    access_claims = decode(body["access_token"])
    id_claims = decode(body["id_token"])
    print(f"login[{realm}/{client_id}] access={_summary(access_claims)}", file=sys.stderr)
    print(
        f"login[{realm}/{client_id}] id_aud={id_claims.get('aud')} id_azp={id_claims.get('azp')}"
        f" id_token_use={id_claims.get('coa_token_use')}",
        file=sys.stderr,
    )
    return Tokens(access_token=body["access_token"], id_token=body["id_token"], claims=access_claims)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["subs", "alt-realm", "lifespan", "login"])
    parser.add_argument("--realm", default=REALM)
    parser.add_argument("--client", default=CLIENT_WEB)
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args()
    if args.command == "subs":
        user_sub(REALM, TEST_USER)
        user_sub(ALT_REALM, TEST_USER)
    elif args.command == "alt-realm":
        create_alt_realm()
    elif args.command == "lifespan":
        set_token_lifespan(args.realm, args.seconds)
    elif args.command == "login":
        redirect = REDIRECT_WEB if args.client == CLIENT_WEB else REDIRECT_MCP
        tokens = login(args.realm, args.client, redirect)
        json.dump(
            {"access_token": tokens.access_token, "id_token": tokens.id_token, "claims": tokens.claims},
            sys.stdout,
            indent=2,
        )


if __name__ == "__main__":
    main()
