# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Grant review tests: dedupe, base-table verification, skip deleted, fail closed."""

from __future__ import annotations

from typing import Any

import pytest
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.review import GrantReadError, review_grants

DOMAIN = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


class CandidateDAO:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.fail = False

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("index read failed")
        key = params.expression_values.get(":pk")
        return [item for item in self.items if item.get("principalKey") == key]


class BaseDAO:
    def __init__(self, items: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.items = items
        self.fail = False
        self.reads = 0

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        self.reads += 1
        assert consistent_read and raise_on_missing_table
        if self.fail:
            raise RuntimeError("table missing")
        return self.items.get((key["PK"], key["SK"]))


def _grant(pk: str, sk: str, role: str, resource: str, pkey: str) -> dict[str, Any]:
    return {
        "PK": pk,
        "SK": sk,
        "role": role,
        "resourceId": resource,
        "principalKey": pkey,
    }


def _identity() -> PrincipalIdentity:
    return PrincipalIdentity(user_id="bob", groups=("retail-stewards",))


def test_dedupe_and_skip_deleted():
    pk1 = f"Namespace::{DOMAIN}#User::bob"
    pk2 = f"Namespace::{DOMAIN}#Group::retail-stewards"
    candidates = [
        _grant(pk1, "ROLE#data-steward", "data-steward", DOMAIN, "User::bob"),
        _grant(pk1, "ROLE#data-steward", "data-steward", DOMAIN, "User::bob"),  # duplicate
        _grant(pk2, "ROLE#data-steward", "data-steward", DOMAIN, "Group::retail-stewards"),
    ]
    # base table: pk1 deleted; pk2 still valid
    base = {
        (pk2, "ROLE#data-steward"): _grant(pk2, "ROLE#data-steward", "data-steward", DOMAIN, "Group::retail-stewards")
    }
    reviewed = review_grants(_identity(), candidate_dao=CandidateDAO(candidates), base_dao=BaseDAO(base), domain=DOMAIN)
    assert reviewed.candidate_count == 3
    assert reviewed.base_reads == 2  # deduped to 2 keys
    assert reviewed.skipped_deleted == 1
    assert len(reviewed.items) == 1


def test_other_domain_records_excluded_from_projection():
    pk = f"Namespace::{OTHER}#User::bob"
    item = _grant(pk, "ROLE#data-steward", "data-steward", OTHER, "User::bob")
    reviewed = review_grants(
        _identity(),
        candidate_dao=CandidateDAO([item]),
        base_dao=BaseDAO({(pk, "ROLE#data-steward"): item}),
        domain=DOMAIN,
    )
    assert reviewed.items == []


def test_index_failure_fails_closed():
    dao = CandidateDAO([])
    dao.fail = True
    with pytest.raises(GrantReadError):
        review_grants(_identity(), candidate_dao=dao, base_dao=BaseDAO({}), domain=DOMAIN)


def test_base_table_missing_fails_closed():
    pk = f"Namespace::{DOMAIN}#User::bob"
    item = _grant(pk, "ROLE#data-steward", "data-steward", DOMAIN, "User::bob")
    base = BaseDAO({})
    base.fail = True
    with pytest.raises(GrantReadError):
        review_grants(_identity(), candidate_dao=CandidateDAO([item]), base_dao=base, domain=DOMAIN)


def test_key_content_mismatch_fails_closed():
    pk = f"Namespace::{DOMAIN}#User::bob"
    candidate = _grant(pk, "ROLE#data-steward", "data-steward", DOMAIN, "User::bob")
    confirmed = _grant(pk, "ROLE#data-steward", "platform-admin", DOMAIN, "User::bob")
    with pytest.raises(GrantReadError):
        review_grants(
            _identity(),
            candidate_dao=CandidateDAO([candidate]),
            base_dao=BaseDAO({(pk, "ROLE#data-steward"): confirmed}),
            domain=DOMAIN,
        )
