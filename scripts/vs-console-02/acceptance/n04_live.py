# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N04 server-driven round: the clientToken replay matrix over the LIVE adapter.

Covers task 6.4's对照矩阵 against the real adapter on 8912 with real tokens:

- the same token replays the saved 201 (marker header, unchanged records);
- the same token with changed fields is a 409 token-content conflict;
- a different token on the same name is a 409 name conflict;
- an omitted token on the same name is a 409 name conflict (tokenless intents
  are recovery handles, never replays);
- the same token reused by ANOTHER principal does not leak the first response —
  it is a fresh request that hits the name conflict;
- after the owner binding is revoked, a replay of the delegated request still
  returns the saved 201 but does NOT re-create the owner grant.
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence, call, login, summary  # noqa: E402

ACCEPTANCE = Path(__file__).resolve().parent
OUT = ACCEPTANCE / "out"
RRM_TABLE = "coa-poc-resource-role-mappings"


def client() -> Any:
    return boto3.client(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:18080",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )


def audit_reasons(subject: str, status: int) -> list[str]:
    """The audited rejection reasons of one subject's create attempts."""
    reasons = []
    with (OUT / "audit.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            entry = json.loads(line)
            if (
                entry.get("operation") == "CreateNamespace"
                and entry.get("subject") == subject
                and entry.get("status") == status
            ):
                reasons.append(str(entry.get("reason")))
    return reasons


def owner_binding(db: Any, ns_uuid: str, user: str = "frank") -> dict | None:
    result = db.get_item(
        TableName=RRM_TABLE,
        Key={"PK": {"S": f"Namespace::{ns_uuid}#User::{user}"}, "SK": {"S": "ROLE#namespace-owner"}},
        ConsistentRead=True,
    )
    return result.get("Item")


def main() -> None:
    db = client()
    evidence = Evidence(OUT / "n04-evidence.jsonl")
    admin = login("admin")
    frank = login("frank")
    suffix = uuid.uuid4().hex[:8]
    name = f"n04-replay-{suffix}"
    token = f"n04-token-{suffix}"
    body = {
        "name": name,
        "displayName": "N04 replay matrix",
        "description": "clientToken replay acceptance",
        "owner": "frank@example.com",
        "clientToken": token,
    }

    def grant_state() -> dict | None:
        """The live owner binding for the space under test (by name lookup)."""
        result = db.query(
            TableName="coa-console-02-namespaces",
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": f"NS_NAME#{name}"}},
            ConsistentRead=True,
        )
        items = result.get("Items", [])
        if not items:
            return None
        plain = {k: list(v.values())[0] for k, v in items[0].items()}
        ns_uuid = plain["uuid"]
        binding = owner_binding(db, ns_uuid)
        return {"ns_uuid": ns_uuid, "binding": binding}

    # 1) The original delegated creation.
    first = call("POST", "/namespaces", admin, body=body)
    assert first.status_code == 201, first.text
    ns_uuid = ((first.json() or {}).get("namespace") or {}).get("namespaceId") if first.status_code == 201 else None
    assert ns_uuid is not None
    before = grant_state()
    evidence.record(
        "n04.original-201",
        "201 created; exactly one owner grant for frank",
        json.dumps({"status": first.status_code, "grant": bool(before and before["binding"])}, ensure_ascii=False),
        first.status_code == 201 and ns_uuid is not None and bool(before and before["binding"]),
    )

    # 2) Same token, identical request: replay the saved response.
    replay = call("POST", "/namespaces", admin, body=body)
    same_body = replay.json() == first.json()
    evidence.record(
        "n04.same-token-replay",
        "201 identical body with the replay marker; records unchanged",
        json.dumps(
            {
                "status": replay.status_code,
                "marker": replay.headers.get("X-Idempotent-Replay"),
                "identical_body": same_body,
                "grant_unchanged": grant_state() == before,
            },
            ensure_ascii=False,
        ),
        replay.status_code == 201
        and replay.headers.get("X-Idempotent-Replay") == "true"
        and same_body
        and grant_state() == before,
    )

    # 3) Same token, changed fields: token-content conflict.
    changed = call("POST", "/namespaces", admin, body={**body, "displayName": "Changed"})
    got = summary(changed)
    evidence.record(
        "n04.token-content-conflict",
        "409; audited reason=token-content-conflict",
        json.dumps(got, ensure_ascii=False),
        changed.status_code == 409
        and "clientToken was already used" in (got["message"] or "")
        and "token-content-conflict" in audit_reasons("admin", 409),
    )

    # 4) Different token, same name: name conflict.
    other = call("POST", "/namespaces", admin, body={**body, "clientToken": f"n04-other-{suffix}"})
    got = summary(other)
    evidence.record(
        "n04.different-token-same-name",
        "409; audited reason=name-conflict",
        json.dumps(got, ensure_ascii=False),
        other.status_code == 409
        and "already exists" in (got["message"] or "")
        and "name-conflict" in audit_reasons("admin", 409),
    )

    # 5) Omitted token, same name: a fresh tokenless application still conflicts.
    tokenless = {key: value for key, value in body.items() if key != "clientToken"}
    omitted = call("POST", "/namespaces", admin, body=tokenless)
    got = summary(omitted)
    evidence.record(
        "n04.omitted-token-same-name",
        "409 name-conflict (tokenless retry is a plain conflict)",
        json.dumps(got, ensure_ascii=False),
        omitted.status_code == 409 and "already exists" in (got["message"] or ""),
    )

    # 6) Cross-principal token reuse: frank (temporarily platform admin) uses
    #    the SAME token value; the key is principal-scoped, so this is NOT a
    #    replay and must not leak the first response.
    platform_key = {"PK": {"S": "Platform::GLOBAL#User::frank"}, "SK": {"S": "ROLE#platform-admin"}}
    admin_platform = db.get_item(
        TableName=RRM_TABLE,
        Key={"PK": {"S": "Platform::GLOBAL#User::admin"}, "SK": {"S": "ROLE#platform-admin"}},
        ConsistentRead=True,
    )["Item"]
    frank_platform = json.loads(json.dumps(admin_platform), parse_float=lambda f: f)
    frank_platform["PK"] = {"S": platform_key["PK"]["S"]}
    frank_platform["principalKey"] = {"S": "User::frank"}
    frank_platform["principalId"] = {"S": "frank"}
    frank_platform["principalRoleKey"] = {"S": "User::frank#ROLE#platform-admin"}
    frank_platform["grantedBy"] = {"S": "admin"}
    frank_platform["grantedAt"] = {"S": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}
    db.put_item(TableName=RRM_TABLE, Item=frank_platform)
    time.sleep(2)  # the loopback GSI propagates asynchronously
    try:
        cross = call("POST", "/namespaces", frank, body=body)
        got = summary(cross)
        leaked = "namespaceId" in (cross.text or "")
        evidence.record(
            "n04.cross-principal-reuse",
            "409 name-conflict, not a replay; the saved response does not leak",
            json.dumps({"got": got, "leaked": leaked}, ensure_ascii=False),
            cross.status_code == 409
            and "already exists" in (got["message"] or "")
            and "name-conflict" in audit_reasons("frank", 409)
            and not leaked,
        )
    finally:
        db.delete_item(TableName=RRM_TABLE, Key=platform_key)

    # 7) Revoke the owner, then replay: the saved 201 returns but the grant is
    #    NOT re-created.
    binding = owner_binding(db, ns_uuid)
    assert binding is not None
    db.delete_item(
        TableName=RRM_TABLE,
        Key={"PK": binding["PK"], "SK": binding["SK"]},
    )
    replay_after_revoke = call("POST", "/namespaces", admin, body=body)
    after = owner_binding(db, ns_uuid)
    evidence.record(
        "n04.replay-after-owner-revoked",
        "201 replay; the owner grant is not re-created",
        json.dumps(
            {
                "status": replay_after_revoke.status_code,
                "marker": replay_after_revoke.headers.get("X-Idempotent-Replay"),
                "grant_recreated": after is not None,
            },
            ensure_ascii=False,
        ),
        replay_after_revoke.status_code == 201
        and replay_after_revoke.headers.get("X-Idempotent-Replay") == "true"
        and after is None,
    )
    db.put_item(TableName=RRM_TABLE, Item=binding)
    restored = owner_binding(db, ns_uuid)
    evidence.record(
        "n04.binding-restored",
        "frank's owner binding restored verbatim",
        f"restored={restored is not None}",
        restored is not None,
    )

    evidence.close()
    print("N04 server-driven round complete")


if __name__ == "__main__":
    main()
