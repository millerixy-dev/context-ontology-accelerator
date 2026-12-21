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

import contextlib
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

from live_common import Evidence, call, login  # noqa: E402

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

    # 4) Owner re-binding: the pending intent refuses a different resolved owner.
    trust_path = OUT / "trust.json"
    original_trust = trust_path.read_text(encoding="utf-8")
    config = json.loads(original_trust)
    principals = config.get("principals", config)
    frank_record = next(
        record for record in principals.values() if str(record.get("email", "")).lower() == "frank@example.com"
    )
    swapped = dict(frank_record)
    swapped["user_id"] = "carol"
    frank_record.update(swapped)
    trust_path.write_text(json.dumps(config), encoding="utf-8")
    try:
        spawn_api()
        response = call("POST", "/namespaces", login("admin"), body=body)
        message = ""
        with contextlib.suppress(ValueError):
            message = str((response.json() or {}).get("message", ""))
        evidence.record(
            "n05.owner-rebind-refused",
            "409 owner-reassigned while the trusted config resolves a different owner",
            f"status={response.status_code} message={message}",
            response.status_code == 409 and "no longer resolves" in message,
        )
    finally:
        trust_path.write_text(original_trust, encoding="utf-8")

    # 5) Operator de-privileged: the replay is refused before any recovery read.
    from coa_common.dao import DynamoDBDAO

    dao = DynamoDBDAO(RRM_TABLE, region="us-east-1")
    binding = dao.get({"PK": "Platform::GLOBAL#User::admin", "SK": "ROLE#platform-admin"}, consistent_read=True)
    assert binding is not None
    dao.delete({"PK": binding["PK"], "SK": binding["SK"]})
    time.sleep(2)  # loopback GSI propagation
    try:
        response = call("POST", "/namespaces", login("admin"), body=body)
        evidence.record(
            "n05.operator-deprivileged",
            "403 while the operator lost manageNamespace",
            f"status={response.status_code}",
            response.status_code == 403,
        )
    finally:
        dao.put(binding)
        time.sleep(2)

    # 6) Restart invisibility + the SAME request recovers.
    detail = call("GET", f"/namespaces/{ns_uuid}", login("admin"))
    listing = call("GET", "/namespaces?maxResults=100", login("admin"))
    names_blob = json.dumps(listing.json() or {})
    evidence.record(
        "n05.reserved-invisible-after-restart",
        "reserved space is a 404 and absent from the list",
        json.dumps({"detail": detail.status_code, "in_list": name in names_blob}, ensure_ascii=False),
        detail.status_code == 404 and name not in names_blob,
    )

    recovered = call("POST", "/namespaces", login("admin"), body=body)
    recovered_body = recovered.json() or {}
    recovered_uuid = (recovered_body.get("namespace") or {}).get("namespaceId")
    copies = sum(
        1
        for role in ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer")
        if client.get_item(
            TableName="coa-poc-roles",
            Key={"PK": {"S": f"NS#{ns_uuid}"}, "SK": {"S": f"ROLE#{role}"}},
            ConsistentRead=True,
        ).get("Item")
    )
    grant = client.get_item(
        TableName=RRM_TABLE,
        Key={"PK": {"S": f"Namespace::{ns_uuid}#User::frank"}, "SK": {"S": "ROLE#namespace-owner"}},
        ConsistentRead=True,
    ).get("Item")
    metadata = client.get_item(
        TableName=NAMESPACES_TABLE,
        Key={"PK": {"S": f"NS#{ns_uuid}"}, "SK": {"S": "METADATA"}},
        ConsistentRead=True,
    ).get("Item")
    evidence.record(
        "n05.recovery-same-uuid",
        "201 with the reserved UUID and domain key; one grant, four copies, ACTIVE",
        json.dumps(
            {
                "status": recovered.status_code,
                "uuid_match": recovered_uuid == ns_uuid,
                "metadata_status": plain(metadata).get("status") if metadata else None,
                "owner_grant": bool(grant),
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        recovered.status_code == 201
        and recovered_uuid == ns_uuid
        and metadata is not None
        and plain(metadata).get("status") == "ACTIVE"
        and bool(grant)
        and copies == 4,
    )

    evidence.close()
    print("N05 server-driven round complete")


if __name__ == "__main__":
    main()
