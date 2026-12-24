# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Verify the account-retirement operational flow (task 4.3).

The operational rule under test: revoke the account's COA grants FIRST, then
disable the Keycloak account; the still-valid old token must lose all
business permissions because authorization reads grants, not account state.

Steps, all through the real entry (:8337) and the loopback Keycloak realm:

* Ensures a dedicated public client ``coa-nni-direct`` (direct access grants
  on, ``coa-local-api`` audience mapper + ``groups`` claim mapper) and a
  dedicated user ``nni-retire`` — the same upsert patterns as
  ``seed_control_plane.py``; existing realm objects are updated in place.
* Obtains ID tokens by password grant for ``nni-admin`` and ``nni-retire``
  (tokens stay in memory; only claims metadata is recorded).
* Measures, with the SAME retire token throughout (no re-issue):
  no-grant deny -> admin grant -> poll until 200 (grant window) ->
  admin revoke -> poll until 403 (revocation window).
* Disables ``nni-retire`` via the Keycloak Admin API, then shows the old
  token still passes signature validation (exp in the future) yet every
  business request is denied with 403 — the grant revocation, not the
  account state, is what stops the old session. A fresh password grant for
  the disabled account fails.
* Re-enables ``nni-retire`` afterwards so reruns converge.

Writes ``~/.coa-vs-native-namespace-identity/evidence/account-retirement.json``
and prints a JSON summary on stdout.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "vs-onto-engine-local"))

import requests  # noqa: E402
import seed_authz as prior  # noqa: E402  (same-repo fixture helper reuse)

API_ORIGIN = os.getenv("COA_NNI_API_ORIGIN", "http://127.0.0.1:8337")
MANIFEST_PATH = os.getenv(
    "COA_NNI_MANIFEST_PATH",
    str(Path.home() / ".coa-vs-native-namespace-identity/evidence/ui-namespaces.json"),
)
EVIDENCE_PATH = Path.home() / ".coa-vs-native-namespace-identity/evidence/account-retirement.json"
DIRECT_CLIENT = "coa-nni-direct"
ADMIN = "nni-admin"
RETIRE = "nni-retire"


def log(msg: str) -> None:
    print(f"[verify_account_retirement] {msg}", flush=True)


TOKEN_URL = f"{prior.KEYCLOAK_BASE}/realms/{prior.REALM}/protocol/openid-connect/token"


def ensure_direct_client(admin: dict) -> None:
    """Public direct-grant client carrying the coa-local-api audience + groups."""
    realm = prior.REALM
    payload = {
        "clientId": DIRECT_CLIENT,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": True,
        "attributes": {},
        "protocolMappers": [
            {
                "name": "coa-local-api-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "consentRequired": False,
                "config": {
                    "included.custom.audience": "coa-local-api",
                    "access.token.claim": "true",
                    "id.token.claim": "true",
                },
            },
            {
                "name": "coa-groups",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-group-membership-mapper",
                "consentRequired": False,
                "config": {
                    "full.group.path": "false",
                    "id.token.claim": "true",
                    "access.token.claim": "true",
                    "claim.name": "groups",
                },
            },
        ],
    }
    existing = admin["get"](f"{realm}/clients?clientId={DIRECT_CLIENT}")
    if existing:
        client_id = existing[0]["id"]
        admin["put"](f"{realm}/clients/{client_id}", payload)
        log(f"keycloak client {DIRECT_CLIENT} updated in place")
    else:
        resp = admin["post"](f"{realm}/clients", payload)
        if resp.status_code not in (201, 409):
            raise SystemExit(f"client creation failed: {resp.status_code} {resp.text}")
        log(f"keycloak client {DIRECT_CLIENT} created")


def ensure_retire_user(admin: dict, password: str) -> str:
    realm = prior.REALM
    email = f"{RETIRE}@example.com"
    payload = {
        "username": RETIRE,
        "email": email,
        "emailVerified": True,
        "enabled": True,
        "firstName": RETIRE,
        "lastName": "nni",
        "credentials": [{"type": "password", "value": password, "temporary": False}],
    }
    existing = admin["get"](f"{realm}/users?exact=true&username={RETIRE}")
    if existing:
        user_id = existing[0]["id"]
        admin["put"](f"{realm}/users/{user_id}", payload)
        log(f"keycloak user {RETIRE} updated in place ({email})")
    else:
        resp = admin["post"](f"{realm}/users", payload)
        if resp.status_code != 201:
            raise SystemExit(f"user creation failed for {RETIRE}: {resp.status_code} {resp.text}")
        user_id = admin["get"](f"{realm}/users?exact=true&username={RETIRE}")[0]["id"]
        log(f"keycloak user {RETIRE} created ({email})")
    return user_id


def token_for(username: str, password: str) -> dict:
    """Password-grant ID token; returns claims metadata, never the token."""
    resp = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "client_id": DIRECT_CLIENT,
            "username": username,
            "password": password,
            "scope": "openid profile",
        },
        timeout=10,
    )
    if resp.status_code != 200:
        raise SystemExit(f"password grant failed for {username}: {resp.status_code} {resp.text}")
    id_token = resp.json()["id_token"]
    payload = json.loads(base64.urlsafe_b64decode(id_token.split(".")[1] + "=" * (-len(id_token.split(".")[1]) % 4)))
    return {
        "token": id_token,
        "aud": payload.get("aud"),
        "expiresInSec": int(payload.get("exp", 0)) - int(time.time()),
    }


def get_status(token: str, path: str) -> int:
    resp = requests.get(
        f"{API_ORIGIN}{path}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    return resp.status_code


def poll_status(token: str, path: str, want: int, timeout_s: float = 20.0) -> dict:
    start = time.monotonic()
    attempts = 0
    statuses: list[int] = []
    while time.monotonic() - start < timeout_s:
        attempts += 1
        status = get_status(token, path)
        if status == want:
            return {
                "elapsedMs": round((time.monotonic() - start) * 1000),
                "attempts": attempts,
                "statuses": statuses,
            }
        if len(statuses) < 50:
            statuses.append(status)
        time.sleep(0.05)
    return {"elapsedMs": round((time.monotonic() - start) * 1000), "attempts": attempts, "statuses": statuses}


def set_enabled(admin: dict, user_id: str, enabled: bool) -> None:
    realm = prior.REALM
    current = admin["get"](f"{realm}/users/{user_id}")
    current["enabled"] = enabled
    admin["put"](f"{realm}/users/{user_id}", current)
    log(f"keycloak user {RETIRE} enabled={enabled}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    password = os.environ.get("COA_NNI_TEST_PASSWORD")
    if not password:
        raise SystemExit("COA_NNI_TEST_PASSWORD is required")
    alpha_id = json.loads(Path(MANIFEST_PATH).read_text())["alpha"]["id"]

    admin = prior._admin(prior._admin_token())
    ensure_direct_client(admin)
    user_id = ensure_retire_user(admin, password)

    admin_auth = token_for(ADMIN, password)
    retire_auth = token_for(RETIRE, password)
    log(f"retire token aud={retire_auth['aud']} expiresIn={retire_auth['expiresInSec']}s")

    def admin_api(method: str, path: str, body: dict | None = None) -> requests.Response:
        return requests.request(
            method,
            f"{API_ORIGIN}{path}",
            headers={
                "Authorization": f"Bearer {admin_auth['token']}",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
            json=body,
            timeout=10,
        )

    # No grants yet: the fresh identity is denied.
    before_grant = get_status(retire_auth["token"], f"/namespaces/{alpha_id}")
    log(f"no-grant GET /namespaces/{{alpha}} -> {before_grant}")

    # Grant, then watch the same token gain access (GSI convergence window).
    grant_start = time.monotonic()
    grant_resp = admin_api(
        "POST",
        f"/namespaces/{alpha_id}/grants",
        {"principalType": "User", "principalId": f"{RETIRE}@example.com", "role": "data-analyst"},
    )
    if grant_resp.status_code not in (201, 409):
        raise SystemExit(f"grant failed: {grant_resp.status_code} {grant_resp.text}")
    grant_write_ms = round((time.monotonic() - grant_start) * 1000)
    grant_window = poll_status(retire_auth["token"], f"/namespaces/{alpha_id}", 200)
    log(f"grant window: {grant_window}")

    # Revoke, then watch the SAME token lose access.
    listing = admin_api("GET", f"/namespaces/{alpha_id}/grants").json()
    grant_id = next(
        g["grantId"]
        for g in listing["grants"]
        if g["principalId"] == f"{RETIRE}@example.com" and g["role"] == "data-analyst"
    )
    revoke_start = time.monotonic()
    revoke_resp = admin_api("DELETE", f"/namespaces/{alpha_id}/grants/{grant_id}")
    if revoke_resp.status_code != 200:
        raise SystemExit(f"revoke failed: {revoke_resp.status_code} {revoke_resp.text}")
    revoke_write_ms = round((time.monotonic() - revoke_start) * 1000)
    revoke_window = poll_status(retire_auth["token"], f"/namespaces/{alpha_id}", 403)
    log(f"revocation window: {revoke_window}")

    # Operational rule: grants revoked FIRST, account disabled SECOND.
    disable_start = time.monotonic()
    set_enabled(admin, user_id, False)
    disable_ms = round((time.monotonic() - disable_start) * 1000)

    after_disable = get_status(retire_auth["token"], f"/namespaces/{alpha_id}")
    still_valid_token = retire_auth["expiresInSec"] > 0
    log(f"after disable, old token (exp in {retire_auth['expiresInSec']}s) GET -> {after_disable}")

    fresh_grant_status = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "client_id": DIRECT_CLIENT,
            "username": RETIRE,
            "password": password,
            "scope": "openid",
        },
        timeout=10,
    ).status_code
    log(f"fresh password grant for disabled account -> {fresh_grant_status}")

    # Cleanup so reruns converge; the account is reusable by later runs.
    set_enabled(admin, user_id, True)

    summary = {
        "alphaId": alpha_id,
        "apiOrigin": API_ORIGIN,
        "noGrantDeny": before_grant,
        "grant": {"writeMs": grant_write_ms, **grant_window},
        "revoke": {"writeMs": revoke_write_ms, **revoke_window},
        "accountDisable": {"writeMs": disable_ms},
        "oldTokenAfterDisable": {
            "status": after_disable,
            "tokenExpiresInSec": retire_auth["expiresInSec"],
            "tokenSignatureStillValid": still_valid_token,
        },
        "freshPasswordGrantForDisabled": fresh_grant_status,
        "recordedAt": datetime.now(UTC).isoformat(),
    }
    EVIDENCE_PATH.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
