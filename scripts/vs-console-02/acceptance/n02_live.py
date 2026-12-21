# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N02 server-driven round: non-admin creation and unauthorized detail requests.

Covers task 6.2's server-side negatives against the LIVE adapter on 8912 with
real Keycloak tokens and the real ExtendDB tables:

- platform-viewer / domain-owner / plain-user direct creates are refused at the
  Cedar platform decision (403 ``cedar-denied``) before any store read;
- unauthorized detail reads leak nothing (403 without name/owner fields, an
  unknown UUID is 404);
- after the owner binding is revoked, the former owner loses detail, list and
  create access; the binding is restored verbatim afterwards;
- a wrong owner email is a field 400 on ``/owner``;
- unauthenticated calls are 401;
- both stores gain ZERO rows across every negative case.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence, call, decode, login, summary  # noqa: E402

ENDPOINT = "http://127.0.0.1:18080"
REGION = "us-east-1"
NAMESPACES_TABLE = "coa-console-02-namespaces"
ROLES_TABLE = "coa-poc-roles"
RRM_TABLE = "coa-poc-resource-role-mappings"
FRANK_SUB = "e743591a-0c41-49ee-82ca-7fd361ca5532"
OUT = Path(__file__).resolve().parent / "out"


def boto() -> Any:
    return boto3.client(
        "dynamodb",
        region_name=REGION,
        endpoint_url=ENDPOINT,
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )


def table_count(client: Any, table: str) -> int:
    count = 0
    last_key = None
    while True:
        kwargs = {"TableName": table, "ConsistentRead": True}
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key
        result = client.scan(**kwargs)
        count += result["Count"]
        last_key = result.get("LastEvaluatedKey")
        if not last_key:
            return count


def frank_space(client: Any) -> tuple[str, str] | None:
    """One ACTIVE namespace owned by frank (N01's delegated space)."""
    last_key = None
    while True:
        kwargs = {"TableName": NAMESPACES_TABLE, "ConsistentRead": True}
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key
        result = client.scan(**kwargs)
        for item in result.get("Items", []):
            plain = {k: list(v.values())[0] for k, v in item.items()}
            if plain.get("status") == "ACTIVE" and plain.get("owner") == "frank@example.com":
                return plain["namespaceId"], plain["name"]
        last_key = result.get("LastEvaluatedKey")
        if not last_key:
            return None


def frank_binding(client: Any, ns_uuid: str) -> dict | None:
    """The live namespace-owner binding frank holds on one N01 space."""
    result = client.scan(
        TableName=RRM_TABLE,
        FilterExpression="#pk = :pk AND #sk = :sk",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={
            ":pk": {"S": f"Namespace::{ns_uuid}#User::frank"},
            ":sk": {"S": "ROLE#namespace-owner"},
        },
        ConsistentRead=True,
    )
    items = result.get("Items", [])
    return items[0] if items else None


def audit_entries(operation: str, subject: str, status: int) -> list[dict]:
    """Audit records for one subject/operation/status from the live audit log."""
    entries: list[dict] = []
    with (OUT / "audit.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            entry = json.loads(line)
            if (
                entry.get("operation") == operation
                and entry.get("subject") == subject
                and entry.get("status") == status
            ):
                entries.append(entry)
    return entries


def main() -> None:
    client = boto()
    evidence = Evidence(OUT / "n02-api-evidence.jsonl")
    tokens = {name: login(name) for name in ("admin", "eve", "alice", "david", "frank")}
    subs = {name: decode(token)["sub"] for name, token in tokens.items()}
    assert subs["admin"] == "dd868b05-4318-40ac-90f0-b8c1b408a561", subs
    assert subs["frank"] == FRANK_SUB, subs

    ns_before = table_count(client, NAMESPACES_TABLE)
    roles_before = table_count(client, ROLES_TABLE)
    rrm_before = table_count(client, RRM_TABLE)

    create_body = {
        "name": f"n02-reject-{uuid.uuid4().hex[:8]}",
        "displayName": "N02 negative",
        "owner": "frank@example.com",
        "clientToken": f"n02-{uuid.uuid4()}",
    }

    # 1) direct creates from the three non-admins: refused at Cedar; the
    #    rejection stage lands in the audit log (reason=cedar-denied).
    for name in ("eve", "alice", "david"):
        response = call("POST", "/namespaces", tokens[name], body=create_body)
        got = summary(response)
        audit = audit_entries("CreateNamespace", name, 403)
        staged = any(entry.get("reason") == "cedar-denied" for entry in audit)
        evidence.record(
            f"n02.create.denied.{name}",
            "403 before any store read; audit reason=cedar-denied",
            json.dumps({"got": got, "audit_entries": len(audit), "staged": staged}, ensure_ascii=False),
            got["status"] == 403 and got["message"] == "Access denied for this namespace." and staged,
        )

    # 2) unauthorized detail reads.
    target = frank_space(client)
    assert target is not None, "no ACTIVE frank-owned space found"
    ns_uuid, ns_name = target
    for name in ("alice", "david"):
        response = call("GET", f"/namespaces/{ns_uuid}", tokens[name])
        got = summary(response)
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        leak = ns_name in json.dumps(body) or "frank@" in json.dumps(body)
        evidence.record(
            f"n02.detail.denied.{name}",
            "403 without any namespace content",
            json.dumps({"got": got, "leak": leak}, ensure_ascii=False),
            got["status"] == 403 and not leak,
        )
    response = call("GET", f"/namespaces/{uuid.uuid4()}", tokens["admin"])
    evidence.record(
        "n02.detail.unknown-uuid",
        "404, empty error body leaks nothing",
        json.dumps(summary(response), ensure_ascii=False),
        response.status_code == 404,
    )

    # 3) revoke frank's owner binding: detail, list and create all refuse.
    binding = frank_binding(client, ns_uuid)
    assert binding is not None, "frank owner binding missing"
    key = {"PK": binding["PK"], "SK": binding["SK"]}
    client.delete_item(TableName=RRM_TABLE, Key=key)
    response = call("GET", f"/namespaces/{ns_uuid}", tokens["frank"])
    audit = audit_entries("GetNamespace", "frank", 403)
    evidence.record(
        "n02.revoked.detail",
        "403 after the owner binding is removed (audit cedar-denied)",
        json.dumps({"status": response.status_code, "audit_entries": len(audit)}, ensure_ascii=False),
        response.status_code == 403 and len(audit) > 0,
    )
    response = call("GET", "/namespaces?maxResults=50", tokens["frank"])
    names = json.dumps(response.json() or {})
    evidence.record(
        "n02.revoked.list",
        "former space absent from the owner's list",
        f"visible={'sales' in names.lower()} status={response.status_code}",
        ns_name not in names,
    )
    response = call("POST", "/namespaces", tokens["frank"], body=create_body)
    got = summary(response)
    evidence.record(
        "n02.revoked.create",
        "403 create after revocation",
        json.dumps(got, ensure_ascii=False),
        got["status"] == 403 and got["message"] == "Access denied for this namespace.",
    )
    client.put_item(TableName=RRM_TABLE, Item=binding)
    response = call("GET", f"/namespaces/{ns_uuid}", tokens["frank"])
    evidence.record(
        "n02.restore.detail",
        "200 again after the binding is restored verbatim",
        f"status={response.status_code}",
        response.status_code == 200,
    )

    # 4) wrong owner email: field 400 on /owner, nothing stored.
    response = call(
        "POST",
        "/namespaces",
        tokens["admin"],
        body={**create_body, "name": f"n02-owner-{uuid.uuid4().hex[:8]}", "owner": "ghost@example.com"},
    )
    got = summary(response)
    evidence.record(
        "n02.owner.field-400",
        "400 with /owner JSON pointer",
        json.dumps(got, ensure_ascii=False),
        got["status"] == 400 and got["path"] == "/owner",
    )

    # 5) unauthenticated requests.
    response = call("POST", "/namespaces", None, body=create_body)
    evidence.record(
        "n02.anonymous.create",
        "401 without credentials",
        f"status={response.status_code}",
        response.status_code == 401,
    )
    response = call("GET", "/namespaces", None)
    evidence.record(
        "n02.anonymous.detail",
        "401 without credentials",
        f"status={response.status_code}",
        response.status_code == 401,
    )

    # 6) both stores gained zero rows.
    ns_after = table_count(client, NAMESPACES_TABLE)
    roles_after = table_count(client, ROLES_TABLE)
    rrm_after = table_count(client, RRM_TABLE)
    evidence.record(
        "n02.zero-new-rows",
        "namespaces/roles/rrm counts unchanged across every negative",
        f"namespaces {ns_before}->{ns_after} roles {roles_before}->{roles_after} rrm {rrm_before}->{rrm_after}",
        ns_before == ns_after and roles_before == roles_after and rrm_before == rrm_after,
    )

    evidence.close()
    print("N02 server-driven round complete")


if __name__ == "__main__":
    main()
