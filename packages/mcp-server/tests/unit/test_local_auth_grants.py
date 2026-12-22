# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Grant administration tests: validation, idempotency, exact revocation."""

from __future__ import annotations

from typing import Any

import pytest
from coa_mcp.local_auth.fixtures import DISCOVERY_ROLE, RETAIL_UUID, GrantSpec
from coa_mcp.local_auth.grants import GrantAdmin, principal_key_for, validate_grant_spec


class FakeTable:
    """Minimal in-memory DynamoDB table for grant admin tests."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.put_calls = 0

    def put_item(self, TableName: str, Item: dict[str, Any]) -> None:  # noqa: N803
        self.put_calls += 1
        pk = Item["PK"]["S"]
        sk = Item["SK"]["S"]
        self.items[(pk, sk)] = Item

    def query(self, **params: Any) -> dict[str, Any]:
        key = params["ExpressionAttributeValues"][":pk"]["S"]
        matched = [dict(item) for (pk, _), item in self.items.items() if item.get("principalKey", {}).get("S") == key]
        return {"Items": matched}

    def delete_item(self, TableName: str, Key: dict[str, Any], **kwargs: Any) -> dict[str, Any]:  # noqa: N803
        pk, sk = Key["PK"]["S"], Key["SK"]["S"]
        if (pk, sk) in self.items:
            old = self.items.pop((pk, sk))
            return {"Attributes": old}
        raise FakeConditionError()


class FakeConditionError(Exception):
    pass


def _admin(table: FakeTable) -> GrantAdmin:
    return GrantAdmin(table, "rrm", registered_domains=frozenset({RETAIL_UUID}))


def test_valid_grant_and_invalid_cases():
    valid = GrantSpec("User", "bob", "data-steward", "Namespace", RETAIL_UUID)
    assert validate_grant_spec(valid, registered_domains=frozenset({RETAIL_UUID})) == []
    assert "invalid_role" in validate_grant_spec(
        GrantSpec("User", "bob", "default", "Namespace", RETAIL_UUID),
        registered_domains=frozenset({RETAIL_UUID}),
    )
    assert "unregistered_domain" in validate_grant_spec(
        GrantSpec("User", "bob", "data-steward", "Namespace", "unknown"),
        registered_domains=frozenset({RETAIL_UUID}),
    )
    assert "invalid_platform_resource" in validate_grant_spec(
        GrantSpec("User", "bob", "platform-admin", "Platform", RETAIL_UUID)
    )


def test_invalid_grant_writes_nothing():
    table = FakeTable()
    admin = _admin(table)
    try:
        admin.grant(GrantSpec("User", "bob", "default", "Namespace", RETAIL_UUID))
    except ValueError:
        pass
    else:
        raise AssertionError("invalid grant must be rejected")
    assert table.put_calls == 0 and not table.items


def test_grant_idempotent_and_revoke_exact_key():
    table = FakeTable()
    admin = _admin(table)
    spec = GrantSpec("User", "bob", "data-steward", "Namespace", RETAIL_UUID)
    first = admin.grant(spec)
    second = admin.grant(spec)
    assert first == second
    assert len(table.items) == 1

    # a different source for the same principal remains independent
    admin.grant(GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", RETAIL_UUID))
    assert len(table.items) == 2
    assert admin.revoke(
        principal_type="User",
        principal_id="bob",
        role="data-steward",
        resource_type="Namespace",
        resource_id=RETAIL_UUID,
    )
    assert len(table.items) == 1
    assert list(table.items.values())[0]["principalKey"]["S"] == "Group::retail-stewards"


def test_grants_all_pages_and_principal_key_encoding():
    table = FakeTable()
    admin = _admin(table)
    admin.grant(GrantSpec("User", "multi", "namespace-maintainer", "Namespace", RETAIL_UUID))
    admin.grant(GrantSpec("User", "multi", "data-analyst", "Namespace", RETAIL_UUID))
    key = principal_key_for("User", "multi")
    assert key == "User::multi"
    assert {item["role"] for item in admin.grants(key)} == {"namespace-maintainer", "data-analyst"}


def test_ontology_viewer_grant_requires_opt_in_and_namespace(monkeypatch: pytest.MonkeyPatch):
    table = FakeTable()
    admin = _admin(table)
    grant = GrantSpec("User", "viewer", DISCOVERY_ROLE, "Namespace", RETAIL_UUID)
    monkeypatch.delenv("COA_LOCAL_DISCOVERY_ROLE_ENABLED", raising=False)
    with pytest.raises(ValueError, match="invalid_role"):
        admin.grant(grant)
    monkeypatch.setenv("COA_LOCAL_DISCOVERY_ROLE_ENABLED", "1")
    with pytest.raises(ValueError, match="invalid_role"):
        admin.grant(GrantSpec("User", "viewer", DISCOVERY_ROLE, "Platform", "GLOBAL"))
    assert table.put_calls == 0
    admin.grant(grant)
    assert table.put_calls == 1
