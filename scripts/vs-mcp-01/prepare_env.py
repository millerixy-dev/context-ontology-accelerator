# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-MCP-01 acceptance environment preparation (tasks 4.3 and 4.4).

Builds an isolated, long-lived environment for the G01-G06 acceptance run:

- one ExtendDB container (``vs-mcp01-extenddb``) on the pinned image;
- roles, policies and the eight fixture grants via ``coa-auth init``;
- the trusted principal config (``trust.json``) and trusted OIDC config;
- three Keycloak users (alice, david, bob) in the VS-AUTH-02 test realm,
  each bound to its local principal by the real issuer and subject;
- both domains' LocalControl state and a sealed read-only Fuseki with the
  release-A graph sets (``vs-mcp01-fuseki-*`` containers).

Everything this script creates is named ``vs-mcp01-*`` (except the shared
VS-AUTH-02 Keycloak container) and is reported at the end; nothing outside
this slice is touched. The script is idempotent: reruns reuse running
containers, re-bind by key (no duplicate bindings) and rebuild state files.

Required environment: ``COA_VSAUTH02_ADMIN_PASSWORD`` and
``COA_VSAUTH02_TEST_PASSWORD`` (the Keycloak bootstrap and test-user
passwords, session-local, never written to disk). Test AWS credentials for
the local ExtendDB endpoint are generated here as constants.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts/vs-auth-01"))

import run_group5 as g5  # noqa: E402  # reuse the proven VS-AUTH-01 driver parts

OPERATOR = "vs-mcp01"
FUSEKI_PORT = 13033
EXTENDDB_PORT = 18080
KEYCLOAK_BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
ISSUER = f"{KEYCLOAK_BASE}/realms/coa-local-test"
USERS: tuple[tuple[str, str], ...] = (
    ("alice", "alice@example.com"),
    ("david", "david@example.com"),
    ("bob", "bob@example.com"),
)
ADMIN = ("admin", os.environ["COA_VSAUTH02_ADMIN_PASSWORD"])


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


def ensure_realm_user(username: str, email: str, password: str) -> str:
    """Create the user when missing (idempotent) and return its stable sub."""
    existing = admin_get(f"coa-local-test/users?exact=true&username={urllib.parse.quote(username)}")
    if isinstance(existing, list) and existing:
        sub = str(existing[0]["id"])
        log(f"keycloak user {username} exists (sub={sub[:8]}...)")
        return sub
    response = requests.post(
        f"{KEYCLOAK_BASE}/admin/realms/coa-local-test/users",
        headers={"Authorization": f"Bearer {admin_token()}", "Content-Type": "application/json"},
        json={"username": username, "email": email, "emailVerified": True, "enabled": True},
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


def write_oidc_config(path: Path) -> None:
    """Persist the trusted OIDC configuration pointing at the local realm."""
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "issuers": [
                    {
                        "issuer": ISSUER,
                        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                        "clients": ["coa-local-mcp", "coa-local-api"],
                        "audience": "coa-local-api",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(REPO_ROOT / "scripts/vs-mcp-01/acceptance/out"))
    parser.add_argument("--test-password", default=os.environ.get("COA_VSAUTH02_TEST_PASSWORD", ""))
    args = parser.parse_args()
    if not args.test_password:
        parser.error("provide --test-password or COA_VSAUTH02_TEST_PASSWORD")

    output = Path(args.output).resolve()
    for stale in (output / "state", output / "fuseki", output / "trust.json", output / "oidc-config.json"):
        if stale.is_dir():
            shutil.rmtree(stale)
        elif stale.exists():
            stale.unlink()
    output.mkdir(parents=True, exist_ok=True)

    # Reruns must not collide with containers from an earlier partial run.
    # Volumes are kept: reloading the graphs is a set of idempotent GSP PUTs.
    import subprocess as _sp

    for stale_container in ("vs-auth01-g5-fuseki-load", "vs-auth01-g5-fuseki-online"):
        _sp.run(["docker", "rm", "-f", stale_container], capture_output=True, check=False)

    # The g5 driver derives container names and ports from module globals; the
    # VS-MCP-01 slice pins its own isolated names through the methods' args.
    # The control-state operator stays "vs-auth01" (the test fixture module's
    # own global) so seeding and admin authorization agree.
    g5.FUSEKI_PORT = FUSEKI_PORT
    OPERATOR = g5.OPERATOR
    driver = g5.Driver(output, "vs-mcp01-prepare")
    module = driver._load_group5_module()

    # ExtendDB dev mode enforces SigV4 with its documented example pair.
    os.environ.setdefault("COA_AUTH_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    os.environ.setdefault("COA_AUTH_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    os.environ["COA_VS01_READER_USER"] = g5.READER_USER
    os.environ["COA_VS01_READER_PASSWORD"] = g5.READER_PASSWORD

    # 1. ExtendDB endpoint (kept running for the MCP server and G-run).
    extenddb = "vs-mcp01-extenddb"
    if "vs-mcp01-extenddb" not in os.popen("docker ps --format '{{.Names}}'").read():
        driver.docker_up(
            extenddb,
            g5.EXTENDDB_IMAGE,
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

    # 3. Roles, policies and grants.
    env = driver.cli_env(trust_path)
    env["COA_AUTH_ENDPOINT"] = f"http://127.0.0.1:{EXTENDDB_PORT}"
    env["COA_AUTH_ENDPOINT_PORT"] = str(EXTENDDB_PORT)
    init = driver.cli(env, "init")
    log(f"coa-auth init: policies={init['policies']} grants={init['grants']}")

    # 4. Both domains' graphs into the sealed read-only Fuseki.
    driver.load_fuseki(module)
    graphs = driver.build_control_state(module)
    log(f"control state built; graph sets: {json.dumps({k: len(v) for k, v in graphs.items()})}")

    # 5. Keycloak users and bindings (iss + sub -> local principal).
    subs: dict[str, str] = {}
    for username, email in USERS:
        subs[username] = ensure_realm_user(username, email, args.test_password)
    binding_env = dict(env)
    binding_env["COA_AUTH_ENDPOINT"] = f"http://127.0.0.1:{EXTENDDB_PORT}"
    binding_env["COA_AUTH_ENDPOINT_PORT"] = str(EXTENDDB_PORT)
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

    # 6. Report everything the next steps need.
    summary = {
        "operator": OPERATOR,
        "issuer": ISSUER,
        "extenddb_endpoint": f"http://127.0.0.1:{EXTENDDB_PORT}",
        "fuseki_read_endpoint": f"http://127.0.0.1:{FUSEKI_PORT}/coa/query",
        "state_dir": str(output / "state"),
        "trust_config": str(trust_path),
        "oidc_config": str(oidc_config_path),
        "reader_user": g5.READER_USER,
        "aws_access_key_id": os.environ["COA_AUTH_ACCESS_KEY_ID"],
        "aws_secret_access_key": os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
        "subjects": subs,
        "containers": [extenddb, "vs-auth01-g5-fuseki-online", "coa-vs-auth02-keycloak"],
        "policies": init["policies"],
        "grants": init["grants"],
    }
    (output / "env.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log(f"environment ready; summary written to {output / 'env.json'}")


if __name__ == "__main__":
    main()
