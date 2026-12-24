# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Relation result validation preserves composite identities and completeness."""

import pytest
from coa_serve.exceptions import QueryIncompleteError
from coa_serve.tier2.cypher.relation_result_check import complete_relation_result

BASE = {
    "columns": ("order_id", "line_no", "product_id"),
    "identity": ("order_id", "line_no"),
    "column_types": {"order_id": str, "line_no": int, "product_id": str},
    "probe_limit": 4,
    "expected_values": {"order_id": "O001"},
}
ROWS = [
    {"order_id": "O001", "line_no": 1, "product_id": "A"},
    {"order_id": "O001", "line_no": 2, "product_id": "C"},
]


def test_composite_identity_accepts_two_lines_and_empty_result():
    assert complete_relation_result(ROWS, **BASE) == (ROWS, False)
    assert complete_relation_result([], **BASE) == ([], False)


def test_client_cap_reports_truncation_after_validation():
    assert complete_relation_result(ROWS, max_results=1, **BASE) == (ROWS[:1], True)


@pytest.mark.parametrize(
    "rows",
    [
        [ROWS[0], ROWS[0]],
        [{"order_id": "O001", "line_no": True, "product_id": "A"}],
        [{"order_id": "O001", "line_no": 1, "product_id": None}],
        [{"order_id": "O001", "line_no": 1}],
        [{"order_id": "O002", "line_no": 1, "product_id": "A"}],
    ],
)
def test_invalid_rows_fail_before_client_cap(rows):
    with pytest.raises(QueryIncompleteError):
        complete_relation_result(rows, max_results=1, **BASE)


def test_exhausted_server_probe_is_not_a_complete_result():
    with pytest.raises(QueryIncompleteError, match="probe_exhausted"):
        complete_relation_result(ROWS, **(BASE | {"probe_limit": 2}))


def test_identity_and_types_must_cover_the_plan():
    with pytest.raises(QueryIncompleteError):
        complete_relation_result([], **(BASE | {"identity": ("missing",)}))
    with pytest.raises(QueryIncompleteError):
        complete_relation_result([], **(BASE | {"column_types": {"order_id": str}}))
