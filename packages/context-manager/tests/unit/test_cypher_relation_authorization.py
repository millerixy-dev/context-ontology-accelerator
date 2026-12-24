# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Relation permissions are explicit, scoped and frozen for final columns."""

from datetime import UTC, datetime, timedelta

import pytest
from coa_serve.tier2.cypher.authorization import QueryAccessDeniedError
from coa_serve.tier2.cypher.relation_authorization import RelationGrant, RelationRequest, decide_relation

NOW = datetime(2026, 1, 1, tzinfo=UTC)
REQUEST = RelationRequest("Customer", "customer_id", "C001", ("PLACED",), frozenset({("SalesOrder", "order_id")}))


def grant(**overrides):
    values = {
        "subject": "reader",
        "domain": "retail",
        "graph_source": "graph",
        "start_label": "Customer",
        "filter_field": "customer_id",
        "allowed_values": frozenset({"C001"}),
        "path": ("PLACED",),
        "readable_fields": frozenset({("SalesOrder", "order_id")}),
        "valid_from": NOW - timedelta(days=1),
        "valid_until": NOW + timedelta(days=1),
        "revision": 1,
    }
    return RelationGrant(**(values | overrides))


def decide(rules, request=REQUEST, **overrides):
    args = {"subject": "reader", "domain": "retail", "graph_source": "graph", "request": request, "now": NOW}
    return decide_relation(tuple(rules), **(args | overrides))


def test_approved_scope_and_final_columns():
    decision = decide([grant()])
    decision.require_readable(REQUEST.fields)
    with pytest.raises(QueryAccessDeniedError):
        decision.require_readable(frozenset({("SalesOrder", "amount_cents")}))


@pytest.mark.parametrize("overrides", [{"subject": "other"}, {"domain": "other"}, {"graph_source": "other"}])
def test_identity_scope_cannot_match(overrides):
    with pytest.raises(QueryAccessDeniedError):
        decide([grant()], **overrides)


@pytest.mark.parametrize(
    "rule",
    [
        grant(start_label="Other"),
        grant(filter_field="other"),
        grant(allowed_values=frozenset({"C002"})),
        grant(path=("OTHER",)),
        grant(readable_fields=frozenset({("Other", "order_id")})),
        grant(valid_until=NOW),
    ],
)
def test_unapproved_scope_fails(rule):
    with pytest.raises(QueryAccessDeniedError):
        decide([rule])


def test_missing_and_ambiguous_grants_fail_closed():
    with pytest.raises(QueryAccessDeniedError):
        decide([])
    with pytest.raises(QueryAccessDeniedError):
        decide([grant(), grant()])


def test_latest_revision_cannot_fall_back_to_old_grant():
    with pytest.raises(QueryAccessDeniedError):
        decide([grant(), grant(revision=2, allowed_values=frozenset({"C002"}))])


def test_distinct_paths_can_have_independent_same_revision_grants():
    other = grant(start_label="SalesOrder", filter_field="order_id", path=("HAS_LINE", "FOR_PRODUCT"))
    decide([grant(), other])
