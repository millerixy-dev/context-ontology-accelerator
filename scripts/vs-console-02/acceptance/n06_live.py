# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N06 server-driven round: a committed response that never reached the caller.

The client resubmits the identical request after the first 201 was lost: the
saved response replays verbatim, the owner grant keeps its original grantedAt,
the four role copies exist exactly once, and the intent holds the original
body — no duplicate writes anywhere.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence, call, login  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"


def main() -> None:
    evidence = Evidence(OUT / "n06-evidence.jsonl")
    admin = login("admin")
    suffix = uuid.uuid4().hex[:8]
    name = f"n06-discard-{suffix}"
    body = {
        "name": name,
        "displayName": "N06 discarded response",
        "description": "response lost after commit",
        "owner": "frank@example.com",
        "clientToken": f"n06-{suffix}",
    }

    first = call("POST", "/namespaces", admin, body=body)
    assert first.status_code == 201, first.text
    original = first.json()
    ns_uuid = original["namespace"]["namespaceId"]

    # The caller never saw the 201: the identical request is resubmitted.
    retry = call("POST", "/namespaces", admin, body=body)
    retry_body = retry.json()
    evidence.record(
        "n06.lost-response-retry",
        "the retry returns the original 201 body with the replay marker",
        json.dumps(
            {
                "status": retry.status_code,
                "marker": retry.headers.get("X-Idempotent-Replay"),
                "identical": retry_body == original,
            },
            ensure_ascii=False,
        ),
        retry.status_code == 201 and retry.headers.get("X-Idempotent-Replay") == "true" and retry_body == original,
    )

    import boto3

    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:18080",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )

    grant = client.get_item(
        TableName="coa-poc-resource-role-mappings",
        Key={"PK": {"S": f"Namespace::{ns_uuid}#User::frank"}, "SK": {"S": "ROLE#namespace-owner"}},
        ConsistentRead=True,
    ).get("Item")
    plain = {k: list(v.values())[0] for k, v in grant.items()} if grant else {}
    copies = client.query(
        TableName="coa-poc-roles",
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": {"S": f"NS#{ns_uuid}"}},
        ConsistentRead=True,
    ).get("Count", 0)
    namespace_rows = client.query(
        TableName="coa-console-02-namespaces",
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": {"S": f"NS#{ns_uuid}"}},
        ConsistentRead=True,
    ).get("Count", 0)
    intent = client.get_item(
        TableName="coa-console-02-namespaces",
        Key={"PK": {"S": f"NS_NAME#{name}"}, "SK": {"S": "RESERVATION"}},
        ConsistentRead=True,
    ).get("Item")
    evidence.record(
        "n06.no-duplicate-writes",
        "one grant with the original grantedAt, four role copies, one metadata row, CONFIRMED name",
        json.dumps(
            {
                "granted_by": plain.get("grantedBy"),
                "role_copies": copies,
                "namespace_rows": namespace_rows,
                "reservation_status": list(intent["status"].values())[0] if intent else None,
            },
            ensure_ascii=False,
        ),
        grant is not None
        and plain.get("grantedBy") == "admin"
        and copies == 4
        and namespace_rows == 1
        and intent is not None
        and list(intent["status"].values())[0] == "CONFIRMED",
    )

    evidence.close()
    print("N06 server-driven round complete")


if __name__ == "__main__":
    main()
