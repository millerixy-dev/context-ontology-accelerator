# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P07/P08：条件冲突与事务取消的判定逻辑。"""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError
from poc_driver import writes
from poc_driver.evidence import EvidenceWriter


class _FakeDAO:
    """模拟原生 DAO 的条件更新与事务行为。"""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def put(self, item: dict[str, Any], **kwargs: Any) -> None:
        self.items[item["PK"]] = dict(item)

    def get(self, key: dict[str, Any], *, consistent_read: bool = False) -> dict[str, Any] | None:
        assert consistent_read
        return dict(self.items[key["PK"]]) if key["PK"] in self.items else None

    def update(
        self,
        key: dict[str, Any],
        update_fields: dict[str, Any],
        *,
        condition: str | None = None,
        condition_values: dict[str, Any] | None = None,
        condition_names: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> bool:
        item = self.items[key["PK"]]
        expected = (condition_values or {}).get(":expected")
        if item.get("version") != expected:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "stale"}},
                "UpdateItem",
            )
        item.update(update_fields)
        return True

    def transact_write(self, items: list[dict[str, Any]]) -> None:
        writes_for_commit: dict[str, dict[str, Any]] = {}
        for operation in items:
            if "Put" in operation:
                entry = operation["Put"]
                writes_for_commit[entry["Item"]["PK"]] = dict(entry["Item"])
            else:
                entry = operation["Update"]
                key_pk = entry["Key"]["PK"]
                candidate = dict(self.items.get(key_pk, writes_for_commit.get(key_pk, {})))
                expected = entry["ExpressionAttributeValues"][":expected"]
                if candidate.get("version") != expected:
                    raise ClientError(
                        {"Error": {"Code": "TransactionCanceledException", "Message": "cancelled"}},
                        "TransactWriteItems",
                    )
        self.items.update(writes_for_commit)


@pytest.fixture
def fake_dao(monkeypatch: pytest.MonkeyPatch) -> _FakeDAO:
    instance = _FakeDAO()
    monkeypatch.setattr(writes, "dao", lambda table_name: instance)
    monkeypatch.setattr(
        writes,
        "index_state",
        lambda writer: {"PrincipalIndex": {"projection": "ALL"}},
    )
    return instance


def test_conditional_update_detects_stale_version(fake_dao: _FakeDAO, tmp_path: Any) -> None:
    writer = EvidenceWriter(tmp_path / "p07.jsonl", "run", "A")
    result = writes.conditional_update(writer)
    assert result["ok"]
    assert result["error_type"] == "ConditionalCheckFailedException"
    assert result["readback"]["version"] == 2


def test_transaction_cancels_without_partial_write(fake_dao: _FakeDAO, tmp_path: Any) -> None:
    writer = EvidenceWriter(tmp_path / "p08.jsonl", "run", "A")
    result = writes.transaction(writer)
    assert result["ok"]
    assert result["error_type"] == "TransactionCanceledException"
    assert result["new_item"] is None


def test_isolated_keys_do_not_overlap_fixtures() -> None:
    item = writes._item("versioned")
    assert item["PK"].startswith("POC-TEST#")
    assert item["namespaceKey"] == "NS#poc-test"
    assert item["principalKey"] == "POC-TEST#principal-versioned"
