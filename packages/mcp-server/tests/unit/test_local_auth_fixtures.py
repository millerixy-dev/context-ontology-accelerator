# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixture and table definition tests for coa-auth init."""

from __future__ import annotations

from pathlib import Path

from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.table_bootstrap import table_definitions


def test_seven_roles_six_assignable_default_not_assignable():
    assert len(fixtures.BUILT_IN_ROLES) == 7
    assert fixtures.DEFAULT_ROLE == "default"
    assert "default" not in fixtures.ASSIGNABLE_ROLES
    assert len(fixtures.ASSIGNABLE_ROLES) == 6


def test_eight_principals_and_eight_grants_two_domains():
    assert len(fixtures.PRINCIPALS) == 8
    assert len(fixtures.GRANTS) == 8
    assert fixtures.RETAIL_UUID != fixtures.LOGISTICS_UUID
    assert len(fixtures.EXPECTED_VIEW_ONTOLOGY) == 16


def test_grant_item_has_13_fields_and_encoded_keys():
    item = fixtures.build_grant_item(fixtures.GRANTS[2])  # alice email grant
    assert len(item) == 13
    assert item["principalKey"] == "User::alice@example.com"
    assert item["namespaceKey"] == f"NS#{fixtures.RETAIL_UUID}"
    assert item["grantedBy"] == fixtures.GRANTED_BY
    assert item["grantedAt"] == fixtures.GRANTED_AT


def test_email_plus_encoding_uses_native_rule():
    item = fixtures.build_grant_item(
        fixtures.GrantSpec("User", "foo+123@example.com", "data-analyst", "Namespace", fixtures.RETAIL_UUID)
    )
    assert item["principalKey"] == "User::foo%2B123@example.com"


def test_build_policy_items_reads_seven_seed_files(tmp_path: Path):
    seed = tmp_path / "seed"
    seed.mkdir()
    for _, _, filename in fixtures.BUILT_IN_ROLES:
        (seed / filename).write_text("permit(principal, action, resource);", encoding="utf-8")
    items = fixtures.build_policy_items(seed)
    assert len(items) == 7
    assert {i["SK"] for i in items} == {f"ROLE#{r}" for r, _, _ in fixtures.BUILT_IN_ROLES}


def test_empty_seed_policy_raises(tmp_path: Path):
    seed = tmp_path / "seed"
    seed.mkdir()
    for _, _, filename in fixtures.BUILT_IN_ROLES:
        (seed / filename).write_text("  " if filename == "default.cedar" else "x", encoding="utf-8")
    try:
        fixtures.build_policy_items(seed)
    except ValueError:
        pass
    else:
        raise AssertionError("empty seed policy must raise")


def test_table_definitions_two_all_projection_indexes():
    roles, rrm = table_definitions("roles", "rrm")
    assert roles["TableName"] == "roles"
    assert rrm["TableName"] == "rrm"
    indexes = {i["IndexName"]: i for i in rrm["GlobalSecondaryIndexes"]}
    assert set(indexes) == {"PrincipalIndex", "NamespaceGrantsIndex"}
    assert all(i["Projection"]["ProjectionType"] == "ALL" for i in indexes.values())
