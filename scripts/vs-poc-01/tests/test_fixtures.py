# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""夹具：13 个必填字段、主体键编码与七条策略。"""

from __future__ import annotations

import pytest
from poc_driver.config import BUILT_IN_ROLES, DEFAULT_BASELINE, GRANTS, PRINCIPALS
from poc_driver.environment import BACKENDS, build_environment
from poc_driver.fixtures import REQUIRED_FIELDS, build_all_grants, build_policy_items, validate_grant_item
from poc_driver.runtime import prepare


@pytest.fixture(autouse=True, scope="module")
def _prepared_runtime() -> None:
    env = build_environment(
        BACKENDS["B"],
        access_key_id="local",
        secret_access_key="local",
    )
    assert prepare(DEFAULT_BASELINE, env, backend_alias="B").ok


def test_all_grants_are_valid() -> None:
    grants = build_all_grants()
    assert len(grants) == len(GRANTS) == 8
    for item in grants:
        assert validate_grant_item(item) == []
        assert set(REQUIRED_FIELDS).issubset(item)


def test_missing_granted_by_is_rejected() -> None:
    item = build_all_grants()[0]
    item.pop("grantedBy")
    assert "missing:grantedBy" in validate_grant_item(item)


def test_email_and_group_keys_follow_native_encoding() -> None:
    grants = build_all_grants()
    email = next(item for item in grants if item["principalId"] == "alice@example.com")
    group = next(item for item in grants if item["principalType"] == "Group")
    assert email["principalKey"] == "User::alice@example.com"
    assert group["principalKey"] == "Group::retail-stewards"
    assert group["principalRoleKey"] == "Group::retail-stewards#ROLE#data-steward"


def test_seven_policies_from_baseline() -> None:
    policies = build_policy_items()
    assert len(policies) == 7
    assert {item["SK"] for item in policies} == {f"ROLE#{row[0]}" for row in BUILT_IN_ROLES}
    assert all(item["cedarPolicy"] for item in policies)


def test_principal_matrix_has_eight_subjects() -> None:
    assert len(PRINCIPALS) == 8
    assert {principal.alias for principal in PRINCIPALS} == {
        "admin",
        "eve",
        "alice",
        "bob",
        "carol",
        "david",
        "frank",
        "multi",
    }
