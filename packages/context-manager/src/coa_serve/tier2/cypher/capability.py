# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``nl_to_cypher`` capability gate and the explicit-request parameter matrix.

Publishing ``nl_to_cypher`` on the contract and executing it are deliberately
separate: every surface recognises the value in the same release, but a
deployment only runs it once an operator has turned the flag on AND confirmed
that the downstream service supports it. A pinned request that arrives anywhere
else is refused as ``STRATEGY_UNAVAILABLE`` — it is never handed to a service
that would treat the unknown value as "no pin" and silently run the default
chain.

The gate lives here, not in a strategy, because both edges need it and neither
may trust the other: MCP checks before it converts anything, and Serve checks
again on the raw payload before session handling, ``structuredRequest``
dispatch or any engine call.
"""

from __future__ import annotations

import os
from typing import Any

from coa_common.flags import flag_on

# Off unless a deployment explicitly enables it. Turning it on is an operator
# statement that the target service version below has been deployed and
# verified; see design.md §1.1.
ENABLED_ENV = "COA_LPG_CYPHER_ENABLED"

# The downstream service version this build's Cypher contract targets. A
# deployment that enabled the flag against a different (unknown or mixed) target
# version must not forward: the request would reach a service that either
# rejects it or, worse, resolves it as an unpinned default chain.
TARGET_VERSION_ENV = "COA_LPG_CYPHER_TARGET_VERSION"
SUPPORTED_TARGET_VERSION = "0.4.0"

# The single accepted strategy spelling, kept as a plain string so this module
# needs no import from the strategy enum (it is used by both MCP and Serve).
STRATEGY = "nl_to_cypher"


def enabled() -> bool:
    """Whether this deployment may run explicit Cypher at all."""
    return flag_on(ENABLED_ENV, False)


def target_version_confirmed() -> bool:
    """Whether the operator registered the exact target version this build supports."""
    return os.environ.get(TARGET_VERSION_ENV, "").strip() == SUPPORTED_TARGET_VERSION


def available() -> bool:
    """Whether an explicit Cypher request may proceed to the strategy.

    Both conditions must hold. An enabled flag with an unregistered or
    mismatched target version is a mixed upgrade, not a pass.
    """
    return enabled() and target_version_confirmed()


# The only ``options`` keys an explicit Cypher request may carry. Identity,
# request id and session fields are deliberately absent: none of them may be
# injected through ``options`` (design.md §1.2).
ALLOWED_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "strategy",
        "tierOverride",
        "mode",
        "execute",
        "dimensions",
        "maxResults",
        "timeoutMs",
        "includeSupporting",
        "includeDebugInfo",
        "allowClarification",
        "nameCatalog",
    }
)

# Top-level payload keys an explicit Cypher request may carry. ``structuredRequest``
# and ``stream`` are excluded: this strategy answers one non-streaming question
# and never enters the Playground's streaming or EvaluateMetrics routes.
ALLOWED_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"query", "namespace", "profile", "options", "requestId"})

# Tool-level parameters an MCP caller may send for an explicit Cypher query.
# Anything else is an undeclared parameter, refused before conversion.
ALLOWED_TOOL_KEYS: frozenset[str] = frozenset(
    {
        "query",
        "namespaceId",
        "strategy",
        "tierOverride",
        "mode",
        "execute",
        "dimensions",
        "maxResults",
        "timeoutMs",
        "includeSupporting",
        "includeDebugInfo",
        "allowClarification",
        "nameCatalog",
        # A declared tool parameter, accepted only as absent or false: the caller
        # may resubmit a complete question, but an explicit Cypher request never
        # creates a session (checked in validate_tool_arguments).
        "startSession",
    }
)


class ExplicitCypherRequestError(ValueError):
    """An explicit Cypher request carried a parameter the matrix forbids.

    Raised before any session read, engine call or field filtering, so a
    conflicting condition is never silently dropped.
    """

    def __init__(self, field: str, reason: str):
        """Record which field was refused and why, without echoing its value."""
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


def is_explicit_cypher_strategy(value: object) -> bool:
    """Whether ``value`` names the explicit Cypher strategy."""
    return value == STRATEGY


def _require_int(value: object, field: str) -> int:
    """Return ``value`` as a genuine integer, refusing booleans and strings."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ExplicitCypherRequestError(field, "must be an integer")
    return value


def _require_bool(value: object, field: str) -> bool:
    """Return ``value`` as a genuine boolean."""
    if not isinstance(value, bool):
        raise ExplicitCypherRequestError(field, "must be a boolean")
    return value


def validate_tool_arguments(arguments: dict[str, Any]) -> None:
    """Validate the raw MCP tool arguments of an explicit Cypher request.

    Runs before parameter normalization, so an undeclared key is refused rather
    than filtered away. Raises :class:`ExplicitCypherRequestError`.
    """
    unknown = sorted(set(arguments) - ALLOWED_TOOL_KEYS)
    if unknown:
        raise ExplicitCypherRequestError(unknown[0], "not an accepted parameter")

    # Tier 2 must be pinned explicitly: an unpinned or differently pinned
    # request would otherwise route through the generic cascade.
    tier = arguments.get("tierOverride")
    if tier is None:
        raise ExplicitCypherRequestError("tierOverride", "must be pinned to 2")
    if _require_int(tier, "tierOverride") != 2:
        raise ExplicitCypherRequestError("tierOverride", "must be pinned to 2")
    if arguments.get("startTier") is not None:
        raise ExplicitCypherRequestError("startTier", "not supported")

    # A session may be declined (``False``), never created or resumed: an
    # explicit Cypher question must stand on its own.
    if arguments.get("startSession") is True:
        raise ExplicitCypherRequestError("startSession", "must not create a session")

    mode = arguments.get("mode")
    if mode is not None and mode != "standard":
        raise ExplicitCypherRequestError("mode", "only standard is supported")

    execute = arguments.get("execute")
    if execute is not None and _require_bool(execute, "execute") is False:
        raise ExplicitCypherRequestError("execute", "must not disable execution")

    if arguments.get("dimensions"):
        raise ExplicitCypherRequestError("dimensions", "not supported")

    if arguments.get("nameCatalog") is True:
        raise ExplicitCypherRequestError("nameCatalog", "not supported")

    max_results = arguments.get("maxResults")
    if max_results is not None and _require_int(max_results, "maxResults") < 1:
        raise ExplicitCypherRequestError("maxResults", "must be a positive integer")

    timeout_ms = arguments.get("timeoutMs")
    if timeout_ms is not None and _require_int(timeout_ms, "timeoutMs") < 1:
        raise ExplicitCypherRequestError("timeoutMs", "must be a positive integer")

    for field in ("includeSupporting", "includeDebugInfo", "allowClarification"):
        value = arguments.get(field)
        if value is not None:
            _require_bool(value, field)


def validate_serve_payload(payload: dict[str, Any]) -> None:
    """Validate the raw Context Manager payload of an explicit Cypher request.

    Runs after identity and namespace admission but before ``structuredRequest``
    dispatch, session creation or resumption, and orchestration — so a refused
    request reads no session and calls no engine. Raises
    :class:`ExplicitCypherRequestError`.
    """
    unknown_top = sorted(set(payload) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown_top:
        raise ExplicitCypherRequestError(unknown_top[0], "not an accepted payload field")

    options = payload.get("options")
    if options is None:
        raise ExplicitCypherRequestError("options.strategy", "must be nl_to_cypher")
    if not isinstance(options, dict):
        raise ExplicitCypherRequestError("options", "must be an object")

    unknown = sorted(set(options) - ALLOWED_OPTION_KEYS)
    if unknown:
        raise ExplicitCypherRequestError(f"options.{unknown[0]}", "not an accepted option")

    if not is_explicit_cypher_strategy(options.get("strategy")):
        raise ExplicitCypherRequestError("options.strategy", "must be nl_to_cypher")

    tier = options.get("tierOverride")
    if tier is None:
        raise ExplicitCypherRequestError("options.tierOverride", "must be pinned to 2")
    if _require_int(tier, "options.tierOverride") != 2:
        raise ExplicitCypherRequestError("options.tierOverride", "must be pinned to 2")

    mode = options.get("mode")
    if mode is not None and mode != "standard":
        raise ExplicitCypherRequestError("options.mode", "only standard is supported")

    execute = options.get("execute")
    if execute is not None and _require_bool(execute, "options.execute") is False:
        raise ExplicitCypherRequestError("options.execute", "must not disable execution")

    if options.get("dimensions"):
        raise ExplicitCypherRequestError("options.dimensions", "not supported")

    if options.get("nameCatalog") is True:
        raise ExplicitCypherRequestError("options.nameCatalog", "not supported")

    max_results = options.get("maxResults")
    if max_results is not None and _require_int(max_results, "options.maxResults") < 1:
        raise ExplicitCypherRequestError("options.maxResults", "must be a positive integer")

    timeout_ms = options.get("timeoutMs")
    if timeout_ms is not None and _require_int(timeout_ms, "options.timeoutMs") < 1:
        raise ExplicitCypherRequestError("options.timeoutMs", "must be a positive integer")

    for field in ("includeSupporting", "includeDebugInfo", "allowClarification"):
        value = options.get(field)
        if value is not None:
            _require_bool(value, f"options.{field}")
