# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N05 phase B: owner re-binding, operator de-privilege, recovery on restart.

Runs after the API was restarted by the operator (the phase A process was
SIGKILLed mid-activation). The pending intent from phase A is recovered by
name via the live tables.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import boto3

ACCEPTANCE = Path(__file__).resolve().parent
OUT = ACCEPTANCE / "out"
STATE = ACCEPTANCE / "state"
RRM_TABLE = "coa-poc-resource-role-mappings"
NAMESPACES_TABLE = "coa-console-02-namespaces"

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import os  # noqa: E402

for _key, _value in {
    "COA_AUTH_ENDPOINT": "http://127.0.0.1:18080",
    "COA_AUTH_ENDPOINT_PORT": "18080",
    "COA_AUTH_REGION": "us-east-1",
    "COA_AUTH_ROLES_TABLE": "coa-poc-roles",
    "COA_AUTH_RRM_TABLE": RRM_TABLE,
    "AWS_REGION": "us-east-1",
    "COA_AUTH_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    "COA_AUTH_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
}.items():
    os.environ.setdefault(_key, _value)

from coa_mcp.local_auth.endpoint import from_process_env as _from_process_env  # noqa: E402
from coa_mcp.local_auth.endpoint import install as _install  # noqa: E402

_install(_from_process_env())

from live_common import Evidence, call, login  # noqa: E402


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


def main() -> None:
    client = db()
    evidence = Evidence(OUT / "n05-evidence.jsonl")
    # Recover the pending phase-A intent by name prefix.
    pending = None
    last = None
    while True:
        kw = {"TableName": NAMESPACES_TABLE, "ConsistentRead": True}
        if last:
            kw["ExclusiveStartKey"] = last
        result = client.scan(**kw)
        for item in result.get("Items", []):
            record = plain(item)
            if (
                record.get("SK") == "INTENT"
                and record.get("status") == "PENDING"
                and str(record.get("name", "")).startswith("n05-kill-")
            ):
                pending = record
        last = result.get("LastEvaluatedKey")
        if not last:
            break
    assert pending is not None, "no pending n05 intent found"
    name = pending["name"]
    ns_uuid = pending["uuid"]
    body = {
        "name": name,
        "displayName": "N05 termination drill",
        "description": "process killed between registration and activation",
        "owner": "frank@example.com",
        "clientToken": f"n05-{name.split('-')[-1]}",
    }

    # 4) Owner re-binding: the pending intent refuses a different resolved owner.
    # The trusted config stays valid (unique emails): frank's email moves away
    # and carol's email becomes frank@example.com, so the SAME request body
    # resolves its owner to a different principal.
    trust_path = OUT / "trust.json"
    original_trust = trust_path.read_text(encoding="utf-8")
    config = json.loads(original_trust)
    principals = config.get("principals", config)
    by_email = {str(record.get("email", "")).lower(): record for record in principals.values()}
    by_email["frank@example.com"]["email"] = "frank-moved@example.com"
    by_email["carol@example.com"]["email"] = "frank@example.com"
    trust_path.write_text(json.dumps(config), encoding="utf-8")
    try:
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
