# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-CONSOLE-01 acceptance environment preparation (task 2.4, 4.1).

Builds the isolated read-path environment for the P01-P04 acceptance run:

- the VS-AUTH-02 Keycloak realm and one ExtendDB container (shared layout with
  VS-MCP-01, separate names where this slice owns the resource);
- all eight fixture principals bound by the real issuer and subject;
- the ``coa-local-web`` client extended with the console's exact Web Origin,
  ``/authenticate/`` callback and ``/`` logout address (the VS-AUTH-02 probe
  callback and the MCP client stay untouched);
- the Namespaces table with the two ACTIVE fixture domains, their language and
  the four built-in domain roles copied into each ``NS#<uuid>`` partition;
- one direct ``bob`` grant equal to his group grant (the P02 same-role
  two-source comparison);
- distinguishable non-empty ``tableAllowlist`` and ``columnDenylist`` on
  ``multi``'s two domain grants, read back and verified before the run.

The script is idempotent: reruns reuse running containers, re-bind by key,
upsert fixture records by key and never overwrite bindings, roles, volumes or
user data it does not own. Required environment: ``COA_VSAUTH02_ADMIN_PASSWORD``
and ``COA_VSAUTH02_TEST_PASSWORD``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-01"))

import run_group5 as g5  # noqa: E402  # reuse the proven VS-AUTH-01 driver parts

OPERATOR = "vs-console01"
EXTENDDB_PORT = 18080
KEYCLOAK_BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
ISSUER = f"{KEYCLOAK_BASE}/realms/coa-local-test"
CONSOLE_ORIGIN = "http://127.0.0.1:8911"
# admin, eve, alice, bob, carol, david, frank, multi — the fixture matrix.
USERS: tuple[tuple[str, str], ...] = (
    ("admin", "admin@example.com"),
    ("eve", "eve@example.com"),
    ("alice", "alice@example.com"),
    ("bob", "bob@example.com"),
    ("carol", "carol@example.com"),
    ("david", "david@example.com"),
    ("frank", "frank@example.com"),
    ("multi", "multi@example.com"),
)
ADMIN = ("admin", os.environ["COA_VSAUTH02_ADMIN_PASSWORD"])
DOMAIN_ROLES = ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer")


def log(message: str) -> None:
    """Print one progress line with a monotonic timestamp."""
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def admin_token() -> str:
    """One admin-cli token for the Keycloak admin API."""
    response = requests.post(
        f"{KEYCLOAK_BASE}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": ADMIN[0], "password": ADMIN[1]},
        timeout=10,
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def admin_get(path: str) -> Any:
    """GET one admin realm path."""
    response = requests.get(
        f"{KEYCLOAK_BASE}/admin/realms/{path}", headers={"Authorization": f"Bearer {admin_token()}"}, timeout=10
    )
    response.raise_for_status()
    return response.json()


def admin_put(path: str, payload: dict) -> None:
    """PUT one admin realm path."""
    response = requests.put(
        f"{KEYCLOAK_BASE}/admin/realms/{path}",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json=payload,
        timeout=10,
    )
    response.raise_for_status()


def ensure_realm_user(username: str, email: str, password: str) -> str:
    """Create the user when missing (idempotent) and return its stable sub.

    First and last name are set on create and on every rerun: an incomplete
    profile would otherwise trigger Keycloak's verify-profile interstitial on
    first login, which the acceptance driver does not fill.
    """
    existing = admin_get(f"coa-local-test/users?exact=true&username={urllib.parse.quote(username)}")
    if isinstance(existing, list) and existing:
        sub = str(existing[0]["id"])
        admin_put(
            f"coa-local-test/users/{sub}",
            {
                "firstName": username,
                "lastName": "Console Fixture",
                "email": email,
                "emailVerified": True,
                "enabled": True,
            },
        )
        log(f"keycloak user {username} exists (sub={sub[:8]}...)")
        return sub
    response = requests.post(
        f"{KEYCLOAK_BASE}/admin/realms/coa-local-test/users",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json={
            "username": username,
            "email": email,
            "emailVerified": True,
            "enabled": True,
            "firstName": username,
            "lastName": "Console Fixture",
        },
        timeout=10,
    )
    response.raise_for_status()
    sub = str(admin_get(f"coa-local-test/users?exact=true&username={urllib.parse.quote(username)}")[0]["id"])
    reset = requests.put(
        f"{KEYCLOAK_BASE}/admin/realms/coa-local-test/users/{sub}/reset-password",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json={"type": "password", "value": password, "temporary": False},
        timeout=10,
    )
    reset.raise_for_status()
    log(f"keycloak user {username} created (sub={sub[:8]}...)")
    return sub


def extend_web_client_for_console() -> None:
    """Add the console origin, callback and logout to coa-local-web (idempotent).

    The VS-AUTH-02 probe callback and both clients' other registrations stay
    exactly as the realm file defines them.
    """
    client = admin_get("coa-local-test/clients?clientId=coa-local-web")
    if not isinstance(client, list) or not client:
        raise SystemExit(
            "coa-local-web client is missing from the realm; run scripts/vs-auth-02/keycloak/prepare.sh first"
        )
    entry = dict(client[0])
    redirect = set(entry.get("redirectUris") or [])
    origins = set(entry.get("webOrigins") or [])
    redirect.update({f"{CONSOLE_ORIGIN}/authenticate/"})
    origins.update({CONSOLE_ORIGIN})
    entry["redirectUris"] = sorted(redirect)
    entry["webOrigins"] = sorted(origins)
    attributes = dict(entry.get("attributes") or {})
    attributes["post.logout.redirect.uris"] = f"{CONSOLE_ORIGIN}/"
    entry["attributes"] = attributes
    admin_put(f"coa-local-test/clients/{entry['id']}", entry)
    log(
        "coa-local-web console registration ready "
        f"(redirects={entry['redirectUris']}, origins={entry['webOrigins']}, logout={f'{CONSOLE_ORIGIN}/'})"
    )


def ensure_namespaces_fixture(endpoint: str, region: str, keys: dict[str, str]) -> None:
    """Create the Namespaces table if absent and upsert the read-path records.

    Nothing is deleted: pre-existing rows the fixture does not own are left
    untouched, and every write is an idempotent upsert by primary key.
    """
    import boto3
    from botocore.exceptions import ClientError

    client = boto3.client(
        "dynamodb",
        region_name=region,
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
    )
    table = keys["namespaces_table"]
    try:
        client.describe_table(TableName=table)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
        client.create_table(
            TableName=table,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        log(f"namespaces table {table} created")
    deadline = time.monotonic() + 60
    while client.describe_table(TableName=table)["Table"]["TableStatus"] != "ACTIVE":
        if time.monotonic() > deadline:
            raise SystemExit(f"namespaces table {table} not ACTIVE in time")
        time.sleep(0.5)

    resource = boto3.resource(
        "dynamodb",
        region_name=region,
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
    )
    table_ref = resource.Table(table)

    metadata = {
        "retail": (keys["retail_uuid"], "Retail Sales", "en"),
        "logistics": (keys["logistics_uuid"], "Logistics", "en"),
    }
    for name, (ns_id, display_name, language) in metadata.items():
        table_ref.put_item(
            Item={
                "PK": f"NS#{ns_id}",
                "SK": "METADATA",
                "namespaceId": ns_id,
                "name": name,
                "displayName": display_name,
                "status": "ACTIVE",
                "language": language,
                "sourceCount": 0,
                "createdAt": "2026-12-20T00:00:00Z",
                "updatedAt": "2026-12-20T00:00:00Z",
            }
        )
    for ns_id in (keys["retail_uuid"], keys["logistics_uuid"]):
        for role_id in DOMAIN_ROLES:
            table_ref.put_item(
                Item={
                    "PK": f"NS#{ns_id}",
                    "SK": f"ROLE#{role_id}",
                    "name": role_id,
                    "description": f"console fixture copy of {role_id}",
                    "isBuiltIn": "true",
                    "scope": "NAMESPACE",
                }
            )
    log(f"namespaces fixture upserted: 2 ACTIVE domains, {len(DOMAIN_ROLES)} role copies each")


def apply_multi_overrides(endpoint: str, region: str, keys: dict[str, str], rrm_table: str) -> None:
    """Write and read back the two override fields on multi's domain grants.

    The write only happens after the base records are confirmed present; the
    read-back is the acceptance evidence that both fields exist on both sides
    before the run (the L-side visibility stripping is the API's job).
    """
    import boto3

    client = boto3.client(
        "dynamodb",
        region_name=region,
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
    )
    specs = (
        (
            f"Namespace::{keys['retail_uuid']}#User::multi",
            "ROLE#namespace-maintainer",
            "retail_orders",
            "internal_cost",
        ),
        (f"Namespace::{keys['logistics_uuid']}#User::multi", "ROLE#data-analyst", "logistics_shipments", "driver_ssn"),
    )
    for pk, sk, table_name, column in specs:
        existing = client.get_item(TableName=rrm_table, Key={"PK": {"S": pk}, "SK": {"S": sk}}).get("Item")
        if existing is None:
            raise SystemExit(f"multi grant {pk}/{sk} missing; run coa-auth init first")
        client.update_item(
            TableName=rrm_table,
            Key={"PK": {"S": pk}, "SK": {"S": sk}},
            UpdateExpression="SET tableAllowlist = :t, columnDenylist = :c",
            ExpressionAttributeValues={
                ":t": {"L": [{"S": table_name}, {"S": f"{table_name}_aux"}]},
                ":c": {"M": {table_name: {"L": [{"S": column}]}}},
            },
        )
        confirmed = client.get_item(TableName=rrm_table, Key={"PK": {"S": pk}, "SK": {"S": sk}}).get("Item")
        allow = confirmed.get("tableAllowlist")
        deny = confirmed.get("columnDenylist")
        assert allow and allow.get("L"), f"read-back failed for {pk}: no tableAllowlist"
        assert deny and deny.get("M"), f"read-back failed for {pk}: no columnDenylist"
    log("multi override fields written and read back on both domain grants")


def write_oidc_config(path: Path) -> None:
    """Persist the trusted OIDC configuration including the Web client."""
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "issuers": [
                    {
                        "issuer": ISSUER,
                        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                        "clients": ["coa-local-web", "coa-local-mcp"],
                        "audience": "coa-local-api",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(REPO_ROOT / "scripts/vs-console-01/acceptance/out"))
    parser.add_argument("--test-password", default=os.environ.get("COA_VSAUTH02_TEST_PASSWORD", ""))
    args = parser.parse_args()
    if not args.test_password:
        parser.error("provide --test-password or COA_VSAUTH02_TEST_PASSWORD")

    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)

    import run_group5 as g5_module  # after sys.path setup

    driver = g5.Driver(output, "vs-console01-prepare")
    module = driver._load_group5_module()

    os.environ.setdefault("COA_AUTH_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    os.environ.setdefault("COA_AUTH_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    os.environ.setdefault("COA_AUTH_ENDPOINT", f"http://127.0.0.1:{EXTENDDB_PORT}")
    os.environ.setdefault("COA_AUTH_ENDPOINT_PORT", str(EXTENDDB_PORT))
    os.environ.setdefault("COA_AUTH_REGION", "us-east-1")
    os.environ.setdefault("COA_AUTH_ROLES_TABLE", "coa-poc-roles")
    os.environ.setdefault("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings")
    os.environ["COA_VS01_READER_USER"] = g5_module.READER_USER
    os.environ["COA_VS01_READER_PASSWORD"] = g5_module.READER_PASSWORD

    keys = {
        "retail_uuid": "11111111-1111-4111-8111-111111111111",
        "logistics_uuid": "22222222-2222-4222-8222-222222222222",
        "namespaces_table": os.environ.get("COA_CONSOLE_NAMESPACES_TABLE", "coa-console-namespaces"),
    }

    # 1. ExtendDB endpoint.
    extenddb = "vs-console01-extenddb"
    if extenddb not in os.popen("docker ps --format '{{.Names}}'").read():
        driver.docker_up(
            extenddb,
            g5_module.EXTENDDB_IMAGE,
            "-p",
            f"127.0.0.1:{EXTENDDB_PORT}:18080",
            "-v",
            f"{extenddb}-data:/var/lib/extenddb",
        )
        driver.wait_extenddb()
        log(f"extenddb container {extenddb} started on 127.0.0.1:{EXTENDDB_PORT}")
    else:
        log(f"extenddb container {extenddb} already running")

    # 2. Trusted configs.
    trust_path = driver.write_trust_config(module)
    oidc_config_path = output / "oidc-config.json"
    write_oidc_config(oidc_config_path)

    # 3. Roles, policies and the eight fixture grants (idempotent).
    env = driver.cli_env(trust_path)
    env["COA_AUTH_ENDPOINT"] = f"http://127.0.0.1:{EXTENDDB_PORT}"
    env["COA_AUTH_ENDPOINT_PORT"] = str(EXTENDDB_PORT)
    init = driver.cli(env, "init")
    log(f"coa-auth init: policies={init['policies']} grants={init['grants']}")

    # 4. The P02 same-role two-source comparison: bob's direct grant beside
    #    his group grant. Repeated writes are idempotent (same primary key).
    driver.cli(
        env,
        "grant",
        "--principal-type",
        "User",
        "--principal-id",
        "bob",
        "--resource-type",
        "Namespace",
        "--resource-id",
        keys["retail_uuid"],
        "--role",
        "data-steward",
    )
    log("bob direct data-steward grant present (group grant unchanged)")

    # 5. Namespaces fixture and multi's override fields.
    ensure_namespaces_fixture(f"http://127.0.0.1:{EXTENDDB_PORT}", "us-east-1", keys)
    apply_multi_overrides(f"http://127.0.0.1:{EXTENDDB_PORT}", "us-east-1", keys, os.environ["COA_AUTH_RRM_TABLE"])

    # 6. Keycloak users, bindings and the console client registration.
    subs: dict[str, str] = {}
    for username, email in USERS:
        subs[username] = ensure_realm_user(username, email, args.test_password)
    binding_env = dict(env)
    oidc_init = driver.cli(binding_env, "oidc", "init")
    log(f"oidc binding table ready: {oidc_init.get('binding_table')}")
    for username, _email in USERS:
        bound = driver.cli(
            binding_env,
            "oidc",
            "bind",
            "--issuer",
            ISSUER,
            "--subject",
            subs[username],
            "--user-id",
            username,
            "--oidc-config",
            str(oidc_config_path),
            "--operator",
            OPERATOR,
        )
        log(f"bound {username}: idempotent={bound['idempotent']}")
    extend_web_client_for_console()

    # 7. Report everything the run instructions need.
    summary = {
        "operator": OPERATOR,
        "issuer": ISSUER,
        "extenddb_endpoint": f"http://127.0.0.1:{EXTENDDB_PORT}",
        "console_origin": CONSOLE_ORIGIN,
        "local_api_port": 8912,
        "trust_config": str(trust_path),
        "oidc_config": str(oidc_config_path),
        "namespaces_table": keys["namespaces_table"],
        "subjects": subs,
        "containers": [extenddb, "coa-vs-auth02-keycloak"],
        "policies": init["policies"],
        "grants": init["grants"],
    }
    (output / "env.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log(f"environment ready; summary written to {output / 'env.json'}")


if __name__ == "__main__":
    main()
