# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""F05 分页故障包装的单测：必须走原生 query_all 且不返回部分结果。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from poc_driver.faults import _PageFaultDAO


@dataclass
class _Page:
    items: list[dict[str, Any]]
    last_evaluated_key: dict[str, Any] | None = None


class _FakeDAO:
    """模拟原生 DatastoreDAO 的分页协议。"""

    def __init__(self, pages: int = 3) -> None:
        self.pages = pages

    def query(self, params: Any) -> _Page:
        del params
        return _Page(items=[{"PK": "POC-TEST#1"}], last_evaluated_key={"PK": {"S": "cursor"}})

    def query_all(self, params: Any, *, max_pages: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_params = params
        for _ in range(max_pages):
            page = self.query(page_params)
            items.extend(page.items)
            if not page.last_evaluated_key:
                return items
            page_params = page.last_evaluated_key
        raise RuntimeError("fake page cap")


def test_page_fault_dao_runs_native_query_all_and_raises_on_page_two() -> None:
    wrapper = _PageFaultDAO(_FakeDAO())
    with pytest.raises(RuntimeError, match="page 2"):
        wrapper.query_all(object())
    assert wrapper.calls == 2
    assert wrapper.partial_items == 1


def test_page_fault_dao_injects_cursor_when_first_page_has_none() -> None:
    class _SinglePageDAO(_FakeDAO):
        def query(self, params: Any) -> _Page:
            del params
            return _Page(items=[{"PK": "POC-TEST#1"}])

    wrapper = _PageFaultDAO(_SinglePageDAO())
    with pytest.raises(RuntimeError, match="page 2"):
        wrapper.query_all(object())
    assert wrapper.calls == 2
    assert wrapper.partial_items == 1
