# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N07 server-driven round: role copies by UUID, owner boundaries, missing template.

- The four role copies of one live namespace are verified against their
  NAMESPACE_TEMPLATE sources field by field (name, description, scope,
  cedarPolicy) — the policies the Cedar layer loads come from those copies.
- The owner (frank) reaches his space (list + detail 200) but cannot create a
  new namespace and cannot read another domain's space (403, no leak).
- Deleting one NAMESPACE_TEMPLATE row makes creation fail 503 at the template
  stage with NOTHING activated (intent PENDING, metadata RESERVED, no copies,
  no grant, invisible); restoring the template and replaying the SAME request
  completes with the reserved UUID.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence, call, login, summary  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
NAMESPACES_TABLE = "coa-console-02-namespaces"
ROLES_TABLE = "coa-poc-roles"
RRM_TABLE = "coa-poc-resource-role-mappings"
ROLES = ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer")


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
    evidence = Evidence(OUT / "n07-evidence.jsonl")
    admin = login("admin")
    frank = login("frank")

    # 0) One frank-owned namespace from an earlier round.
    target = None
    last = None
    while True:
        kw = {"TableName": NAMESPACES_TABLE, "ConsistentRead": True}
        if last:
            kw["ExclusiveStartKey"] = last
        result = client.scan(**kw)
        for item in result.get("Items", []):
            record = plain(item)
            if record.get("owner") == "frank@example.com" and record.get("status") == "ACTIVE":
                target = record
                break
        last = result.get("LastEvaluatedKey")
        if target or not last:
            break
    assert target is not None
    ns_uuid = target["namespaceId"]
    ns_name = target["name"]

    # 1) The four role copies match their templates field by field.
    mismatches = []
    for role in ROLES:
        copy = client.get_item(
            TableName=ROLES_TABLE,
            Key={"PK": {"S": f"NS#{ns_uuid}"}, "SK": {"S": f"ROLE#{role}"}},
            ConsistentRead=True,
        ).get("Item")
        template = client.get_item(
            TableName=ROLES_TABLE,
            Key={"PK": {"S": "NAMESPACE_TEMPLATE"}, "SK": {"S": f"ROLE#{role}"}},
            ConsistentRead=True,
        ).get("Item")
        if copy is None or template is None:
            mismatches.append({"role": role, "copy": copy is not None, "template": template is not None})
            continue
        c, t = plain(copy), plain(template)
        for field in ("name", "description", "scope", "cedarPolicy"):
            if c.get(field) != t.get(field):
                mismatches.append({"role": role, "field": field})
    evidence.record(
        "n07.role-copies-by-uuid",
        "four NS#<uuid> copies with name/description/scope/cedarPolicy equal to the templates",
        json.dumps({"namespace": ns_name, "mismatches": mismatches}, ensure_ascii=False),
        not mismatches,
    )

    # 2) Owner visibility and boundaries.
    listing = call("GET", "/namespaces?maxResults=100", frank)
    in_list = ns_name in json.dumps(listing.json() or {})
    detail = call("GET", f"/namespaces/{ns_uuid}", frank)
    evidence.record(
        "n07.owner-views-target",
        "owner lists and reads the owned space",
        json.dumps({"in_list": in_list, "detail": detail.status_code}, ensure_ascii=False),
        in_list and detail.status_code == 200,
    )

    # A second, admin-only space (owner admin@example.com) stays invisible.
    other = None
    last = None
    while True:
        kw = {"TableName": NAMESPACES_TABLE, "ConsistentRead": True}
        if last:
            kw["ExclusiveStartKey"] = last
        result = client.scan(**kw)
        for item in result.get("Items", []):
            record = plain(item)
            if record.get("owner") == "admin@example.com" and record.get("status") == "ACTIVE":
                other = record
                break
        last = result.get("LastEvaluatedKey")
        if other or not last:
            break
    assert other is not None
    cross = call("GET", f"/namespaces/{other['namespaceId']}", frank)
    body = cross.json() if cross.headers.get("content-type", "").startswith("application/json") else {}
    leaked = other["name"] in json.dumps(body)
    evidence.record(
        "n07.owner-cannot-cross-domain",
        "403 on another domain's space without any content leak",
        json.dumps({"status": cross.status_code, "leaked": leaked}, ensure_ascii=False),
        cross.status_code == 403 and not leaked,
    )

    create = call(
        "POST",
        "/namespaces",
        frank,
        body={
            "name": f"n07-owner-forbidden-{uuid.uuid4().hex[:8]}",
            "displayName": "N07 owner create",
            "owner": "frank@example.com",
            "clientToken": f"n07-owner-{uuid.uuid4().hex[:8]}",
        },
    )
    evidence.record(
        "n07.owner-cannot-create",
        "403 when the domain owner attempts a platform create",
        json.dumps(summary(create), ensure_ascii=False),
        create.status_code == 403,
    )

    # 3) Missing template: creation fails at the template stage, nothing activates.
    template_key = {"PK": {"S": "NAMESPACE_TEMPLATE"}, "SK": {"S": "ROLE#data-steward"}}
    missing_template = client.get_item(TableName=ROLES_TABLE, Key=template_key, ConsistentRead=True)["Item"]
    client.delete_item(TableName=ROLES_TABLE, Key=template_key)
    probe_name = f"n07-missing-template-{uuid.uuid4().hex[:8]}"
    probe_body = {
        "name": probe_name,
        "displayName": "N07 missing template",
        "owner": "frank@example.com",
        "clientToken": f"n07-missing-{uuid.uuid4().hex[:8]}",
    }
    try:
        response = call("POST", "/namespaces", admin, body=probe_body)
        got = summary(response)
        reservation = client.get_item(
            TableName=NAMESPACES_TABLE,
            Key={"PK": {"S": f"NS_NAME#{probe_name}"}, "SK": {"S": "RESERVATION"}},
            ConsistentRead=True,
        ).get("Item")
        reserved_uuid = plain(reservation).get("uuid") if reservation else None
        metadata = (
            client.get_item(
                TableName=NAMESPACES_TABLE,
                Key={"PK": {"S": f"NS#{reserved_uuid}"}, "SK": {"S": "METADATA"}},
                ConsistentRead=True,
            ).get("Item")
            if reserved_uuid
            else None
        )
        grant = (
            client.get_item(
                TableName=RRM_TABLE,
                Key={"PK": {"S": f"Namespace::{reserved_uuid}#User::frank"}, "SK": {"S": "ROLE#namespace-owner"}},
                ConsistentRead=True,
            ).get("Item")
            if reserved_uuid
            else None
        )
        copies = (
            client.query(
                TableName=ROLES_TABLE,
                KeyConditionExpression="PK = :pk",
                ExpressionAttributeValues={":pk": {"S": f"NS#{reserved_uuid}"}},
                ConsistentRead=True,
            ).get("Count", 0)
            if reserved_uuid
            else 0
        )
        detail_probe = call("GET", f"/namespaces/{reserved_uuid}", admin) if reserved_uuid else None
        evidence.record(
            "n07.missing-template-no-activation",
            "503 template stage; reservation kept, nothing activated, space invisible",
            json.dumps(
                {
                    "got": got,
                    "metadata_status": plain(metadata).get("status") if metadata else None,
                    "owner_grant": bool(grant),
                    "role_copies": copies,
                    "detail": detail_probe.status_code if detail_probe is not None else None,
                },
                ensure_ascii=False,
            ),
            response.status_code == 503
            and metadata is not None
            and plain(metadata).get("status") == "RESERVED"
            and grant is None
            and copies == 0
            and detail_probe is not None
            and detail_probe.status_code == 404,
        )
    finally:
        client.put_item(TableName=ROLES_TABLE, Item=missing_template)

    # 4) Restore + replay the SAME request: the pending reservation completes.
    recovered = call("POST", "/namespaces", admin, body=probe_body)
    recovered_body = recovered.json() or {}
    recovered_uuid = (recovered_body.get("namespace") or {}).get("namespaceId")
    grant = client.get_item(
        TableName=RRM_TABLE,
        Key={"PK": {"S": f"Namespace::{recovered_uuid}#User::frank"}, "SK": {"S": "ROLE#namespace-owner"}},
        ConsistentRead=True,
    ).get("Item")
    copies = (
        client.query(
            TableName=ROLES_TABLE,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": f"NS#{recovered_uuid}"}},
            ConsistentRead=True,
        ).get("Count", 0)
        if recovered_uuid
        else 0
    )
    evidence.record(
        "n07.missing-template-recovery",
        "201 with the reserved UUID after the template is restored; one grant, four copies",
        json.dumps(
            {
                "status": recovered.status_code,
                "uuid_match": recovered_uuid == (plain(reservation).get("uuid") if reservation else None),
                "owner_grant": bool(grant),
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        recovered.status_code == 201
        and recovered_uuid == (plain(reservation).get("uuid") if reservation else None)
        and bool(grant)
        and copies == 4,
    )

    evidence.close()
    print("N07 server-driven round complete")


if __name__ == "__main__":
    main()
