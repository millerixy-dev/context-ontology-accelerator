# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Raw-argument gate for the explicit Cypher strategy on the MCP ``query`` tool.

FastMCP validates tool arguments against a model derived from the function
signature and drops any key it does not declare. For a pinned ``nl_to_cypher``
request that is exactly the wrong behaviour: an undeclared parameter (a raw
statement, a target address, a graph generation, a client-supplied scope) must
be refused, not silently filtered away.

So the check runs in a ``before`` validator on the tool's own argument model,
which sees the caller's keys before pydantic touches them. A refused request
never reaches the tool body, so no identity resolution, Context Manager call or
session read happens. The refusal is parked on a context variable and turned
into the tool's fixed ``INVALID_REQUEST`` envelope by the tool body, because an
exception raised here would surface as a generic protocol error instead.

Requests that do not pin the strategy pass through untouched.
"""

from __future__ import annotations

import contextvars
from typing import Any

from coa_serve.tier2.cypher import capability

# Set by the argument-model validator, read and reset by the tool body. A
# context variable rather than a return value because pydantic owns the
# validator's return.
_refusal: contextvars.ContextVar[capability.ExplicitCypherRequestError | None] = contextvars.ContextVar(
    "coa_mcp_explicit_cypher_refusal", default=None
)


def recorded_refusal() -> capability.ExplicitCypherRequestError | None:
    """Take the refusal recorded for this call, clearing it for the next one."""
    error = _refusal.get()
    if error is not None:
        _refusal.set(None)
    return error


def check_raw_arguments(arguments: Any) -> Any:
    """Validate the caller's raw arguments for an explicit Cypher request.

    Returns ``arguments`` unchanged for every other request. Raises nothing:
    a refusal is recorded on the context variable for the tool body to report.
    """
    if not isinstance(arguments, dict):
        return arguments
    if not capability.is_explicit_cypher_strategy(arguments.get("strategy")):
        return arguments
    try:
        capability.validate_tool_arguments(arguments)
    except capability.ExplicitCypherRequestError as error:
        _refusal.set(error)
        # Still a valid shape for the tool signature, so validation continues and
        # the tool body reports the refusal; the request is never forwarded.
    return arguments
