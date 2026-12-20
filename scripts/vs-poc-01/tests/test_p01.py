# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P01：表定义、索引投影与分页协议。"""

from __future__ import annotations

from typing import Any

from poc_driver.tables import query_all, table_definitions


def test_table_definitions_match_baseline() -> None:
    definitions = table_definitions()
    roles = definitions["Roles"]
    rrm = definitions["ResourceRoleMappings"]
    assert roles["KeySchema"] == [
        {"AttributeName": "PK", "KeyType": "HASH"},
        {"AttributeName": "SK", "KeyType": "RANGE"},
    ]
    assert roles["BillingMode"] == "PAY_PER_REQUEST"
    assert [item["AttributeName"] for item in rrm["AttributeDefinitions"]] == [
        "PK",
        "SK",
        "principalKey",
        "resourceRoleKey",
        "namespaceKey",
        "principalRoleKey",
    ]
    indexes = {index["IndexName"]: index for index in rrm["GlobalSecondaryIndexes"]}
    assert set(indexes) == {"PrincipalIndex", "NamespaceGrantsIndex"}
    assert all(index["Projection"]["ProjectionType"] == "ALL" for index in indexes.values())
    assert indexes["PrincipalIndex"]["KeySchema"][0]["AttributeName"] == "principalKey"
    assert indexes["NamespaceGrantsIndex"]["KeySchema"][0]["AttributeName"] == "namespaceKey"


class _FakeClient:
    """按 Limit 分页并返回低层 AttributeValue 格式。"""

    def __init__(self, count: int = 5) -> None:
        self.items = [{"PK": {"S": f"POC-TEST#{i}"}, "SK": {"S": "ROLE#poc"}} for i in range(count)]

    def query(self, **params: Any) -> dict[str, Any]:
        start = int(params.get("ExclusiveStartKey", {}).get("PK", {"N": "0"})["N"])
        limit = int(params["Limit"])
        page = self.items[start : start + limit]
        end = start + len(page)
        result: dict[str, Any] = {"Items": page}
        if end < len(self.items):
            result["LastEvaluatedKey"] = {"PK": {"N": str(end)}}
        return result


def test_query_all_collects_every_page_once() -> None:
    items, pages = query_all(
        _FakeClient(5),  # type: ignore[arg-type]
        table_name="ignored",
        index_name="PrincipalIndex",
        key_name="principalKey",
        key_value="User::poc",
        page_size=2,
    )
    assert pages == 3
    assert len(items) == 5
    assert len({item["PK"]["S"] for item in items}) == 5
