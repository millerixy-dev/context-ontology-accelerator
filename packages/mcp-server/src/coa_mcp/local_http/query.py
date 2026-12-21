# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The explicit local order query tool behind the guarded loopback entry.

Registration is opt-in: the local HTTP MCP serves discovery only unless the
startup configuration injected a trusted local Serve client. When enabled,
``query`` joins ``describe_schema`` with the same per-request discipline —
the verified token's namespace restriction narrows first, then the Cedar
``query`` action decides on the public domain UUID, and only an allowed
request is forwarded with this request's bearer token to the loopback Serve
endpoint. Discovery and query are judged independently: a successful
``describe_schema`` never grants an order read.

Forwarding reuses the native ``execute_query`` contract unchanged — payload
keys, the result envelope and the error mapping are the native ones, with the
``invoke`` surface supplied by :class:`~coa_mcp.clients.local_serve.LocalServeClient`.
Identity, roles, graph source and request id never enter tool input: the
subject comes from the guarded call context, and the request id is the guard's
correlation id.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from typing import Any

from coa_ontology.local.control import validate_public_uuid
from coa_serve.tier2.cypher import capability as cypher_capability
from mcp.server.fastmcp import Context

from ..clients.context_manager import ContextManagerError
from ..contracts import normalize_query, semantic_error_result, successful_result
from ..local_auth.service import ALLOWED, SERVICE_UNAVAILABLE
from ..tools.execution import RequestValidationError, execute_query
from .audit import (
    LAYER_CEDAR_DENIED,
    LAYER_FORWARD_FAILED,
    LAYER_INVALID_REQUEST,
    LAYER_NAMESPACE_RESTRICTED,
    LAYER_SERVICE_UNAVAILABLE,
    AuditSink,
    LocalHttpAudit,
)
from .guard import call_context

QUERY_TOOL_NAME = "query"
QUERY_ACTION = "query"

# A submitted statement is not a question: the local surface answers natural
# language only, and a raw Cypher payload is refused before conversion or
# forwarding instead of reaching the planner (spec: 查询输入越界).
_RAW_STATEMENT_START = re.compile(
    r"^\s*(MATCH|OPTIONAL\s+MATCH|RETURN|WITH|UNWIND|USE|CALL|CREATE|MERGE|DELETE|FOREACH|LOAD\s+CSV)\b",
    re.IGNORECASE,
)
_RAW_STATEMENT_KEYWORD = re.compile(r"\b(CALL|DETACH|LOAD\s+CSV|SHUTDOWN|dbms\.|db\.)", re.IGNORECASE)

# Safe detail constants; raw values are never echoed or recorded.
_DETAIL_MISSING_QUERY = "missing_query_arguments"
_DETAIL_UNEXPECTED_ARGUMENTS = "unexpected_arguments"
_DETAIL_INVALID_NAMESPACE = "invalid_namespace_id"
_DETAIL_MISSING_CONTEXT = "missing_request_context"
_DETAIL_MISSING_TOKEN = "missing_request_token"


def validate_query_arguments(arguments: Any) -> str | None:
    """Strict raw validation for the local query tool's ``arguments`` object.

    Returns a safe detail constant for the first violation. A dispatched call
    must pin the one supported strategy shape (standard mode, Tier 2,
    ``nl_to_cypher``, executed); anything else — including identity, role,
    graph source or session fields — is refused here, before any conversion
    or forwarding.
    """
    if not isinstance(arguments, dict):
        return _DETAIL_MISSING_QUERY
    try:
        cypher_capability.validate_tool_arguments(arguments)
    except cypher_capability.ExplicitCypherRequestError:
        return _DETAIL_UNEXPECTED_ARGUMENTS
    if not cypher_capability.is_explicit_cypher_strategy(arguments.get("strategy")):
        return _DETAIL_UNEXPECTED_ARGUMENTS
    query = arguments.get("query")
    if isinstance(query, str) and (_RAW_STATEMENT_START.match(query) or _RAW_STATEMENT_KEYWORD.search(query)):
        return _DETAIL_UNEXPECTED_ARGUMENTS
    return None


def register_query_tool(mcp: Any, deps: Any) -> None:
    """Register the ``query`` tool on an already-assembled local FastMCP.

    Called only when the startup configuration injected a local Serve client;
    the default assembly never calls this, so the default surface stays
    discovery-only.
    """

    @mcp.tool()
    async def query(
        ctx: Context,
        query: str,
        namespaceId: str,
        strategy: str | None = None,
        tierOverride: int | None = None,
        mode: str | None = None,
        execute: bool | None = None,
        maxResults: int = 1000,
        timeoutMs: int | None = None,
        allowClarification: bool | None = None,
        includeDebugInfo: bool | None = None,
    ) -> Any:
        """Query the current local graph deployment with an explicit Tier 2 pinned read (authorized)."""
        return await _run_query(
            ctx,
            deps,
            query,
            namespaceId,
            strategy,
            tierOverride,
            mode,
            execute,
            maxResults,
            timeoutMs,
            allowClarification,
            includeDebugInfo,
        )


async def _run_query(
    ctx: Context,
    deps: Any,
    query: str,
    namespace_id: str,
    strategy: str | None,
    tier_override: int | None,
    mode: str | None,
    execute: bool | None,
    max_results: int,
    timeout_ms: int | None,
    allow_clarification: bool | None,
    include_debug_info: bool | None,
) -> Any:
    """The one admission-and-forward path every local query takes."""
    call = call_context(ctx)
    if call is None:
        return _denied(
            deps.audit_sink,
            correlation_id=uuid.uuid4().hex,
            layer=LAYER_SERVICE_UNAVAILABLE,
            detail=_DETAIL_MISSING_CONTEXT,
            code="SERVICE_UNAVAILABLE",
        )
    correlation_id = call.correlation_id
    identity = call.identity

    try:
        validate_public_uuid(namespace_id)
    except ValueError:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_INVALID_REQUEST,
            detail=_DETAIL_INVALID_NAMESPACE,
            code="INVALID_REQUEST",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
        )

    # The verified token's namespace restriction may only narrow; a hit stops
    # before any role query, exactly as discovery does.
    if not identity.allows_namespace(namespace_id):
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_NAMESPACE_RESTRICTED,
            detail="namespace_not_allowed",
            code="NAMESPACE_UNAVAILABLE",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code="NAMESPACE_UNAVAILABLE",
        )

    # An enabled tool behind a closed capability gate answers
    # STRATEGY_UNAVAILABLE instead of forwarding: the Serve entry would refuse
    # the request, and forwarding would only widen the failure surface.
    if not cypher_capability.available():
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_SERVICE_UNAVAILABLE,
            detail="capability_closed",
            code="STRATEGY_UNAVAILABLE",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
        )

    loop = asyncio.get_running_loop()
    try:
        service = await asyncio.wait_for(
            loop.run_in_executor(deps.executor, deps.service_factory), deps.request_timeout_s
        )
        decision = await asyncio.wait_for(
            loop.run_in_executor(
                deps.executor,
                lambda: service.require(identity.principal, QUERY_ACTION, namespace_id),
            ),
            deps.request_timeout_s,
        )
    except TimeoutError:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_SERVICE_UNAVAILABLE,
            detail="authorization_timeout",
            code="SERVICE_UNAVAILABLE",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
        )
    except Exception as exc:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_SERVICE_UNAVAILABLE,
            detail=f"authorization_unexpected:{type(exc).__name__}",
            code="SERVICE_UNAVAILABLE",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
        )

    if not decision.allowed:
        code = "SERVICE_UNAVAILABLE" if decision.code == SERVICE_UNAVAILABLE else "NAMESPACE_UNAVAILABLE"
        layer = LAYER_SERVICE_UNAVAILABLE if code == "SERVICE_UNAVAILABLE" else LAYER_CEDAR_DENIED
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=layer,
            detail="cedar_denied" if layer == LAYER_CEDAR_DENIED else "service_unavailable",
            code=code,
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code=decision.code,
            candidate_count=decision.candidate_count,
            base_reads=decision.base_reads,
        )

    token = _request_bearer_token(ctx)
    if not token:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_SERVICE_UNAVAILABLE,
            detail=_DETAIL_MISSING_TOKEN,
            code="SERVICE_UNAVAILABLE",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code=decision.code,
        )

    # The trusted profile carries the stable user id the binding resolved and
    # the public domain UUID. Serve re-verifies the token and re-checks the
    # domain; nothing in this profile widens what the token already proves.
    profile = {"userId": identity.principal.user_id, "namespace": namespace_id}
    try:
        result = await execute_query(
            deps.query_client,
            query,
            namespace_id,
            profile,
            token,
            execute=execute,
            tier_override=tier_override,
            mode=mode,
            strategy=strategy,
            include_debug_info=include_debug_info if include_debug_info is not None else False,
            max_results=max_results,
            timeout_ms=timeout_ms,
            allow_clarification=allow_clarification,
            request_id=correlation_id,
        )
    except ContextManagerError as error:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_FORWARD_FAILED,
            detail=f"serve_{error.status_code}",
            code=_serve_error_code(error),
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code=decision.code,
        )
    except RequestValidationError:
        return _denied(
            deps.audit_sink,
            correlation_id=correlation_id,
            layer=LAYER_INVALID_REQUEST,
            detail="invalid_forward_parameters",
            code="INVALID_REQUEST",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code=decision.code,
        )

    _record(
        deps.audit_sink,
        LocalHttpAudit(
            correlation_id=correlation_id,
            status=200,
            reject_layer="",
            principal_alias=identity.principal.user_id,
            namespace_id=namespace_id,
            action=QUERY_ACTION,
            decision_code=decision.code,
            code=ALLOWED,
            candidate_count=decision.candidate_count,
            base_reads=decision.base_reads,
        ),
    )
    # The result envelope is validated and wrapped exactly like the native
    # query tool, so one client contract serves both surfaces.
    return successful_result(normalize_query(result))


def _serve_error_code(error: ContextManagerError) -> str:
    """Map a Serve error onto the caller-safe tool code, native parity first."""
    explicit = {
        "QueryAccessDeniedError": "QUERY_ACCESS_DENIED",
        "QueryIncompleteError": "QUERY_INCOMPLETE",
        "QueryNotExpressibleError": "QUERY_NOT_EXPRESSIBLE",
        "StrategyUnavailableError": "STRATEGY_UNAVAILABLE",
    }
    error_type = error.error_type or ""
    if error_type in explicit:
        return explicit[error_type]
    if error.status_code == 400:
        return "INVALID_REQUEST"
    if error.status_code == 401:
        return "AUTHENTICATION_REQUIRED"
    if error.status_code in (403, 404):
        return "NAMESPACE_UNAVAILABLE"
    return "SERVICE_UNAVAILABLE"


def _request_bearer_token(ctx: Context) -> str:
    """The raw bearer token of this request, read only at forward time.

    The forwarding adapter takes the credential straight from the guarded
    request, keeps it out of the call context, the audit and any cache, and
    hands it to exactly one outbound call.
    """
    try:
        request = ctx.request_context.request
    except (AttributeError, ValueError):
        return ""
    if request is None or not hasattr(request, "headers"):
        return ""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:]
    return ""


def _denied(sink: AuditSink, *, correlation_id: str, layer: str, detail: str, code: str, **fields: Any):
    """Record one sanitized denial and answer the semantic error contract."""
    _record(
        sink,
        LocalHttpAudit(correlation_id=correlation_id, status=200, reject_layer=layer, detail=detail, **fields),
    )
    return semantic_error_result(code, correlation_id=correlation_id)  # type: ignore[arg-type]


def _record(sink: AuditSink, record: LocalHttpAudit) -> None:
    """Persist one sanitized record; sink failures never change the result."""
    with contextlib.suppress(Exception):
        sink.write(record.as_dict())
