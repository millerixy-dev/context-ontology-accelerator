# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Independent local MCP client example for VS-MCP-01 acceptance runs.

One ``LocalMcpSession`` per user: the browser login performs authorization
code + PKCE S256 against the pre-registered ``coa-local-mcp`` client, the
callback listener binds ``http://127.0.0.1:8902/callback`` only while the
login is in flight, and every protected MCP request carries the *current*
access token through an httpx auth provider. Tokens live in session memory
only; an explicit ``refresh()`` replaces the access token and accepts a
rotated refresh token, and any refresh failure or account switch tears the
session down instead of retrying with stale credentials.

The client never sends ID tokens, refresh tokens or the authorization code to
the MCP service, never forwards to another origin, and never retries a failed
request automatically.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import secrets
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8902
CALLBACK_PATH = "/callback"


class LoginFailedError(Exception):
    """The browser login did not produce a usable identity."""


class RefreshFailedError(Exception):
    """The token refresh failed; the session must not reuse stale credentials."""


@dataclass
class LoginContext:
    """One user's tokens and PKCE material, kept in memory only."""

    issuer: str
    client_id: str = "coa-local-mcp"
    access_token: str = ""
    refresh_token: str = ""
    id_token: str = ""
    _code_verifier: str = field(default="", repr=False)
    _expected_state: str = field(default="", repr=False)
    _expected_nonce: str = field(default="", repr=False)

    def clear(self) -> None:
        """Drop every credential from memory."""
        self.access_token = ""
        self.refresh_token = ""
        self.id_token = ""


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    """Catch one authorization response, then release the callback port."""

    code: str = ""
    state: str = ""
    error: str = ""

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        _CallbackHandler.code = (params.get("code") or [""])[0]
        _CallbackHandler.state = (params.get("state") or [""])[0]
        _CallbackHandler.error = (params.get("error") or [""])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        body = "Login received; you can close this window."
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        return


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class LocalMcpSession:
    """One user's login, token lifecycle and MCP calls against one local server."""

    def __init__(
        self,
        *,
        issuer: str,
        mcp_url: str,
        client_id: str = "coa-local-mcp",
        audience: str = "coa-local-api",
        login_timeout_s: float = 180.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.context = LoginContext(issuer=issuer, client_id=client_id)
        self._audience = audience
        self._mcp_url = mcp_url
        self._login_timeout_s = login_timeout_s
        self._clock = clock

    # -- login -----------------------------------------------------------------

    def login(self) -> None:
        """Run the browser authorization-code flow with PKCE S256."""
        self.context.clear()
        verifier_bytes = secrets.token_bytes(48)
        self.context._code_verifier = _b64url(verifier_bytes)
        challenge = _b64url(hashlib.sha256(self.context._code_verifier.encode()).digest())
        self.context._expected_state = secrets.token_urlsafe(24)
        self.context._expected_nonce = secrets.token_urlsafe(24)

        redirect_uri = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"
        authorize = f"{self.context.issuer.rstrip('/')}/protocol/openid-connect/auth"
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": self.context.client_id,
                "redirect_uri": redirect_uri,
                "scope": "openid",
                "state": self.context._expected_state,
                "nonce": self.context._expected_nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )

        _CallbackHandler.code = ""
        _CallbackHandler.state = ""
        _CallbackHandler.error = ""
        listener = http.server.ThreadingHTTPServer((CALLBACK_HOST, CALLBACK_PORT), _CallbackHandler)
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            import webbrowser

            print(f"opening browser: {authorize}?{query}", flush=True)
            webbrowser.open(f"{authorize}?{query}")
            deadline = self._clock() + self._login_timeout_s
            while not _CallbackHandler.code and not _CallbackHandler.error and self._clock() < deadline:
                time.sleep(0.2)
        finally:
            # The callback port is released as soon as the login settles, so
            # the next account can bind it for its own independent login.
            listener.shutdown()
            listener.server_close()

        if _CallbackHandler.error or not _CallbackHandler.code:
            raise LoginFailedError(_CallbackHandler.error or "login_timeout_or_cancelled")
        if _CallbackHandler.state != self.context._expected_state:
            raise LoginFailedError("state_mismatch")
        self._exchange_code(_CallbackHandler.code, redirect_uri)

    def _exchange_code(self, code: str, redirect_uri: str) -> None:
        token_url = f"{self.context.issuer.rstrip('/')}/protocol/openid-connect/token"
        response = httpx.post(
            token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self.context.client_id,
                "code_verifier": self.context._code_verifier,
            },
            timeout=10,
        )
        if response.status_code != 200:
            raise LoginFailedError(f"token_exchange_failed:{response.status_code}")
        self._store_tokens(response.json(), require_access=True)
        self._check_nonce()

    def _check_nonce(self) -> None:
        claims = jwt.decode(self.context.id_token, options={"verify_signature": False})
        if claims.get("nonce") != self.context._expected_nonce:
            self.context.clear()
            raise LoginFailedError("nonce_mismatch")

    def _store_tokens(self, payload: dict[str, Any], *, require_access: bool) -> None:
        access = payload.get("access_token")
        if require_access and not access:
            self.context.clear()
            raise RefreshFailedError("response_missing_access_token")
        self.context.access_token = access or ""
        self.context.id_token = payload.get("id_token") or ""
        # A rotated refresh token replaces the stored one; the old value is gone.
        self.context.refresh_token = payload.get("refresh_token") or self.context.refresh_token

    # -- renewal ---------------------------------------------------------------

    def refresh(self) -> None:
        """Explicitly refresh once; any failure tears the session down."""
        if not self.context.refresh_token:
            raise RefreshFailedError("no_refresh_token")
        token_url = f"{self.context.issuer.rstrip('/')}/protocol/openid-connect/token"
        response = httpx.post(
            token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.context.refresh_token,
                "client_id": self.context.client_id,
            },
            timeout=10,
        )
        if response.status_code != 200:
            self.context.clear()
            raise RefreshFailedError(f"refresh_failed:{response.status_code}")
        self._store_tokens(response.json(), require_access=True)

    # -- MCP calls -------------------------------------------------------------

    def call_describe_schema(self, namespace_id: str, **kwargs: Any) -> dict[str, Any]:
        """Open one MCP session, list tools and call describe_schema once."""
        return self.run_example(namespace_id, **kwargs)

    def run_example(
        self, namespace_id: str, *, include_properties: bool = True, max_results: int = 100
    ) -> dict[str, Any]:
        """List tools and call ``describe_schema`` with the current access token."""
        return asyncio.run(
            self._run_example(namespace_id, include_properties=include_properties, max_results=max_results)
        )

    async def _run_example(self, namespace_id: str, *, include_properties: bool, max_results: int) -> dict[str, Any]:
        """Async body: the MCP SDK's client transports are async context managers."""
        auth = _BearerProvider(self)
        async with (
            streamablehttp_client(self._mcp_url, auth=auth) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            session_result = await session.initialize()
            if session_result is None:
                raise RuntimeError("initialize returned nothing")
            tools = await session.list_tools()
            if [tool.name for tool in tools.tools] != ["describe_schema"]:
                raise RuntimeError(f"unexpected tool list: {[t.name for t in tools.tools]}")
            result = await session.call_tool(
                "describe_schema",
                {
                    "namespaceId": namespace_id,
                    "includeProperties": include_properties,
                    "maxResults": max_results,
                },
            )
            if result.structuredContent is None:
                raise RuntimeError("no structured content in result")
            return json.loads(json.dumps(result.structuredContent))

    def close(self) -> None:
        """Tear the session down: no credential survives an account switch."""
        self.context.clear()


class _BearerProvider(httpx.Auth):
    """Attach the *current* access token to every request, per request."""

    def __init__(self, session: LocalMcpSession) -> None:
        self._session = session

    def auth_flow(self, request: httpx.Request):
        token = self._session.context.access_token
        if not token:
            raise RefreshFailedError("missing_access_token_for_request")
        request.headers["Authorization"] = f"Bearer {token}"
        yield request
        # A 401 is final evidence the token is no longer usable; the caller
        # decides whether to refresh and retry explicitly.


def main(argv: list[str] | None = None) -> int:
    """Login as one user and read one namespace's schema over local MCP."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--issuer", required=True, help="Keycloak realm issuer URL, e.g. http://127.0.0.1:8081/realms/coa-local-test"
    )
    parser.add_argument("--mcp-url", default="http://127.0.0.1:8901/mcp", help="local MCP endpoint")
    parser.add_argument("--namespace", required=True, help="public namespace UUID (lower-case v4)")
    parser.add_argument("--max-results", type=int, default=100)
    args = parser.parse_args(argv)

    session = LocalMcpSession(issuer=args.issuer, mcp_url=args.mcp_url)
    try:
        session.login()
        payload = session.run_example(args.namespace, max_results=args.max_results)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    except (LoginFailedError, RefreshFailedError) as exc:
        print(f"login/renewal failed: {exc}", file=sys.stderr)
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
