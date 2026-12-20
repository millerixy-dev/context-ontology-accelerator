# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Create the two grant tables and their ALL-projection indexes on ExtendDB."""

from __future__ import annotations

import time
from typing import Any

from botocore.exceptions import ClientError


def table_definitions(roles_table: str, rrm_table: str) -> list[dict[str, Any]]:
    """Return v0.4.0 AuthnzStack-compatible CreateTable parameters."""
    roles = {
        "TableName": roles_table,
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        "BillingMode": "PAY_PER_REQUEST",
    }
    rrm = {
        "TableName": rrm_table,
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "principalKey", "AttributeType": "S"},
            {"AttributeName": "resourceRoleKey", "AttributeType": "S"},
            {"AttributeName": "namespaceKey", "AttributeType": "S"},
            {"AttributeName": "principalRoleKey", "AttributeType": "S"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "PrincipalIndex",
                "KeySchema": [
                    {"AttributeName": "principalKey", "KeyType": "HASH"},
                    {"AttributeName": "resourceRoleKey", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "NamespaceGrantsIndex",
                "KeySchema": [
                    {"AttributeName": "namespaceKey", "KeyType": "HASH"},
                    {"AttributeName": "principalRoleKey", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        "BillingMode": "PAY_PER_REQUEST",
    }
    return [roles, rrm]


def ensure_tables(client: Any, roles_table: str, rrm_table: str, *, timeout_s: float = 60.0) -> dict[str, str]:
    """Create tables if absent and wait until ACTIVE; repeated calls are idempotent."""
    statuses: dict[str, str] = {}
    for definition in table_definitions(roles_table, rrm_table):
        name = definition["TableName"]
        try:
            client.describe_table(TableName=name)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
                raise
            client.create_table(**definition)
        deadline = time.monotonic() + timeout_s
        while True:
            status = client.describe_table(TableName=name)["Table"]["TableStatus"]
            statuses[name] = status
            if status == "ACTIVE":
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"table not ready: {name} ({status})")
            time.sleep(0.5)
    return statuses
