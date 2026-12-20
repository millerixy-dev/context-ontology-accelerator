# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P07 条件更新与 P08 事务原子性；使用隔离测试键，不污染授权夹具。"""

from __future__ import annotations

import os
from typing import Any

from botocore.exceptions import ClientError

from .config import GRANTED_AT, RRM_TABLE
from .evidence import EvidenceWriter
from .native import dao
from .tables import gsi_projection, independent_client, query_all


def _table() -> str:
    return os.environ.get("RRM_TABLE_NAME", RRM_TABLE)


def _item(key_id: str, *, version: int = 1) -> dict[str, Any]:
    """构造一条隔离测试记录，键前缀与真实授权夹具不重叠。"""
    return {
        "PK": f"POC-TEST#{key_id}",
        "SK": "ROLE#poc-version",
        "resourceType": "Namespace",
        "resourceId": "poc-test",
        "principalType": "User",
        "principalId": "poc-operator",
        "role": "poc-version",
        "principalKey": f"POC-TEST#principal-{key_id}",
        "resourceRoleKey": f"POC-TEST#{key_id}#ROLE#poc-version",
        "namespaceKey": "NS#poc-test",
        "principalRoleKey": f"POC-TEST#principal-{key_id}#ROLE#poc-version",
        "grantedBy": "poc-operator",
        "grantedAt": GRANTED_AT,
        "version": version,
    }


def _error_type(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code", "ClientError"))
    return type(exc).__name__


def conditional_update(writer: EvidenceWriter) -> dict[str, Any]:
    """成功更新后以旧版本提交，要求冲突且主键强一致读回不变。"""
    instance = dao(_table())
    key = {"PK": "POC-TEST#versioned", "SK": "ROLE#poc-version"}
    instance.put(_item("versioned"), auto_timestamp=False)

    updated = instance.update(
        key,
        {"version": 2, "note": "updated"},
        condition="#v = :expected",
        condition_names={"#v": "version"},
        condition_values={":expected": 1},
        auto_timestamp=False,
    )
    readback = instance.get(key, consistent_read=True)
    stale_error = ""
    try:
        instance.update(
            key,
            {"version": 3, "note": "stale"},
            condition="#v = :expected",
            condition_names={"#v": "version"},
            condition_values={":expected": 1},
            auto_timestamp=False,
        )
    except Exception as exc:  # 记录原始类型，不把失败转成通过
        stale_error = _error_type(exc)

    after_conflict = instance.get(key, consistent_read=True)
    ok = (
        updated
        and readback.get("version") == 2
        and stale_error == "ConditionalCheckFailedException"
        and after_conflict.get("version") == 2
        and after_conflict.get("note") == "updated"
    )
    writer.record(
        "P07",
        stage="conditional-update",
        expected="ConditionalCheckFailedException; version stays 2",
        actual=f"stale={stale_error or 'none'}; version={after_conflict.get('version')}",
        error_type=stale_error,
        readback=after_conflict,
    )
    return {"ok": ok, "error_type": stale_error, "readback": after_conflict}


def transaction(writer: EvidenceWriter) -> dict[str, Any]:
    """全成功事务全部生效；含条件失败的事务整笔取消。"""
    instance = dao(_table())
    table = _table()
    first = {"Put": {"TableName": table, "Item": _item("tx-1")}}
    second = {"Put": {"TableName": table, "Item": _item("tx-2")}}
    instance.transact_write([first, second])

    key1 = {"PK": "POC-TEST#tx-1", "SK": "ROLE#poc-version"}
    key_new = {"PK": "POC-TEST#tx-3", "SK": "ROLE#poc-version"}
    before = instance.get(key1, consistent_read=True)
    failed_error = ""
    try:
        instance.transact_write(
            [
                {"Put": {"TableName": table, "Item": _item("tx-3")}},
                {
                    "Update": {
                        "TableName": table,
                        "Key": key1,
                        "UpdateExpression": "SET #v = :v",
                        "ConditionExpression": "#v = :expected",
                        "ExpressionAttributeNames": {"#v": "version"},
                        "ExpressionAttributeValues": {":v": 9, ":expected": 999},
                    }
                },
            ]
        )
    except Exception as exc:
        failed_error = _error_type(exc)

    after = instance.get(key1, consistent_read=True)
    new_item = instance.get(key_new, consistent_read=True)
    ok = (
        before.get("version") == 1
        and failed_error == "TransactionCanceledException"
        and after == before
        and new_item is None
    )
    writer.record(
        "P08",
        stage="transaction",
        expected="TransactionCanceledException; no partial write",
        actual=f"error={failed_error or 'none'}; new_key_exists={new_item is not None}",
        error_type=failed_error,
        readback={"before": before, "after": after, "new_item": new_item},
    )
    return {"ok": ok, "error_type": failed_error, "before": before, "after": after, "new_item": new_item}


def index_state(writer: EvidenceWriter) -> dict[str, Any]:
    """索引最终状态单独核对，不参与事务原子性判定。"""
    client = independent_client()
    observed: dict[str, Any] = {}
    for index, key_name in (("PrincipalIndex", "principalKey"), ("NamespaceGrantsIndex", "namespaceKey")):
        projection = gsi_projection(client, _table(), index)
        items, pages = query_all(
            client,
            table_name=_table(),
            index_name=index,
            key_name=key_name,
            key_value="NS#poc-test" if index == "NamespaceGrantsIndex" else "POC-TEST#principal-tx-1",
            page_size=2,
        )
        observed[index] = {"projection": projection, "items": len(items), "pages": pages}
    writer.record("P08", stage="index-state", expected="isolated test keys visible", actual=str(observed))
    return observed


def run(writer: EvidenceWriter) -> dict[str, Any]:
    conditional = conditional_update(writer)
    transaction_result = transaction(writer)
    indexes = index_state(writer)
    return {
        "conditional": conditional,
        "transaction": transaction_result,
        "indexes": indexes,
        "ok": conditional["ok"] and transaction_result["ok"],
    }
