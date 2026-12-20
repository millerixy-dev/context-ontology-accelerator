# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-CONSOLE-02 acceptance environment preparation (task 1.4).

Builds the management-mode environment for the N01-N07 acceptance run on top
of the shared VS-AUTH-02 Keycloak realm and ExtendDB endpoint:

- reuses the running ``coa-vs-auth02-keycloak`` and ``vs-console01-extenddb``
  containers (starts them when absent, never removes them — they are owned by
  the VS-AUTH-02/VS-CONSOLE-01 cleanup scripts);
- creates the isolated Namespaces table ``coa-console-02-namespaces`` and
  upserts the fixture domains with the ``owner`` field the GetNamespace detail
  needs (the VS-CONSOLE-01 fixture deliberately lacked it) plus the four
  built-in domain role copies;
- verifies the GetNamespaceRole read path: the domain role copies that role
  details actually read live in the Roles table partitions, so the fixture
  keeps both and the script asserts both are present;
- writes the trusted OIDC configuration and trust configuration into
  ``scripts/vs-console-02/acceptance/out/``;
- creates the isolated LocalControl state directory and probes
  ``control.sqlite3``;
- records the port and resource manifest in ``env.json``.

The script is idempotent: reruns reuse running containers, upsert fixture
records by primary key and never delete bindings, roles, volumes, user data
or mappings it does not own. Required environment: ``COA_VSAUTH02_ADMIN_PASSWORD``
and ``COA_VSAUTH02_TEST_PASSWORD`` (test passwords stay in the session and
container environment; they are never written to the repository).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-01"))
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-console-01"))

OPERATOR = "vs-console02"
EXTENDDB_PORT = 18080
KEYCLOAK_BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
ISSUER = f"{KEYCLOAK_BASE}/realms/coa-local-test"
CONSOLE_ORIGIN = "http://127.0.0.1:8911"
LOCAL_API_PORT = 8913
NAMESPACES_TABLE = os.environ.get("COA_CONSOLE02_NAMESPACES_TABLE", "coa-console-02-namespaces")
STATE_DIR = Path(__file__).resolve().parent / "acceptance" / "state"

# N01-N07 identity matrix (shared with the VS-CONSOLE-01 realm fixtures):
# admin = platform administrator (creator), frank = verified bound plain user
# (delegated Owner), eve = platform viewer (negative), alice = existing retail
# domain owner (negative), the rest stay for Profile regression coverage.
MATRIX_USERS: tuple[str, ...] = ("admin", "frank", "eve", "alice", "bob", "carol", "david", "multi")
DOMAIN_ROLES = ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer")


def log(message: str) -> None:
    """Print one progress line with a monotonic timestamp."""
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def running_containers() -> set[str]:
    """The names of currently running Docker containers."""
    result = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
    return set(result.stdout.split())


def wait_extenddb(endpoint: str) -> None:
    """Poll the ExtendDB endpoint until it answers (bounded)."""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            response = requests.get(endpoint, timeout=2)
            if response.status_code < 500:
                return
        except requests.RequestException:
            pass
        time.sleep(1.0)
    raise SystemExit(f"extenddb endpoint {endpoint} did not become ready")


def ensure_extenddb() -> str:
    """Reuse or start the shared ExtendDB container; return the endpoint URL."""
    endpoint = f"http://127.0.0.1:{EXTENDDB_PORT}"
    if "vs-console01-extenddb" in running_containers():
        log(f"extenddb container vs-console01-extenddb already running on {endpoint}")
        return endpoint
    sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-01"))
    import run_group5 as g5

    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            "vs-console01-extenddb",
            "-p",
            f"127.0.0.1:{EXTENDDB_PORT}:18080",
            "-v",
            "vs-console01-extenddb-data:/var/lib/extenddb",
            g5.EXTENDDB_IMAGE,
        ],
        check=True,
    )
    wait_extenddb(endpoint)
    log(f"extenddb container started on {endpoint}")
    return endpoint


def admin_token(admin_password: str) -> str:
    """One admin-cli token for the Keycloak admin API."""
    response = requests.post(
        f"{KEYCLOAK_BASE}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": admin_password},
        timeout=10,
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def verify_realm_users(admin_password: str) -> dict[str, str]:
    """Verify the shared fixture users still exist and are enabled; map username -> sub.

    Read-only against Keycloak: this slice owns no user records, so any
    missing account is an error pointing at the VS-AUTH-02 prepare script.
    """
    headers = {"Authorization": f"Bearer {admin_token(admin_password)}"}
    subs: dict[str, str] = {}
    for username in MATRIX_USERS:
        response = requests.get(
            f"{KEYCLOAK_BASE}/admin/realms/coa-local-test/users?exact=true&username={urllib.parse.quote(username)}",
            headers=headers,
            timeout=10,
        )
        response.raise_for_status()
        found = response.json()
        if not isinstance(found, list) or not found:
            raise SystemExit(f"realm user {username} missing; run scripts/vs-auth-02/keycloak/prepare.sh first")
        user = found[0]
        if not user.get("enabled"):
            raise SystemExit(f"realm user {username} is disabled; re-enable before the run")
        subs[username] = str(user["id"])
    log(f"verified {len(subs)} realm users enabled (read-only)")
    return subs


def ensure_namespaces_fixture(endpoint: str, region: str, keys: dict[str, str]) -> None:
    """Create the isolated Namespaces table if absent and upsert the fixture records.

    Every write is an idempotent upsert by primary key; rows this fixture does
    not own are left untouched. The metadata carries the ``owner`` field the
    GetNamespace detail returns; the role copies mirror the VS-CONSOLE-01
    fixture layout so the actual Roles-table read path can be compared.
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
        log(f"namespaces table {table} already exists")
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
        "retail": (keys["retail_uuid"], "Retail Sales", "en", "admin@example.com"),
        "logistics": (keys["logistics_uuid"], "Logistics", "en", "admin@example.com"),
    }
    for name, (ns_id, display_name, language, owner) in metadata.items():
        table_ref.put_item(
            Item={
                "PK": f"NS#{ns_id}",
                "SK": "METADATA",
                "namespaceId": ns_id,
                "name": name,
                "displayName": display_name,
                "description": f"VS-CONSOLE-02 fixture domain {name}",
                "owner": owner,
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
                    "description": f"console-02 fixture copy of {role_id}",
                    "isBuiltIn": "true",
                    "scope": "NAMESPACE",
                }
            )
    # Pre-existing namespaces may lack name-reservation keys (the VS-CONSOLE-01
    # fixture predates the provisioning engine). Backfill CONFIRMED keys per the
    # design's maintenance-window rule: same UUID, conditional, idempotent, and
    # never a new UUID, grant or deployment pointer for a historical space.
    for name, (ns_id, _display, _language, _owner) in metadata.items():
        existing = table_ref.get_item(Key={"PK": f"NS_NAME#{name}", "SK": "RESERVATION"}).get("Item")
        if existing is not None:
            if existing.get("uuid") != ns_id or existing.get("status") != "CONFIRMED":
                raise SystemExit(
                    f"name reservation for {name} conflicts with the fixture "
                    f"(uuid={existing.get('uuid')}) -- manual review required"
                )
            continue
        table_ref.put_item(
            Item={
                "PK": f"NS_NAME#{name}",
                "SK": "RESERVATION",
                "requestKey": f"BACKFILL#{ns_id}",
                "uuid": ns_id,
                "status": "CONFIRMED",
                "confirmedAt": "2026-12-20T00:00:00Z",
            }
        )
    log(
        f"namespaces fixture upserted: 2 ACTIVE domains (with owner), "
        f"{len(DOMAIN_ROLES)} role copies each, reservations backfilled"
    )


def verify_role_read_path(endpoint: str, region: str, keys: dict[str, str]) -> None:
    """Seed and verify the domain role copies the role-detail read path requires.

    GetNamespaceRole reads ``NS#<uuid>/ROLE#<roleId>`` from the ROLES table;
    the NAMESPACE_TEMPLATE partition holds the four templates (owned by
    ``coa-auth init``), and this slice owns the per-domain copies: each is an
    idempotent upsert mirroring its template, and pre-existing rows are never
    overwritten with different content.
    """
    import boto3

    client = boto3.client(
        "dynamodb",
        region_name=region,
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
    )
    roles_table = os.environ["COA_AUTH_ROLES_TABLE"]
    for role_id in DOMAIN_ROLES:
        template = client.get_item(
            TableName=roles_table,
            Key={"PK": {"S": "NAMESPACE_TEMPLATE"}, "SK": {"S": f"ROLE#{role_id}"}},
            ConsistentRead=True,
        ).get("Item")
        assert template is not None, f"NAMESPACE_TEMPLATE missing ROLE#{role_id} in {roles_table}"
        for ns_id in (keys["retail_uuid"], keys["logistics_uuid"]):
            existing = client.get_item(
                TableName=roles_table,
                Key={"PK": {"S": f"NS#{ns_id}"}, "SK": {"S": f"ROLE#{role_id}"}},
                ConsistentRead=True,
            ).get("Item")
            if existing is not None:
                continue
            client.put_item(
                TableName=roles_table,
                Item={
                    "PK": {"S": f"NS#{ns_id}"},
                    "SK": {"S": f"ROLE#{role_id}"},
                    "name": {"S": role_id},
                    "description": {"S": f"console-02 fixture copy of {role_id}"},
                    "isBuiltIn": {"S": "true"},
                    "scope": {"S": "NAMESPACE"},
                    "cedarPolicy": template["cedarPolicy"],
                    "createdAt": {"S": "2026-12-20T00:00:00Z"},
                    "updatedAt": {"S": "2026-12-20T00:00:00Z"},
                },
            )
    for ns_id in (keys["retail_uuid"], keys["logistics_uuid"]):
        for role_id in DOMAIN_ROLES:
            item = client.get_item(
                TableName=roles_table,
                Key={"PK": {"S": f"NS#{ns_id}"}, "SK": {"S": f"ROLE#{role_id}"}},
                ConsistentRead=True,
            ).get("Item")
            assert item is not None, f"Roles table missing NS#{ns_id}/ROLE#{role_id} after seeding"
    log(f"role read path verified: templates + seeded domain copies present in {roles_table}")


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


def ensure_verified_emails(trust_path: Path) -> None:
    """Give the matrix users verified emails for owner resolution.

    The shared VS-AUTH-01 fixtures bind by subject and carry almost no emails;
    owner resolution needs exactly one enabled, email-verified principal per
    address. The update goes through the same validation and atomic save the
    CLI uses, so a conflicting key would refuse rather than corrupt the file.
    """
    import sys

    sys.path.insert(0, str(REPO_ROOT / "packages/mcp-server/src"))
    from coa_mcp.local_auth.identity import PrincipalRecord, TrustConfig, atomic_save, load_config

    config = load_config(trust_path)
    principals: dict[str, PrincipalRecord] = {}
    for key, record in config.principals.items():
        if record.user_id in MATRIX_USERS and not (record.email and record.email_verified):
            principals[key] = PrincipalRecord(
                user_id=record.user_id,
                email=f"{record.user_id}@example.com",
                email_verified=True,
                enabled=record.enabled,
            )
        else:
            principals[key] = record
    updated = TrustConfig(principals=principals, groups=config.groups)
    if updated.to_dict() != config.to_dict():
        atomic_save(updated, trust_path)
        log(f"verified emails ensured for {len(principals)} matrix users")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(Path(__file__).resolve().parent / "acceptance" / "out"))
    parser.add_argument("--admin-password", default=os.environ.get("COA_VSAUTH02_ADMIN_PASSWORD", ""))
    parser.add_argument("--test-password", default=os.environ.get("COA_VSAUTH02_TEST_PASSWORD", ""))
    args = parser.parse_args()
    if not args.admin_password:
        parser.error("provide --admin-password or COA_VSAUTH02_ADMIN_PASSWORD")
    if not args.test_password:
        parser.error("provide --test-password or COA_VSAUTH02_TEST_PASSWORD")

    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)

    if not args.test_password:
        raise SystemExit("test password required")

    os.environ.setdefault("COA_AUTH_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    os.environ.setdefault("COA_AUTH_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    os.environ.setdefault("COA_AUTH_ENDPOINT", f"http://127.0.0.1:{EXTENDDB_PORT}")
    os.environ.setdefault("COA_AUTH_ENDPOINT_PORT", str(EXTENDDB_PORT))
    os.environ.setdefault("COA_AUTH_REGION", "us-east-1")
    os.environ.setdefault("COA_AUTH_ROLES_TABLE", "coa-poc-roles")
    os.environ.setdefault("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings")

    endpoint = ensure_extenddb()
    keys = {
        "retail_uuid": "11111111-1111-4111-8111-111111111111",
        "logistics_uuid": "22222222-2222-4222-8222-222222222222",
        "namespaces_table": NAMESPACES_TABLE,
    }

    # Shared realm: read-only verification of the identity matrix.
    subs = verify_realm_users(args.admin_password)

    # Trusted configs and the shared grant/policy tables (idempotent init).
    import run_group5 as g5  # after sys.path setup

    driver = g5.Driver(output, "vs-console02-prepare")
    module = driver._load_group5_module()
    os.environ["COA_VS01_READER_USER"] = g5.READER_USER
    os.environ["COA_VS01_READER_PASSWORD"] = g5.READER_PASSWORD
    trust_path = driver.write_trust_config(module)
    ensure_verified_emails(trust_path)
    oidc_config_path = output / "oidc-config.json"
    write_oidc_config(oidc_config_path)
    env = driver.cli_env(trust_path)
    env["COA_AUTH_ENDPOINT"] = endpoint
    env["COA_AUTH_ENDPOINT_PORT"] = str(EXTENDDB_PORT)
    init = driver.cli(env, "init")
    log(f"coa-auth init idempotent: policies={init['policies']} grants={init['grants']}")

    # Isolated namespaces table, role read path, state dir.
    ensure_namespaces_fixture(endpoint, "us-east-1", keys)
    verify_role_read_path(endpoint, "us-east-1", keys)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    from coa_model_runtime.control import LocalControl

    probe = LocalControl(STATE_DIR / "control.sqlite3", admin_operators=frozenset({"coa-local-control-plane"}))
    probe.close()
    log(f"LocalControl state ready at {STATE_DIR / 'control.sqlite3'}")

    # Resource manifest for the run instructions (no passwords).
    summary = {
        "operator": OPERATOR,
        "issuer": ISSUER,
        "extenddb_endpoint": endpoint,
        "keycloak_base": KEYCLOAK_BASE,
        "console_origin": CONSOLE_ORIGIN,
        "local_api_port": LOCAL_API_PORT,
        "trust_config": str(trust_path),
        "oidc_config": str(oidc_config_path),
        "namespaces_table": NAMESPACES_TABLE,
        "roles_table": os.environ["COA_AUTH_ROLES_TABLE"],
        "rrm_table": os.environ["COA_AUTH_RRM_TABLE"],
        "control_state_dir": str(STATE_DIR),
        "subjects": subs,
        "identity_matrix": {
            "admin": "platform administrator (N01 creator, N01 self-owner)",
            "frank": "verified bound plain user (N01 delegated Owner)",
            "eve": "platform viewer (N02 negative)",
            "alice": "retail domain owner (N02 negative)",
            "bob": "dual-source grant (Profile regression)",
            "carol": "retail analyst (Profile regression)",
            "david": "logistics steward (Profile regression)",
            "multi": "two-domain field visibility (Profile regression)",
        },
        "shared_containers": ["coa-vs-auth02-keycloak", "vs-console01-extenddb"],
        "policies": init["policies"],
        "grants": init["grants"],
        "cleanup_scope": "only coa-console-02-namespaces rows, state dir and out dir are owned by this slice",
    }
    (output / "env.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log(f"environment ready; manifest written to {output / 'env.json'}")


if __name__ == "__main__":
    main()
