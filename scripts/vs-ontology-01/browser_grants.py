# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Temporarily change one namespace grant or status for browser acceptance.

The O03 cross-domain denial needs a principal that is an owner in one domain
but not in another; O04 needs an archived domain. The local fixture has only
one owner and one platform viewer, so this script withdraws a namespace role
or flips a namespace status for the duration of the assertion and restores
the exact item afterwards.

No password, token or signed URL is read or written here. The backup holds
only the DynamoDB role-mapping item or status value needed to restore the
fixture.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from coa_mcp.local_auth.endpoint import from_process_env, install


def _principal_id(email: str) -> str:
    trust_path = Path.home() / ".config/coa/regression/onto01/trust.json"
    trust = json.loads(trust_path.read_text(encoding="utf-8"))
    for principal in trust.get("principals", {}).values():
        if principal.get("email") == email:
            return str(principal["user_id"])
    raise SystemExit("No trusted principal matches the supplied email")


def _table():
    install(from_process_env())
    import boto3

    return boto3.resource("dynamodb").Table(os.environ["COA_AUTH_RRM_TABLE"])


def _state_table():
    install(from_process_env())
    import boto3

    return boto3.resource("dynamodb").Table(os.environ["NAMESPACES_TABLE"])


def _key(namespace: str, principal_id: str) -> dict[str, str]:
    return {
        "PK": f"Namespace::{namespace}#User::{principal_id}",
        "SK": "ROLE#namespace-owner",
    }


def _namespace_key(namespace: str) -> dict[str, str]:
    return {"PK": f"NS#{namespace}", "SK": "METADATA"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("withdraw", "restore", "archive", "unarchive"),
    )
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--email")
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()

    if args.action in {"archive", "unarchive"}:
        key = _namespace_key(args.namespace)
        table = _state_table()
        if args.action == "archive":
            item = table.get_item(Key=key).get("Item")
            if not item:
                raise SystemExit("The namespace metadata row was not found")
            args.backup.parent.mkdir(parents=True, exist_ok=True)
            args.backup.write_text(
                json.dumps({"status": item.get("status")}, sort_keys=True),
                encoding="utf-8",
            )
            status = "ARCHIVED"
        else:
            if not args.backup.is_file():
                raise SystemExit("No namespace status backup exists to restore")
            status = json.loads(args.backup.read_text(encoding="utf-8"))["status"]
        table.update_item(
            Key=key,
            UpdateExpression="SET #status = :status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": status},
        )
        print("archived" if args.action == "archive" else "unarchived")
        return 0

    if not args.email:
        raise SystemExit("--email is required for grant changes")
    principal_id = _principal_id(args.email)
    key = _key(args.namespace, principal_id)
    table = _table()

    if args.action == "withdraw":
        item = table.get_item(Key=key).get("Item")
        if not item:
            raise SystemExit("The namespace-owner grant to withdraw was not found")
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        args.backup.write_text(json.dumps(item, default=str, sort_keys=True), encoding="utf-8")
        table.delete_item(Key=key)
        print("withdrawn")
        return 0

    if not args.backup.is_file():
        raise SystemExit("No grant backup exists to restore")
    item = json.loads(args.backup.read_text(encoding="utf-8"))
    table.put_item(
        Item=item,
        ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
    )
    print("restored")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
