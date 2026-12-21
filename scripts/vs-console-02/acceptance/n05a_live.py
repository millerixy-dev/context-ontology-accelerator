# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N05 server-driven round: process termination between SQLite commit and activation.

The live adapter is killed the moment the name reservation appears in
ExtendDB — after the reservation transaction and the SQLite registration
committed, before the activation transaction finished (or started). Evidence:

- the reserved space is invisible after the restart (404, not in the list);
- both mapping directions conflict in SQLite (uuid→other key, other uuid→key);
- the same request replays into the SAME UUID and domain key;
- with the owner re-bound in the trusted config the pending intent refuses a
  re-binding (409 owner-reassigned);
- with the original operator de-privileged the replay is refused (403);
- after every fault is removed the original request completes with exactly one
  grant and four role copies.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import boto3
import requests

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence, login  # noqa: E402

ACCEPTANCE = Path(__file__).resolve().parent
OUT = ACCEPTANCE / "out"
STATE = ACCEPTANCE / "state"
RRM_TABLE = "coa-poc-resource-role-mappings"
NAMESPACES_TABLE = "coa-console-02-namespaces"
API_PORT = 8912
API_URL = f"http://127.0.0.1:{API_PORT}"


def db() -> Any:
    return boto3.client(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:18080",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )


def plain(item: dict) -> dict:
    return {k: list(v.values())[0] for k, v in item.items()}


def strong(dao: Any, pk: str, sk: str) -> dict | None:
    return dao.get({"PK": pk, "SK": sk}, consistent_read=True)


def spawn_api() -> subprocess.Popen:
    """Start the management adapter exactly like the slice README (survives us)."""
    env = dict(os.environ)
    env.update(
        {
            "COA_AUTH_ENDPOINT": "http://127.0.0.1:18080",
            "COA_AUTH_ENDPOINT_PORT": "18080",
            "COA_AUTH_REGION": "us-east-1",
            "COA_AUTH_ROLES_TABLE": "coa-poc-roles",
            "COA_AUTH_RRM_TABLE": RRM_TABLE,
            "COA_AUTH_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "COA_AUTH_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "AWS_REGION": "us-east-1",
        }
    )
    process = subprocess.Popen(
        [
            "uv",
            "run",
            "coa-local-api",
            "--host",
            "127.0.0.1",
            "--port",
            str(API_PORT),
            "--web-origin",
            "http://127.0.0.1:8911",
            "--oidc-config",
            str(OUT / "oidc-config.json"),
            "--trust-config",
            str(OUT / "trust.json"),
            "--namespaces-table",
            NAMESPACES_TABLE,
            "--openapi-dir",
            "smithy-generated/openapi/openapi",
            "--enable-namespace-management",
            "--control-state-dir",
            str(STATE),
            "--audit-jsonl",
            str(OUT / "audit.jsonl"),
        ],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(60):
        try:
            requests.get(f"{API_URL}/", timeout=1)
            return process
        except requests.ConnectionError:
            time.sleep(0.5)
    raise SystemExit("restarted API did not come up")


def main() -> None:
    api_pid = int(sys.argv[1])
    client = db()
    evidence = Evidence(OUT / "n05-evidence.jsonl")
    admin = login("admin")
    suffix = uuid.uuid4().hex[:8]
    name = f"n05-kill-{suffix}"
    body = {
        "name": name,
        "displayName": "N05 termination drill",
        "description": "process killed between registration and activation",
        "owner": "frank@example.com",
        "clientToken": f"n05-{suffix}",
    }

    # 1) Create in a thread; kill the process the moment the name reservation
    #    lands (post-reservation, pre/during activation).
    result: dict[str, Any] = {}

    def post() -> None:
        try:
            response = requests.post(
                f"{API_URL}/namespaces", json=body, headers={"Authorization": f"Bearer {admin}"}, timeout=30
            )
            result["status"] = response.status_code
            result["text"] = response.text[:200]
        except requests.RequestException as exc:
            result["error"] = type(exc).__name__

    worker = threading.Thread(target=post)
    worker.start()
    killed = False
    deadline = time.time() + 30
    while time.time() < deadline:
        found = client.get_item(
            TableName=NAMESPACES_TABLE,
            Key={"PK": {"S": f"NS_NAME#{name}"}, "SK": {"S": "RESERVATION"}},
            ConsistentRead=True,
        ).get("Item")
        if found:
            os.kill(api_pid, signal.SIGKILL)
            killed = True
            break
        time.sleep(0.002)
    worker.join(timeout=30)
    evidence.record(
        "n05.killed-at-reservation",
        "process SIGKILLed on reservation visibility; the in-flight call died",
        json.dumps({"killed": killed, "call_outcome": result}, ensure_ascii=False),
        killed and ("error" in result or result.get("status", 200) >= 500),
    )

    # 2) Strong reads on the surviving reservation/registration.
    reservation = client.get_item(
        TableName=NAMESPACES_TABLE,
        Key={"PK": {"S": f"NS_NAME#{name}"}, "SK": {"S": "RESERVATION"}},
        ConsistentRead=True,
    ).get("Item")
    state = plain(reservation) if reservation else {}
    ns_uuid = str(state.get("uuid", ""))
    intent = client.get_item(
        TableName=NAMESPACES_TABLE,
        Key={"PK": {"S": str(state.get("requestKey", ""))}, "SK": {"S": "INTENT"}},
        ConsistentRead=True,
    ).get("Item")
    metadata = client.get_item(
        TableName=NAMESPACES_TABLE,
        Key={"PK": {"S": f"NS#{ns_uuid}"}, "SK": {"S": "METADATA"}},
        ConsistentRead=True,
    ).get("Item")
    copies = sum(
        1
        for role in ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer")
        if client.get_item(
            TableName="coa-poc-roles",
            Key={"PK": {"S": f"NS#{ns_uuid}"}, "SK": {"S": f"ROLE#{role}"}},
            ConsistentRead=True,
        ).get("Item")
    )
    evidence.record(
        "n05.reservation-survived",
        "name reservation + intent PENDING + metadata RESERVED; no roles, no activation",
        json.dumps(
            {
                "uuid": ns_uuid,
                "reservation": bool(reservation),
                "intent_status": plain(intent).get("status") if intent else None,
                "metadata_status": plain(metadata).get("status") if metadata else None,
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        bool(reservation)
        and intent is not None
        and plain(intent).get("status") == "PENDING"
        and metadata is not None
        and plain(metadata).get("status") == "RESERVED"
        and copies == 0,
    )

    # 3) SQLite mapping survived; both directions conflict.
    from coa_local_control_plane.management import MANAGEMENT_OPERATOR
    from coa_model_runtime.control import ControlConflictError, LocalControl

    control = LocalControl(STATE / "control.sqlite3", admin_operators=frozenset({MANAGEMENT_OPERATOR}))
    try:
        registered = control.resolve_namespace(ns_uuid)
        name_conflict = key_conflict = False
        try:
            control.register_namespace(str(uuid.uuid4()), name, operator=MANAGEMENT_OPERATOR)
        except ControlConflictError:
            name_conflict = True
        try:
            control.register_namespace(ns_uuid, f"{name}-other", operator=MANAGEMENT_OPERATOR)
        except ControlConflictError:
            key_conflict = True
        evidence.record(
            "n05.mapping-both-directions-conflict",
            "registration kept; a second UUID on the key and the UUID on a second key both conflict",
            json.dumps(
                {
                    "registered": getattr(registered, "domain_key", None) == name,
                    "name_conflict": name_conflict,
                    "key_conflict": key_conflict,
                },
                ensure_ascii=False,
            ),
            getattr(registered, "domain_key", None) == name and name_conflict and key_conflict,
        )
    finally:
        control.close()

    evidence.close()
    print("N05 phase A complete: killed, reservation survived, mappings conflict")


if __name__ == "__main__":
    main()
