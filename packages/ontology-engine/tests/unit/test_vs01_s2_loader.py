# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check the fixture loader's parameters and empty-database guard."""

import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest
from coa_ontology.local.graph_verification import S2Snapshot

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "vs01-load-s2.py"


@pytest.fixture
def load_fixture():
    pytest.importorskip("neo4j")
    return runpy.run_path(str(_SCRIPT))["_load"]


@pytest.fixture
def snapshot():
    return S2Snapshot.model_validate_json(Path(__file__).with_name("vs01_s2_source.json").read_bytes())


def test_loader_uses_fixed_statements_and_parameters(load_fixture, snapshot):
    tx = Mock()
    tx.run.return_value.single.return_value = None
    load_fixture(tx, snapshot)
    statements = tx.run.call_args_list[1:]
    assert len(statements) == 5
    assert statements[2].args[1]["orders"][0] == ["O001", "C001", "2026-01-02", "PAID", 10000]
    assert "date(row[2])" in statements[2].args[0]
    assert statements[4].args[1]["lines"][:2] == [["O001", 1, "A"], ["O001", 2, "C"]]
    assert "[:HAS_LINE]->" in statements[4].args[0] and "[:FOR_PRODUCT]->" in statements[4].args[0]


def test_loader_refuses_nonempty_database_before_any_writes(load_fixture, snapshot):
    tx = Mock()
    tx.run.return_value.single.return_value = {"found": True}
    with pytest.raises(ValueError, match="empty database"):
        load_fixture(tx, snapshot)
    tx.run.assert_called_once_with("MATCH (n) RETURN true AS found LIMIT 1")
