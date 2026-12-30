# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Seed the native authorization assembly for vs-ontology-engine-local-backend.

Task 1.3/1.4 "配置" step: create the native-shaped identity data the REQUEST
authorizer reads, on the standard-version ExtendDB endpoint and the shared
Keycloak, so the UNMODIFIED native authorizer (coa_control_plane.authorization.
handler) resolves roles exactly as it does against AWS DynamoDB/Cognito.

Native shapes reproduced from infra/lib/stacks/foundation/authnz-stack.ts and
libs/ts-shared/src/authnz.ts (COA 0.4 baseline 9318d98a):

* ``vs-onto-engine-local-roles`` — PK GLOBAL|NAMESPACE_TEMPLATE, SK ROLE#<id>,
  the seven built-in Cedar policies read from libs/common/src/coa_authorization
  /seed/ (single source of truth, byte-identical to the CDK seeding).
* ``vs-onto-engine-local-rrm`` — PK <ResourceType>::<resourceId>#<Principal
  Type>::<key>, SK ROLE#<role>, plus BOTH native GSIs (PrincipalIndex on
  principalKey/resourceRoleKey, NamespaceGrantsIndex on namespaceKey/
  principalRoleKey). The authorizer queries PrincipalIndex only; the second
  GSI is created for native-fidelity evidence that ExtendDB serves the table
  exactly as declared.
* ``vs-onto-engine-local-namespaces`` — PK NS#<uuid>, SK METADATA, status
  ACTIVE (the ARCHIVED-mutation guard reads item.status).

Keycloak (realm coa-local-test): three dedicated users, one group, one public
code+PKCE client with the audience mapper for ``coa-local-api`` and a group
membership mapper. Existing realm objects (clients coa-local-web/mcp, users of
other slices) are never modified.

Idempotent: every write is an upsert by primary key / natural key; reruns
converge instead of duplicating. Prints a JSON summary on stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import urllib.parse
from pathlib import Path

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import ClientError

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = REPO_ROOT / "libs/common/src/coa_authorization/seed"

KEYCLOAK_BASE = os.getenv("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
EXTENDDB_ENDPOINT = os.getenv("COA_VS_ONTO_DDB_ENDPOINT", "http://127.0.0.1:18080")
REGION = "us-east-1"
DDB_KEY = os.getenv("COA_VS_ONTO_DDB_KEY", "AKIAIOSFODNN7EXAMPLE")
DDB_SECRET = os.getenv("COA_VS_ONTO_DDB_SECRET", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")

ROLES_TABLE = "vs-onto-engine-local-roles"
RRM_TABLE = "vs-onto-engine-local-rrm"
NAMESPACES_TABLE = "vs-onto-engine-local-namespaces"

NAMESPACE_A = "33333333-3333-4333-8333-333333333333"
NAMESPACE_B = "44444444-4444-4444-8444-444444444444"
NAMESPACE_C = "55555555-5555-4555-8555-555555555555"

STEWARD = "onto-steward"
CROSS = "onto-cross"
OUTSIDER = "onto-outsider"
GROUP_A = "onto-a-group"
ENTRY_CLIENT = "coa-ontology-entry"
ENTRY_REDIRECT = "http://127.0.0.1:8337/callback"

# Mirrors AuthnzStack.seedBuiltInRoles (role -> seed file -> scope).
BUILTIN_ROLES = (
    ("platform-admin", "Platform Admin", "GLOBAL", "global_admin.cedar"),
    ("platform-viewer", "Platform Viewer", "GLOBAL", "global_viewer.cedar"),
    ("namespace-owner", "Namespace Owner", "NAMESPACE", "namespace_owner.cedar"),
    ("data-steward", "Data Steward", "NAMESPACE", "namespace_data_steward.cedar"),
    ("data-analyst", "Data Analyst", "NAMESPACE", "namespace_data_analyst.cedar"),
    ("namespace-maintainer", "Namespace Maintainer", "NAMESPACE", "namespace_maintainer.cedar"),
    ("default", "Default", "GLOBAL", "default.cedar"),
)


def log(msg):
    print(f"[seed_authz] {msg}", flush=True)


def _ddb(endpoint: str = EXTENDDB_ENDPOINT) -> tuple:
    # Explicit kwargs: splatted client kwargs do not match boto3's per-service
    # overloads under mypy.
    config = Config(retries={"max_attempts": 2})
    client = boto3.client(
        "dynamodb",
        region_name=REGION,
        endpoint_url=endpoint,
        aws_access_key_id=DDB_KEY,
        aws_secret_access_key=DDB_SECRET,
        config=config,
    )
    resource = boto3.resource(
        "dynamodb",
        region_name=REGION,
        endpoint_url=endpoint,
        aws_access_key_id=DDB_KEY,
        aws_secret_access_key=DDB_SECRET,
        config=config,
    )
    return client, resource


def _wait_active(client, table: str) -> None:
    deadline = time.monotonic() + 60
    while client.describe_table(TableName=table)["Table"]["TableStatus"] != "ACTIVE":
        if time.monotonic() > deadline:
            raise SystemExit(f"table {table} not ACTIVE in time")
        time.sleep(0.5)


def ensure_tables() -> dict:
    """Create the three native tables (with the RRM's native GSIs) if absent."""
    client, _ = _ddb()
    try:
        client.create_table(
            TableName=RRM_TABLE,
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "principalKey", "AttributeType": "S"},
                {"AttributeName": "resourceRoleKey", "AttributeType": "S"},
                {"AttributeName": "namespaceKey", "AttributeType": "S"},
                {"AttributeName": "principalRoleKey", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "PrincipalIndex",
                    "KeySchema": [
                        {"AttributeName": "principalKey", "KeyType": "HASH"},
                        {"AttributeName": "resourceRoleKey", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "NamespaceGrantsIndex",
                    "KeySchema": [
                        {"AttributeName": "namespaceKey", "KeyType": "HASH"},
                        {"AttributeName": "principalRoleKey", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        log(f"rrm table {RRM_TABLE} created (PrincipalIndex + NamespaceGrantsIndex)")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceInUseException":
            raise
        log(f"rrm table {RRM_TABLE} exists")
    for name in (ROLES_TABLE, NAMESPACES_TABLE):
        try:
            client.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            log(f"table {name} created")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceInUseException":
                raise
            log(f"table {name} exists")
    for name in (RRM_TABLE, ROLES_TABLE, NAMESPACES_TABLE):
        _wait_active(client, name)
    _ensure_namespaces_name_index(client)
    return {"rrm": RRM_TABLE, "roles": ROLES_TABLE, "namespaces": NAMESPACES_TABLE}


def _ensure_namespaces_name_index(client) -> None:
    """Add the native Namespaces NameByIndex GSI + ttl attribute when absent.

    Native layout (infra/lib/stacks/services/namespace-stack.ts): NameByIndex
    on ``name`` (HASH, ALL projection) backs the create-time name-availability
    check and the NS_NAME# reservation conditional writes; ``ttl`` expires the
    PENDING reservations. ExtendDB supports UpdateTable GSI creation and TTL
    enable on an existing table (probed on an isolated table before use).
    """
    table = client.describe_table(TableName=NAMESPACES_TABLE)["Table"]
    indexes = {g["IndexName"] for g in table.get("GlobalSecondaryIndexes", [])}
    if "NameByIndex" not in indexes:
        client.update_table(
            TableName=NAMESPACES_TABLE,
            AttributeDefinitions=[{"AttributeName": "name", "AttributeType": "S"}],
            GlobalSecondaryIndexUpdates=[
                {
                    "Create": {
                        "IndexName": "NameByIndex",
                        "KeySchema": [{"AttributeName": "name", "KeyType": "HASH"}],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                }
            ],
        )
        deadline = time.monotonic() + 60
        while any(
            g.get("IndexStatus", "ACTIVE") != "ACTIVE"
            for g in client.describe_table(TableName=NAMESPACES_TABLE)["Table"].get("GlobalSecondaryIndexes", [])
        ):
            if time.monotonic() > deadline:
                raise SystemExit("NameByIndex GSI not ACTIVE in time")
            time.sleep(0.5)
        log("namespaces table NameByIndex GSI created")
    else:
        log("namespaces table NameByIndex GSI exists")
    ttl = client.describe_time_to_live(TableName=NAMESPACES_TABLE).get("TimeToLiveDescription", {})
    if ttl.get("TimeToLiveStatus") != "ENABLED":
        client.update_time_to_live(
            TableName=NAMESPACES_TABLE, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"}
        )
        log("namespaces table ttl enabled")
    else:
        log("namespaces table ttl already enabled")


def seed_roles() -> int:
    """Upsert the seven built-in roles from the Cedar seed directory."""
    _, resource = _ddb()
    table = resource.Table(ROLES_TABLE)
    for role_id, name, scope, filename in BUILTIN_ROLES:
        policy = (SEED_DIR / filename).read_text()
        table.put_item(
            Item={
                "PK": "GLOBAL" if scope == "GLOBAL" else "NAMESPACE_TEMPLATE",
                "SK": f"ROLE#{role_id}",
                "name": name,
                "description": f"vs-onto-engine-local seed of built-in {role_id}",
                "isBuiltIn": "true",
                "cedarPolicy": policy,
                "scope": scope,
                "createdAt": "2026-12-23T00:00:00Z",
                "updatedAt": "2026-12-23T00:00:00Z",
            }
        )
    log(f"roles upserted: {len(BUILTIN_ROLES)} built-in Cedar policies from {SEED_DIR.name}/")
    return len(BUILTIN_ROLES)


def seed_namespaces() -> int:
    _, resource = _ddb()
    table = resource.Table(NAMESPACES_TABLE)
    fixture = (
        (NAMESPACE_A, "Ontology Local A"),
        (NAMESPACE_B, "Ontology Local B"),
        # C: scratch domain for the entry's mechanical cases (foundational-load
        # receipts, archived-guard flips) so A stays clean for A→B→A.
        (NAMESPACE_C, "Ontology Local C"),
    )
    for ns_id, name in fixture:
        table.put_item(
            Item={
                "PK": f"NS#{ns_id}",
                "SK": "METADATA",
                "namespaceId": ns_id,
                "name": name,
                "displayName": name,
                "status": "ACTIVE",
                "language": "en",
                # The namespace flow's project id IS the namespace UUID here
                # (api_entry.py NNI listener derives it); discovery's
                # _get_project_id requires this attribute on the METADATA item.
                "dataZoneProjectId": ns_id,
                "createdAt": "2026-12-23T00:00:00Z",
                "updatedAt": "2026-12-23T00:00:00Z",
            }
        )
    log(f"namespaces upserted: A={NAMESPACE_A} B={NAMESPACE_B} C={NAMESPACE_C} (all ACTIVE)")
    return len(fixture)


def _grant_item(*, principal_type: str, principal_id: str, principal_key: str, role: str, resource_id: str) -> dict:
    resource_type = "Namespace"
    return {
        "PK": f"{resource_type}::{resource_id}#{principal_type}::{principal_key}",
        "SK": f"ROLE#{role}",
        "resourceType": resource_type,
        "resourceId": resource_id,
        "principalType": principal_type,
        "principalId": principal_id,
        "role": role,
        "principalKey": f"{principal_type}::{principal_key}",
        "resourceRoleKey": f"{resource_type}::{resource_id}#ROLE#{role}",
        "namespaceKey": f"NS#{resource_id}",
        "principalRoleKey": f"{principal_type}::{principal_key}#ROLE#{role}",
        "grantedBy": "vs-onto-engine-local-seed",
        "grantedAt": "2026-12-23T00:00:00Z",
    }


def seed_grants() -> int:
    """User:: + Group:: grants the Cedar resourceRoles bind against namespaces."""
    _, resource = _ddb()
    table = resource.Table(RRM_TABLE)
    grants = [
        # steward manages namespace A via a direct user grant
        _grant_item(
            principal_type="User",
            principal_id=STEWARD,
            principal_key=f"{STEWARD}@example.com",
            role="data-steward",
            resource_id=NAMESPACE_A,
        ),
        # and works the scratch domain C (entry mechanical cases)
        _grant_item(
            principal_type="User",
            principal_id=STEWARD,
            principal_key=f"{STEWARD}@example.com",
            role="data-steward",
            resource_id=NAMESPACE_C,
        ),
        # and reads namespace A via its group (exercises the Group:: path)
        _grant_item(
            principal_type="Group",
            principal_id=GROUP_A,
            principal_key=GROUP_A,
            role="data-analyst",
            resource_id=NAMESPACE_A,
        ),
        # cross manages ONLY namespace B — the cross-domain deny fixture
        _grant_item(
            principal_type="User",
            principal_id=CROSS,
            principal_key=f"{CROSS}@example.com",
            role="data-steward",
            resource_id=NAMESPACE_B,
        ),
    ]
    for item in grants:
        table.put_item(Item=item)
    log("grants upserted: steward data-steward@A+C, onto-a-group data-analyst@A, cross data-steward@B")
    return len(grants)


def verify_principal_index() -> list:
    """GSI read-back: each principal resolves its native role rows on ExtendDB.

    This is the ExtendDB PrincipalIndex evidence the authorizer's
    ``_resolve_roles`` depends on — no adapter was needed (probe result,
    2026-12-23: create_table with GSI + query on GSI both succeed).
    """
    client, _ = _ddb()
    keys = {
        # the authorizer queries one PrincipalIndex partition per principal key
        # (User:: email, Group:: name); group membership arrives via the token
        # groups claim, not via the user's GSI partition
        f"User::{STEWARD}@example.com": {("data-steward", NAMESPACE_A), ("data-steward", NAMESPACE_C)},
        f"Group::{GROUP_A}": {("data-analyst", NAMESPACE_A)},
        f"User::{CROSS}@example.com": {("data-steward", NAMESPACE_B)},
    }
    found = []
    for key, expected in keys.items():
        rows: set = set()
        # GSI indexing is eventually consistent; read back with a short bounded
        # retry instead of failing on a just-written item.
        for _attempt in range(6):
            resp = client.query(
                TableName=RRM_TABLE,
                IndexName="PrincipalIndex",
                KeyConditionExpression="#pk = :v",
                ExpressionAttributeNames={"#pk": "principalKey"},
                ExpressionAttributeValues={":v": {"S": key}},
            )
            rows = {
                (item["role"]["S"], item["resourceId"]["S"])
                for item in resp.get("Items", [])
                if item.get("role", {}).get("S")
            }
            if rows == expected:
                break
            time.sleep(1.0)
        if rows != expected:
            raise SystemExit(f"PrincipalIndex read-back mismatch for {key}: {rows} != {expected}")
        found.append({"principalKey": key, "roles": sorted(rows)})
    log("PrincipalIndex GSI read-back OK on ExtendDB (3 principals, 4 role rows)")
    return found


# --- Keycloak fixtures -----------------------------------------------------


def _admin_token() -> str:
    password = subprocess.check_output(
        ["docker", "exec", "coa-vs-auth02-keycloak", "printenv", "KC_BOOTSTRAP_ADMIN_PASSWORD"],
        text=True,
    ).strip()
    resp = requests.post(
        f"{KEYCLOAK_BASE}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": password},
        timeout=10,
    )
    resp.raise_for_status()
    return str(resp.json()["access_token"])


def _admin(token: str) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def get(path: str):
        resp = requests.get(f"{KEYCLOAK_BASE}/admin/realms/{path}", headers=headers, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def put(path: str, payload) -> None:
        resp = requests.put(f"{KEYCLOAK_BASE}/admin/realms/{path}", headers=headers, json=payload, timeout=10)
        resp.raise_for_status()

    def post(path: str, payload) -> requests.Response:
        return requests.post(f"{KEYCLOAK_BASE}/admin/realms/{path}", headers=headers, json=payload, timeout=10)

    return {"get": get, "put": put, "post": post}


def _client_payload() -> dict:
    return {
        "clientId": ENTRY_CLIENT,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "redirectUris": [ENTRY_REDIRECT],
        "webOrigins": ["http://127.0.0.1:8337"],
        "attributes": {"pkce.code.challenge.method": "S256"},
        "protocolMappers": [
            {
                "name": "coa-local-api-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "consentRequired": False,
                "config": {
                    "included.custom.audience": "coa-local-api",
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            },
            {
                "name": "coa-groups",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-group-membership-mapper",
                "consentRequired": False,
                "config": {
                    "full.group.path": "false",
                    "id.token.claim": "false",
                    "access.token.claim": "true",
                    "claim.name": "groups",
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
        ],
    }


def seed_keycloak(password: str) -> dict:
    token = _admin_token()
    admin = _admin(token)

    client = admin["get"](f"{REALM}/clients?clientId={ENTRY_CLIENT}")
    payload = _client_payload()
    if isinstance(client, list) and client:
        admin["put"](f"{REALM}/clients/{client[0]['id']}", payload)
        log(f"keycloak client {ENTRY_CLIENT} updated (code+PKCE, aud=coa-local-api, groups claim)")
    else:
        resp = admin["post"](f"{REALM}/clients", payload)
        resp.raise_for_status()
        log(f"keycloak client {ENTRY_CLIENT} created (code+PKCE, aud=coa-local-api, groups claim)")

    groups = admin["get"](f"{REALM}/groups?search={GROUP_A}")
    match = [g for g in groups if g.get("name") == GROUP_A]
    if match:
        group_id = str(match[0]["id"])
        log(f"keycloak group {GROUP_A} exists")
    else:
        resp = admin["post"](f"{REALM}/groups", {"name": GROUP_A})
        resp.raise_for_status()
        group_id = str(admin["get"](f"{REALM}/groups?search={GROUP_A}")[0]["id"])
        log(f"keycloak group {GROUP_A} created")

    subs: dict[str, str] = {}
    for username in (STEWARD, CROSS, OUTSIDER):
        email = f"{username}@example.com"
        existing = admin["get"](f"{REALM}/users?exact=true&username={urllib.parse.quote(username)}")
        if isinstance(existing, list) and existing:
            sub = str(existing[0]["id"])
        else:
            resp = admin["post"](
                f"{REALM}/users",
                {
                    "username": username,
                    "email": email,
                    "emailVerified": True,
                    "enabled": True,
                    "firstName": "Onto",
                    "lastName": "Local Fixture",
                },
            )
            resp.raise_for_status()
            sub = str(admin["get"](f"{REALM}/users?exact=true&username={urllib.parse.quote(username)}")[0]["id"])
        reset = requests.put(
            f"{KEYCLOAK_BASE}/admin/realms/{REALM}/users/{sub}/reset-password",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"type": "password", "value": password, "temporary": False},
            timeout=10,
        )
        reset.raise_for_status()
        subs[username] = sub
        log(f"keycloak user {username} ready (sub={sub[:8]}...)")

    members = admin["get"](f"{REALM}/groups/{group_id}/members")
    if not any(m.get("username") == STEWARD for m in members):
        resp = requests.put(
            f"{KEYCLOAK_BASE}/admin/realms/{REALM}/users/{subs[STEWARD]}/groups/{group_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        resp.raise_for_status()
        log(f"keycloak user {STEWARD} joined group {GROUP_A}")
    else:
        log(f"keycloak user {STEWARD} already in group {GROUP_A}")

    return {"client": ENTRY_CLIENT, "group": GROUP_A, "subs": subs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--password",
        default=os.getenv("COA_ONTO_LOCAL_TEST_PASSWORD", ""),
        help="Keycloak password for the three fixture users (defaults to the .env value)",
    )
    args = parser.parse_args()

    if not args.password:
        env_file = REPO_ROOT / "deploy/macos/vs-onto-engine-local/.env"
        if not env_file.exists():
            raise SystemExit("deploy/macos/vs-onto-engine-local/.env missing; run vs-onto-engine-local.sh up first")
        for line in env_file.read_text().splitlines():
            if line.startswith("COA_ONTO_LOCAL_TEST_PASSWORD="):
                args.password = line.split("=", 1)[1].strip()
        if not args.password:
            import secrets

            umask = os.umask(0o077)
            try:
                with open(env_file, "a") as fh:
                    fh.write(f"COA_ONTO_LOCAL_TEST_PASSWORD={secrets.token_urlsafe(24)}\n")
            finally:
                os.umask(umask)
            for line in env_file.read_text().splitlines():
                if line.startswith("COA_ONTO_LOCAL_TEST_PASSWORD="):
                    args.password = line.split("=", 1)[1].strip()
            log("generated COA_ONTO_LOCAL_TEST_PASSWORD into deploy/macos/vs-onto-engine-local/.env")

    tables = ensure_tables()
    roles = seed_roles()
    namespaces = seed_namespaces()
    grants = seed_grants()
    principal_rows = verify_principal_index()
    keycloak = seed_keycloak(args.password)

    summary = {
        "tables": tables,
        "roles": roles,
        "namespaces": {"A": NAMESPACE_A, "B": NAMESPACE_B, "C": NAMESPACE_C, "count": namespaces},
        "grants": grants,
        "principalIndexReadBack": principal_rows,
        "keycloak": keycloak,
        "extenddb": EXTENDDB_ENDPOINT,
        "issuer": f"{KEYCLOAK_BASE}/realms/{REALM}",
        "entryClient": ENTRY_CLIENT,
        "entryRedirect": ENTRY_REDIRECT,
    }
    state_dir = Path(os.getenv("COA_VS_ONTO_ENGINE_STATE", str(Path.home() / ".coa-vs-onto-engine-local")))
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "authz-summary.json").write_text(json.dumps(summary, indent=2))
    log(f"summary written to {state_dir / 'authz-summary.json'}")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
