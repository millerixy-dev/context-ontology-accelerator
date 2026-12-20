# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""按基线 CDK 建立两张授权表与两个全量投影索引，并提供独立读回。"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .config import ROLES_TABLE, RRM_TABLE


def table_definitions() -> dict[str, dict[str, Any]]:
    """返回与 v0.4.0 AuthnzStack 一致的建表参数。"""
    key_schema = [
        {"AttributeName": "PK", "KeyType": "HASH"},
        {"AttributeName": "SK", "KeyType": "RANGE"},
    ]
    attributes = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    roles = {
        "TableName": os.environ.get("ROLES_TABLE_NAME", ROLES_TABLE),
        "KeySchema": key_schema,
        "AttributeDefinitions": attributes,
        "BillingMode": "PAY_PER_REQUEST",
    }
    rrm = {
        "TableName": os.environ.get("RRM_TABLE_NAME", RRM_TABLE),
        "KeySchema": key_schema,
        "AttributeDefinitions": [
            *attributes,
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
    return {"Roles": roles, "ResourceRoleMappings": rrm}


def independent_client() -> Any:
    """不经过原生 DAO 的独立客户端，用于双向核对。"""
    return boto3.client(
        "dynamodb",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL_DYNAMODB", ""),
        config=Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 0}),
    )


def ensure_tables(client: Any, *, timeout_s: float = 60.0) -> dict[str, str]:
    """建表并等待 ACTIVE；重复初始化不会报错。"""
    statuses: dict[str, str] = {}
    for definition in table_definitions().values():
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
                raise TimeoutError(f"表未就绪: {name} ({status})")
            time.sleep(0.5)
    return statuses


def gsi_projection(client: Any, table_name: str, index_name: str) -> str:
    """读取索引投影类型，用于核对 ALL。"""
    table = client.describe_table(TableName=table_name)["Table"]
    for index in table.get("GlobalSecondaryIndexes", []):
        if index["IndexName"] == index_name:
            return index["Projection"]["ProjectionType"]
    return ""


def count_items(client: Any, table_name: str) -> int:
    """独立客户端计数。"""
    return int(client.scan(TableName=table_name, Select="COUNT")["Count"])


def query_all(
    client: Any,
    *,
    table_name: str,
    index_name: str,
    key_name: str,
    key_value: str,
    page_size: int = 2,
) -> tuple[list[dict[str, Any]], int]:
    """按小页长遍历索引，返回全部记录与实际页数。"""
    items: list[dict[str, Any]] = []
    pages = 0
    start_key: dict[str, Any] | None = None
    while True:
        params: dict[str, Any] = {
            "TableName": table_name,
            "IndexName": index_name,
            "KeyConditionExpression": "#k = :v",
            "ExpressionAttributeNames": {"#k": key_name},
            "ExpressionAttributeValues": {":v": {"S": key_value}},
            "Limit": page_size,
        }
        if start_key:
            params["ExclusiveStartKey"] = start_key
        response = client.query(**params)
        items.extend(response.get("Items", []))
        pages += 1
        start_key = response.get("LastEvaluatedKey")
        if not start_key:
            return items, pages
