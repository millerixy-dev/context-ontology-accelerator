# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Seed the vs-native-namespace-identity control-plane assembly.

Task 1.2 "初始化仅包含原生角色种子与一名初始平台管理员，其余域及授权由原生 UI
建立". Runs AFTER ``scripts/vs-onto-engine-local.sh authz-seed`` (which creates
the native tables, the seven built-in Cedar roles and the previous slice's
Keycloak fixtures) and adds ONLY what this change's native UI acceptance needs:

* Verifies the native role layout the UI depends on: ``GLOBAL`` partition
  carries ``platform-admin``/``platform-viewer`` (GET /roles filters out
  ``default``), the ``NAMESPACE_TEMPLATE`` partition carries the four domain
  roles NamespaceService copies into every new namespace, and the Namespaces
  table carries the NameByIndex GSI + ttl attribute (native CDK layout,
  namespace-stack.ts). Reuses seed_authz.ensure_tables, which creates them
  idempotently when absent.
* Upserts the initial platform-admin ResourceRoleMappings grant in the exact
  item shape of the native CreatePlatformGrant handler — everything else on
  the platform/grants side is created through the native UI, never here.
* Creates the dedicated Keycloak client ``coa-native-web`` (public, code +
  PKCE S256, redirect ``<web-origin>/authenticate/``) whose ID token carries
  the ``coa-local-api`` audience and the ``groups`` claim, so the UNMODIFIED
  native authorizer (CLIENT_ID=coa-local-api, principal=email) accepts the
  native web app's ID-token bearer calls. Existing realm objects are never
  modified.
* Creates four dedicated users with unique verified emails (admin, two domain
  members in waiting, and a never-granted user) and a fixed password from
  the environment. Attempted but optional: making email admin-only-editable
  through the declarative user profile, so users cannot change or free up
  their COA authorization key.

Idempotent: every write is an upsert / ensure-shaped; reruns converge.
Prints a JSON summary on stdout.
"""

from __future__ import annotations

import argparse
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

WEB_ORIGIN = os.getenv("COA_NNI_WEB_ORIGIN", "http://127.0.0.1:5173")
WEB_CLIENT = "coa-native-web"
ADMIN = "nni-admin"
STEWARD = "nni-steward"
OUTSIDER = "nni-outsider"
NOBODY = "nni-nobody"
USERS = (ADMIN, STEWARD, OUTSIDER, NOBODY)
PLATFORM_ROLES_REQUIRED = ("platform-admin", "platform-viewer")
NAMESPACE_ROLES_REQUIRED = ("namespace-owner", "namespace-maintainer", "data-steward", "data-analyst")


def log(msg: str) -> None:
    print(f"[seed_control_plane] {msg}", flush=True)


def verify_native_roles() -> dict:
    """Read back the role partitions GET /roles and namespace creation rely on."""
    client, _ = prior._ddb()
    global_roles = {
        item["SK"]["S"].removeprefix("ROLE#")
        for item in client.query(
            TableName=prior.ROLES_TABLE,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": "GLOBAL"}},
        ).get("Items", [])
    }
    template_roles = {
        item["SK"]["S"].removeprefix("ROLE#")
        for item in client.query(
            TableName=prior.ROLES_TABLE,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": "NAMESPACE_TEMPLATE"}},
        ).get("Items", [])
    }
    missing_platform = [r for r in PLATFORM_ROLES_REQUIRED if r not in global_roles]
    missing_domain = [r for r in NAMESPACE_ROLES_REQUIRED if r not in template_roles]
    if missing_platform or missing_domain:
        raise SystemExit(
            f"native role layout incomplete: GLOBAL missing {missing_platform}, "
            f"NAMESPACE_TEMPLATE missing {missing_domain} — run authz-seed first"
        )
    log(f"role layout OK: GLOBAL={sorted(global_roles)}")
    log(f"role layout OK: NAMESPACE_TEMPLATE={sorted(template_roles)}")
    return {"global": sorted(global_roles), "namespaceTemplate": sorted(template_roles)}


def seed_platform_admin() -> str:
    """Upsert the initial platform-admin grant (CreatePlatformGrant item shape)."""
    _, resource = prior._ddb()
    table = resource.Table(prior.RRM_TABLE)
    email = f"{ADMIN}@example.com"
    now = datetime.now(UTC).isoformat()
    item = {
        "PK": f"Platform::GLOBAL#User::{email}",
        "SK": "ROLE#platform-admin",
        "resourceType": "Platform",
        "resourceId": "GLOBAL",
        "principalType": "User",
        "principalId": email,
        "role": "platform-admin",
        "principalKey": f"User::{email}",
        "resourceRoleKey": "Platform::GLOBAL#ROLE#platform-admin",
        "namespaceKey": "NS#GLOBAL",
        "principalRoleKey": f"User::{email}#ROLE#platform-admin",
        "grantedBy": "seed_control_plane",
        "grantedAt": now,
    }
    table.put_item(Item=item)
    log(f"platform-admin grant upserted for {email}")
    return email


def _web_client_payload() -> dict:
    return {
        "clientId": WEB_CLIENT,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "rootUrl": WEB_ORIGIN,
        "redirectUris": [f"{WEB_ORIGIN}/authenticate/"],
        "webOrigins": [WEB_ORIGIN],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": f"{WEB_ORIGIN}/",
        },
        "protocolMappers": [
            {
                # The native web app sends the ID token; the unmodified native
                # authorizer (CLIENT_ID=coa-local-api) requires that audience
                # in the presented token (set-intersection check).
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


def ensure_keycloak_fixtures(password: str) -> dict:
    realm = prior.REALM
    token = prior._admin_token()
    admin = prior._admin(token)

    existing = admin["get"](f"{realm}/clients?clientId={WEB_CLIENT}")
    if existing:
        client_id = existing[0]["id"]
        admin["put"](f"{realm}/clients/{client_id}", _web_client_payload())
        log(f"keycloak client {WEB_CLIENT} updated in place")
    else:
        resp = admin["post"](f"{realm}/clients", _web_client_payload())
        if resp.status_code not in (201, 409):
            raise SystemExit(f"client creation failed: {resp.status_code} {resp.text}")
        client_id = admin["get"](f"{realm}/clients?clientId={WEB_CLIENT}")[0]["id"]
        log(f"keycloak client {WEB_CLIENT} created")

    created = []
    for username in USERS:
        email = f"{username}@example.com"
        existing_user = admin["get"](f"{realm}/users?exact=true&username={username}")
        payload = {
            "username": username,
            "email": email,
            "emailVerified": True,
            "enabled": True,
            "firstName": username,
            "lastName": "nni",
        }
        credentials = {"type": "password", "value": password, "temporary": False}
        if existing_user:
            user_id = existing_user[0]["id"]
            admin["put"](f"{realm}/users/{user_id}", payload)
            # PUT ignores "credentials"; only reset-password converges an existing user.
            admin["put"](f"{realm}/users/{user_id}/reset-password", credentials)
            log(f"keycloak user {username} updated in place ({email}), password reset")
        else:
            resp = admin["post"](f"{realm}/users", {**payload, "credentials": [credentials]})
            if resp.status_code != 201:
                raise SystemExit(f"user creation failed for {username}: {resp.status_code} {resp.text}")
            created.append(username)
            log(f"keycloak user {username} created ({email})")

    email_locked = _restrict_email_edit(admin)
    return {"client": WEB_CLIENT, "users": USERS, "created": created, "emailLocked": email_locked}


def _restrict_email_edit(admin: dict) -> bool:
    """Best-effort: make email admin-only-editable in the realm's user profile.

    Keycloak 26 Admin API ``{realm}/users/profile`` accepts a full
    user-profile declaration. Locking email edits prevents a user from freeing
    up the address another COA principal is authorized under (tasks 4.1).
    Failure is recorded, never fatal — the operational rule "stop COA grants
    before disabling accounts" still holds.
    """
    realm = prior.REALM
    try:
        current = admin["get"](f"{realm}/users/profile")
        for attr in current.get("attributes", []):
            if attr.get("name") in {"email", "username"}:
                attr["permissions"] = {"view": ["user", "admin"], "edit": ["admin"]}
        admin["put"](f"{realm}/users/profile", current)
        log("user profile: email/username restricted to admin edits")
        return True
    except (requests.RequestException, KeyError) as exc:
        log(f"WARNING: could not lock user-profile email edits ({exc}); enforce the operational rule instead")
        return False


def verify_admin_grant_gsi() -> None:
    """PrincipalIndex read-back for the seeded platform admin (GSI lag-aware)."""
    client, _ = prior._ddb()
    key = f"User::{ADMIN}@example.com"
    for _ in range(10):
        resp = client.query(
            TableName=prior.RRM_TABLE,
            IndexName="PrincipalIndex",
            KeyConditionExpression="#pk = :v",
            ExpressionAttributeNames={"#pk": "principalKey"},
            ExpressionAttributeValues={":v": {"S": key}},
        )
        if any(item["role"]["S"] == "platform-admin" for item in resp.get("Items", [])):
            log("PrincipalIndex read-back OK: initial platform admin resolves")
            return
        time.sleep(1.0)
    raise SystemExit("platform-admin grant did not converge on PrincipalIndex")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    password = os.environ.get("COA_NNI_TEST_PASSWORD")
    if not password:
        raise SystemExit("COA_NNI_TEST_PASSWORD is required for the Keycloak fixture users")

    # Reuse the prior slice's idempotent table/role/fixture seeding, then layer
    # this change's additions on top (namespaces GSI + ttl included there).
    prior.ensure_tables()
    prior.seed_roles()
    roles = verify_native_roles()
    admin_email = seed_platform_admin()
    verify_admin_grant_gsi()
    keycloak = ensure_keycloak_fixtures(password)

    print(
        json.dumps(
            {
                "webOrigin": WEB_ORIGIN,
                "webClient": WEB_CLIENT,
                "adminEmail": admin_email,
                "roles": roles,
                "keycloak": keycloak,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
