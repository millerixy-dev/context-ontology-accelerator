# SPDX-License-Identifier: Apache-2.0
"""Deterministic simulator checks include multi-row grouping and duplicates."""

import sqlite3

import pytest
from vs_ontology_011_mock import SQL, answer


def test_multirow_fixture():
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS sdm_gz")
    db.execute("CREATE TABLE sdm_gz.item_impl_detail(id INT,item_key TEXT,handle_type TEXT)")
    db.executemany(
        "INSERT INTO sdm_gz.item_impl_detail VALUES(?,?,?)",
        [(1, "a", "x"), (1, "a", "x"), (2, "b", "y"), (3, "c", None)],
    )
    assert db.execute(SQL["count"]).fetchall() == [(4,)]
    assert db.execute(SQL["group"]).fetchall() == [(None, 1), ("x", 2), ("y", 1)]
    assert len(db.execute(SQL["detail"]).fetchall()) == 4
    for q, kind in [("前五条明细", "detail"), ("总数", "count"), ("办理类型分组", "group")]:
        sql, semantic = answer([{"content": "sdm_gz.item_impl_detail handle_type item_key XMLSchema#"}, {"content": q}])
        assert sql == SQL[kind] and semantic
    with pytest.raises(ValueError):
        answer([{"content": "missing"}, {"content": "总数"}])
    db.close()
