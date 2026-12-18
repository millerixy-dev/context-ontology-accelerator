# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compile the semantic plan into one controlled statement from approved identifiers.

The compiler is closed: it assembles the single-node equality statement from
the identifiers the mapping approved — the class's label, its business key and
the projected fields — and from nothing else. The order id and the probe
limit travel as parameters; user text never becomes statement text. A
hand-built plan whose identifiers are not plain names is refused before any
statement is built.

The design's audited statement (design.md §4) is the one this produces::

    MATCH (o:SalesOrder)
    WHERE o.order_id = $orderId
    RETURN o.order_id AS order_id, o.amount_cents AS amount_cents,
           o.order_status AS order_status
    LIMIT $probeLimit
"""

from __future__ import annotations

import re

from .executor import ControlledPlan, ExecutionRefusedError
from .planner import SemanticPlan

# The server-side uniqueness probe. Two rows means the business key is
# duplicated, so the limit is fixed here and no caller can lower it — even a
# ``maxResults=1`` request probes with 2 and reports the collision.
PROBE_LIMIT = 2

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def compile_order_query(plan: SemanticPlan) -> ControlledPlan:
    """Compile one semantic plan into the audited single-node equality query.

    Raises:
        ExecutionRefusedError: A bound identifier is not a plain name — a
            hand-built plan cannot splice statement text through the label or
            a field name.
    """
    order_class, key = plan.order_class, plan.key
    identifiers = (order_class.label, key.field, *(field.field for field in plan.projection))
    if not all(_IDENTIFIER.match(name or "") for name in identifiers):
        raise ExecutionRefusedError("compile.identifier")

    # The business key is always returned (it is the answer's identity);
    # the projected fields follow, deduplicated and in a fixed order so the
    # same question shape always compiles to the same statement.
    projection = sorted({field.field for field in plan.projection})
    if key.field not in projection:
        projection = [key.field, *projection]
    items = ", ".join(f"o.{name} AS {name}" for name in projection)
    statement = f"MATCH (o:{order_class.label}) WHERE o.{key.field} = $orderId RETURN {items} LIMIT $probeLimit"
    return ControlledPlan(
        statement=statement,
        parameters={"orderId": plan.order_id, "probeLimit": PROBE_LIMIT},
        columns=tuple(projection),
    )
