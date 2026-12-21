# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live acceptance helpers for the VS-CONSOLE-02 server-driven rounds.

Tokens come from the REAL Keycloak login form through authorization-code +
S256 PKCE (direct access grants are disabled on ``coa-local-web``); every API
call goes through the live management adapter. Passwords arrive through the
environment only and are never written to disk or logs.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
CLIENT = "coa-local-web"
REDIRECT = "http://127.0.0.1:8901/callback"  # registered redirect; never dialled
API = os.environ.get("COA_LOCAL_API_BASE", "http://127.0.0.1:8912")

TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]


class Evidence:
    """JSONL evidence writer with one line per case."""

    def __init__(self, path: Path) -> None:
        self._handle = path.open("a", encoding="utf-8")

    def record(self, case: str, expected: str, actual: str, ok: bool, **extra: object) -> None:
        self._handle.write(
            json.dumps(
                {
                    "case": case,
                    "expected": expected,
                    "actual": actual,
                    "ok": ok,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    **extra,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        self._handle.flush()
        marker = "PASS" if ok else "FAIL"
        print(f"[{time.strftime('%H:%M:%S')}] {marker} {case}: {actual}", flush=True)

    def close(self) -> None:
        self._handle.close()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def login(username: str, *, password: str | None = None) -> str:
    """Authorization-code + S256 PKCE login through the real login form."""
    password = password or TEST_PASSWORD
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(16)
    session = requests.Session()
    auth_url = (
        f"{BASE}/realms/{REALM}/protocol/openid-connect/auth"
        f"?client_id={CLIENT}&response_type=code&redirect_uri={urllib.parse.quote(REDIRECT)}"
        f"&scope=openid&state={state}&nonce={secrets.token_urlsafe(16)}"
        f"&code_challenge={challenge}&code_challenge_method=S256"
    )
    page = session.get(auth_url, timeout=15)
    page.raise_for_status()
    match = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if not match:
        raise SystemExit("login form action not found")
    action = html.unescape(match.group(1)).replace("&amp;", "&")
    cookie_header = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    posted = session.post(
        action,
        data={"username": username, "password": password, "credentialId": "", "login": "Sign in"},
        headers={"Cookie": cookie_header} if cookie_header else {},
        timeout=15,
        allow_redirects=False,
    )
    location = posted.headers.get("Location", "")
    if not location:
        raise SystemExit(f"login[{username}] did not redirect (status {posted.status_code})")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        raise SystemExit(f"login[{username}] error: {query['error']}")
    assert query.get("state", [None])[0] == state, "state mismatch"
    code = query["code"][0]
    token_resp = session.post(
        f"{BASE}/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": CLIENT,
            "code_verifier": verifier,
        },
        timeout=15,
    )
    token_resp.raise_for_status()
    return str(token_resp.json()["access_token"])


def decode(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def call(
    method: str,
    path: str,
    token: str | None,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> requests.Response:
    """One live call against the management adapter on 8912."""
    merged = dict(headers or {})
    if token:
        merged["Authorization"] = f"Bearer {token}"
    return requests.request(
        method,
        f"{API}{path}",
        json=body,
        headers=merged,
        timeout=30,
    )


def summary(response: requests.Response) -> dict[str, Any]:
    """A caller-safe summary of one response for evidence lines."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    return {
        "status": response.status_code,
        "reason": (payload or {}).get("reason") if isinstance(payload, dict) else None,
        "message": (payload or {}).get("message") if isinstance(payload, dict) else None,
        "path": (payload or {}).get("path") if isinstance(payload, dict) else None,
    }
