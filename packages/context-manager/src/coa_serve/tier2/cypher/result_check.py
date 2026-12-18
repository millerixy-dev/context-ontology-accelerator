# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Raw probe-row validation before any generic row-count truncation.

A controlled order read asks for one order by key and probes two rows
(``LIMIT $probeLimit``) so a duplicate key cannot hide. This module judges the
*raw* rows on that evidence, before the caller-facing row cap is applied:

* every row carries exactly the plan's columns;
* every row's key equals the requested key;
* no two rows share one key (the duplicate the probe exists to catch);
* no required value is null and every typed column holds that type;
* a result that exhausted the probe limit cannot be proven complete.

Any violation is a :class:`~coa_serve.exceptions.QueryIncompleteError` — the
read completed but its result cannot be delivered whole. No partial row, and
no first row, is ever returned. The row cap
(:func:`apply_row_cap`, :func:`complete_result`) only ever sees validated
rows, which is what makes ``maxResults=1`` on a two-row duplicate return
``QUERY_INCOMPLETE`` instead of quietly delivering one of the duplicates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from coa_serve.exceptions import QueryIncompleteError

# The order lookup's business key: first projected column, parameter-carried
# requested value. Both conventions belong to the approved single-node plan.
KEY_PARAMETER = "orderId"
PROBE_PARAMETER = "probeLimit"


def validate_probe_rows(
    plan: Any,
    rows: Sequence[Mapping[str, Any]],
    *,
    key_parameter: str = KEY_PARAMETER,
    column_types: Mapping[str, type] | None = None,
) -> None:
    """Judge the raw probe rows; raise ``QueryIncompleteError`` on any defect.

    Args:
        plan: The controlled plan the rows answer to.
        rows: The rows exactly as the transaction returned them.
        key_parameter: The plan parameter holding the requested key.
        column_types: Optional per-column expected types (``str``/``int``);
            columns absent from the mapping are only checked for nulls.
    """
    columns = tuple(plan.columns)

    for row in rows:
        if tuple(row) != columns:
            raise QueryIncompleteError("incomplete.row_columns")

    requested = plan.parameters.get(key_parameter)
    key_column = columns[0]
    keys = [row[key_column] for row in rows]

    if any(key != requested for key in keys):
        # A row answering to another order is not this order's result.
        raise QueryIncompleteError("incomplete.wrong_key")
    if len(set(keys)) != len(keys):
        # Two rows for one order key: the duplicate the probe limit exists to
        # surface, whatever the caller's row cap would later do with it.
        raise QueryIncompleteError("incomplete.duplicate_key")

    probe_limit = plan.parameters.get(PROBE_PARAMETER)
    if isinstance(probe_limit, int) and len(rows) >= probe_limit:
        # The probe limit was exhausted, so uniqueness cannot be proven.
        raise QueryIncompleteError("incomplete.truncated")

    for row in rows:
        for column, value in row.items():
            if value is None:
                raise QueryIncompleteError("incomplete.null_value")
            expected = (column_types or {}).get(column)
            if expected is not None and type(value) is not expected:
                raise QueryIncompleteError(f"incomplete.type:{column}")


def apply_row_cap(rows: Sequence[Mapping[str, Any]], max_results: int | None) -> tuple[list[Mapping[str, Any]], bool]:
    """Cap validated rows to ``max_results``, reporting whether truncation happened."""
    if max_results is None or len(rows) <= max_results:
        return list(rows), False
    return list(rows[:max_results]), True


def complete_result(
    plan: Any,
    rows: Sequence[Mapping[str, Any]],
    *,
    max_results: int | None = None,
    column_types: Mapping[str, type] | None = None,
    key_parameter: str = KEY_PARAMETER,
) -> tuple[list[Mapping[str, Any]], bool]:
    """Validate the raw rows, then apply the generic row cap.

    This is the composition the Tier-2 strategy delivers: validation is
    deliberately *before* the cap, so a row limit never masks a duplicate key
    or a defect row.
    """
    validate_probe_rows(plan, rows, key_parameter=key_parameter, column_types=column_types)
    return apply_row_cap(rows, max_results)
