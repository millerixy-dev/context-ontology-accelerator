# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Policy snapshot tests: integrity validation and no re-read during evaluation."""

from __future__ import annotations

from typing import Any

import pytest
from coa_authorization.policy_loader import load_policies_for_roles
from coa_mcp.local_auth.policy import PolicyUnavailableError, build_snapshot, policy_digest, trusted_digests


class PolicyDAO:
    """In-memory Roles DAO over plain dicts."""

    def __init__(self, items: dict[tuple[str, str], str]) -> None:
        self.items = items
        self.reads = 0

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        self.reads += 1
        assert consistent_read and raise_on_missing_table
        text = self.items.get((key["PK"], key["SK"]))
        return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": text} if text is not None else None


def _all_seed_items() -> dict[tuple[str, str], str]:
    import coa_authorization.policy_evaluator as ev
    from coa_mcp.local_auth.fixtures import BUILT_IN_ROLES

    seed = ev.Path(ev.__file__).parent / "seed"
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = (seed / filename).read_text(encoding="utf-8")
    return items


def test_trusted_digests_cover_seven_roles():
    assert len(trusted_digests()) == 7


def test_snapshot_valid_and_no_reread_by_native_loader():
    items = _all_seed_items()
    dao = PolicyDAO(items)
    snapshot = build_snapshot({"data-steward"}, dao)
    reads_after_validation = dao.reads
    policies = load_policies_for_roles(role_ids={"default", "data-steward"}, table_name="", region="", dao=snapshot)
    assert "data-steward" in policies or "data-steward" in load_policies_for_roles(
        role_ids={"data-steward"}, table_name="", region="", dao=snapshot
    )
    # native loader reads only from snapshot; underlying DAO read count unchanged
    assert dao.reads == reads_after_validation


def test_missing_policy_fails():
    items = _all_seed_items()
    del items[("GLOBAL", "ROLE#default")]
    with pytest.raises(PolicyUnavailableError):
        build_snapshot({"data-steward"}, PolicyDAO(items))


def test_empty_policy_fails():
    items = _all_seed_items()
    items[("GLOBAL", "ROLE#default")] = "   "
    with pytest.raises(PolicyUnavailableError):
        build_snapshot({"data-steward"}, PolicyDAO(items))


def test_corrupt_policy_fails():
    items = _all_seed_items()
    items[("NAMESPACE_TEMPLATE", "ROLE#data-steward")] = "permit (principal, action, resource);"
    with pytest.raises(PolicyUnavailableError):
        build_snapshot({"data-steward"}, PolicyDAO(items))


def test_digest_is_stable():
    text = "permit(principal, action, resource);"
    assert policy_digest(text) == policy_digest(text)
    assert policy_digest(text) != policy_digest(text + "\n")
