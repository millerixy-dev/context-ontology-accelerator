# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Validate all raw rows of a bounded relation query before delivery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from coa_serve.exceptions import QueryIncompleteError

from .result_check import apply_row_cap


def complete_relation_result(
    rows: Sequence[Mapping[str, Any]],
    *,
    columns: tuple[str, ...],
    identity: tuple[str, ...],
    column_types: Mapping[str, type],
    probe_limit: int,
    expected_values: Mapping[str, Any] | None = None,
    max_results: int | None = None,
) -> tuple[list[Mapping[str, Any]], bool]:
    """Refuse incomplete, inconsistent or duplicated raw rows before applying a client cap."""
    if not columns or not identity or not set(identity).issubset(columns):
        raise QueryIncompleteError("relation.invalid_columns")
    if len(set(columns)) != len(columns) or set(column_types) != set(columns):
        raise QueryIncompleteError("relation.invalid_types")
    if isinstance(probe_limit, bool) or not isinstance(probe_limit, int) or probe_limit < 1:
        raise QueryIncompleteError("relation.invalid_limit")
    if max_results is not None and (
        isinstance(max_results, bool) or not isinstance(max_results, int) or max_results < 1
    ):
        raise QueryIncompleteError("relation.invalid_result_limit")
    expected = expected_values or {}
    if not set(expected).issubset(columns):
        raise QueryIncompleteError("relation.invalid_scope")
    if len(rows) >= probe_limit:
        raise QueryIncompleteError("relation.probe_exhausted")
    seen = set()
    for row in rows:
        if tuple(row) != columns:
            raise QueryIncompleteError("relation.row_columns")
        for column in columns:
            if row[column] is None or type(row[column]) is not column_types[column]:
                raise QueryIncompleteError("relation.row_type")
        if any(row[column] != value for column, value in expected.items()):
            raise QueryIncompleteError("relation.wrong_scope")
        key = tuple(row[column] for column in identity)
        if key in seen:
            raise QueryIncompleteError("relation.duplicate_identity")
        seen.add(key)
    return apply_row_cap(rows, max_results)
