# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local HTTP MCP server: one read-only tool behind the ASGI guard.

The instance is assembled independently from the native server: it registers
exactly ``describe_schema`` and reuses the shared discovery and authorization
components. The FastMCP subclass intercepts ``call_tool`` while the raw
JSON-RPC ``arguments`` object is still untouched, so malformed tool input is
answered with the semantic error contract instead of SDK conversion text.
Every dispatched call re-reads the per-request identity from the guarded
request scope, re-checks the verified token's namespace restriction, creates
its own authorization service and only then reads LocalControl and Fuseki.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from coa_ontology.local.control import validate_public_uuid
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from ..contracts import DescribeSchemaToolResult, ErrorCode, semantic_error_result
from ..local_auth.service import ALLOWED, SERVICE_UNAVAILABLE, VIEW_ONTOLOGY
from ..local_discovery import DISCOVERY_ERRORS, JenaAdapterFactory, resolve_schema, to_tool_result
from .audit import (
    LAYER_CEDAR_DENIED,
    LAYER_DISCOVERY_FAILED,
    LAYER_INVALID_REQUEST,
    LAYER_NAMESPACE_RESTRICTED,
    LAYER_SERVICE_UNAVAILABLE,
    AuditSink,
    LocalHttpAudit,
)
from .guard import (
    GuardMiddleware,
    allowed_host_values,
    allowed_origin_values,
    call_context,
)

DISCOVERY_TOOL_NAME = "describe_schema"
PUBLIC_ARGUMENT_KEYS = frozenset({"namespaceId", "maxResults", "includeProperties", "classFilter"})

# Safe detail constants for the raw-argument adapter; raw values are never
# echoed back or recorded.
_DETAIL_MISSING_NAMESPACE = "missing_namespace_id"
_DETAIL_INVALID_NAMESPACE = "invalid_namespace_id"
_DETAIL_INVALID_MAX_RESULTS = "invalid_max_results"
_DETAIL_INVALID_INCLUDE_PROPERTIES = "invalid_include_properties"
_DETAIL_INVALID_CLASS_FILTER = "invalid_class_filter"
_DETAIL_UNEXPECTED_ARGUMENTS = "unexpected_arguments"
_DETAIL_MISSING_CONTEXT = "missing_request_context"

DISCOVERY_LIMIT_MAX = 500


def validate_raw_arguments(arguments: Any) -> str | None:
    """Strictly validate the raw ``arguments`` object before model conversion.

    Returns a safe detail constant for the first violation, or ``None`` when
    the object carries exactly the four public parameters with valid types.
    Boolean values masquerading as integers are rejected here so the semantic
    error contract — not SDK conversion text — reaches the caller.
    """
    if not isinstance(arguments, dict):
        return _DETAIL_MISSING_NAMESPACE
    if set(arguments) - PUBLIC_ARGUMENT_KEYS:
        return _DETAIL_UNEXPECTED_ARGUMENTS
    namespace_id = arguments.get("namespaceId")
    if namespace_id is None:
        return _DETAIL_MISSING_NAMESPACE
    if not isinstance(namespace_id, str):
        return _DETAIL_INVALID_NAMESPACE
    try:
        validate_public_uuid(namespace_id)
    except ValueError:
        return _DETAIL_INVALID_NAMESPACE
    # The public form is the canonical lower-case rendering only; shared
    # validation accepts other spellings, the adapter does not.
    if namespace_id != namespace_id.lower() or namespace_id != str(uuid.UUID(namespace_id)):
        return _DETAIL_INVALID_NAMESPACE
    if "maxResults" in arguments:
        max_results = arguments["maxResults"]
        if isinstance(max_results, bool) or not isinstance(max_results, int) or max_results < 1:
            return _DETAIL_INVALID_MAX_RESULTS
    if "includeProperties" in arguments and not isinstance(arguments["includeProperties"], bool):
        return _DETAIL_INVALID_INCLUDE_PROPERTIES
    class_filter = arguments.get("classFilter")
    if class_filter is not None and not isinstance(class_filter, str):
        return _DETAIL_INVALID_CLASS_FILTER
    return None


class LocalHttpFastMCP(FastMCP):
    """FastMCP with the raw-argument adapter for the registered local tools."""

    def __init__(self, *args: Any, audit_sink: AuditSink | None = None, **kwargs: Any) -> None:
        """Keep the native constructor; only the audit sink is added."""
        super().__init__(*args, **kwargs)
        self._adapter_audit_sink = audit_sink
        self._adapter_validators: dict[str, Callable[[Any], str | None]] = {}

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Validate raw arguments for the registered local tools, then delegate.

        ``call_tool`` is the dispatch boundary: a legal ``tools/call`` that
        names a registered tool has been dispatched, and its ``arguments``
        object is still raw. Validation failures answer with the semantic
        error contract (``isError=true``, string code ``INVALID_REQUEST``)
        instead of raising, so no SDK conversion text replaces the contract.
        """
        validator = self._adapter_validators.get(name)
        if validator is not None:
            context = self.get_context()
            call = call_context(context)
            if call is None:
                correlation_id = uuid.uuid4().hex
                self._record_adapter_rejection(correlation_id, LAYER_SERVICE_UNAVAILABLE, _DETAIL_MISSING_CONTEXT)
                return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)
            detail = validator(arguments)
            if detail is not None:
                self._record_adapter_rejection(call.correlation_id, LAYER_INVALID_REQUEST, detail)
                return semantic_error_result("INVALID_REQUEST", correlation_id=call.correlation_id)
        return await super().call_tool(name, arguments)

    def register_argument_validator(self, tool_name: str, validator: Callable[[Any], str | None]) -> None:
        """Attach a raw-argument validator to a registered tool."""
        self._adapter_validators[tool_name] = validator

    def _record_adapter_rejection(self, correlation_id: str, layer: str, detail: str) -> None:
        """Persist one sanitized adapter rejection; sink failures never raise."""
        if self._adapter_audit_sink is None:
            return
        record = LocalHttpAudit(
            correlation_id=correlation_id,
            status=200,
            reject_layer=layer,
            detail=detail,
        )
        with contextlib.suppress(Exception):
            self._adapter_audit_sink.write(record.as_dict())


@dataclass
class ServerDeps:
    """Injected dependencies for the local HTTP MCP server."""

    validator: Any
    identity_provider_factory: Callable[[], Any]
    service_factory: Callable[[], Any]
    state_dir: Path
    username: str
    password: str
    audit_sink: AuditSink
    executor: ThreadPoolExecutor
    request_timeout_s: float
    mcp_allowed_clients: frozenset[str]
    adapter_factory: JenaAdapterFactory | None = None
    # Injected only when the startup configuration explicitly enables the
    # local order query; ``None`` keeps the default discovery-only surface.
    query_client: Any | None = None


def build_server(
    deps: ServerDeps,
    *,
    host: str,
    port: int,
    extra_allowed_origins: tuple[str, ...] = (),
    correlation_factory: Callable[[], str] | None = None,
) -> tuple[LocalHttpFastMCP, GuardMiddleware]:
    """Assemble the FastMCP instance and the guarded ASGI app.

    Host and Origin allow-lists derive from the actual loopback listener;
    the SDK's own transport protection stays enabled behind the guard as a
    second, independent check. The returned middleware is the ASGI app to
    serve with Uvicorn.
    """
    allowed_hosts = allowed_host_values(host, port)
    allowed_origins = allowed_origin_values(host, port) | set(extra_allowed_origins)
    mcp = LocalHttpFastMCP(
        name="coa-local-http-mcp",
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted(allowed_hosts),
            allowed_origins=sorted(allowed_origins),
        ),
        audit_sink=deps.audit_sink,
    )

    @mcp.tool()
    async def describe_schema(
        ctx: Context,
        namespaceId: str,
        maxResults: Annotated[int, Field(ge=1)] = 100,
        includeProperties: bool = True,
        classFilter: str | None = None,
    ) -> DescribeSchemaToolResult:
        """Describe classes from the current local ontology deployment (authorized)."""
        call = call_context(ctx)
        if call is None:
            correlation_id = uuid.uuid4().hex
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_SERVICE_UNAVAILABLE,
                    detail=_DETAIL_MISSING_CONTEXT,
                ),
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)
        correlation_id = call.correlation_id
        identity = call.identity
        try:
            validate_public_uuid(namespaceId)
        except ValueError:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_INVALID_REQUEST,
                    detail=_DETAIL_INVALID_NAMESPACE,
                ),
            )
            return semantic_error_result("INVALID_REQUEST", correlation_id=correlation_id)

        # The verified token's namespace restriction may only narrow; a hit
        # stops before any role query.
        if not identity.allows_namespace(namespaceId):
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_NAMESPACE_RESTRICTED,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code="NAMESPACE_UNAVAILABLE",
                    code="NAMESPACE_UNAVAILABLE",
                    detail="namespace_not_allowed",
                ),
            )
            return semantic_error_result("NAMESPACE_UNAVAILABLE", correlation_id=correlation_id)

        loop = asyncio.get_running_loop()
        probe_targets: list[str] = []
        try:
            service = await asyncio.wait_for(
                loop.run_in_executor(deps.executor, deps.service_factory), deps.request_timeout_s
            )
            decision = await asyncio.wait_for(
                loop.run_in_executor(
                    deps.executor,
                    lambda: service.require(identity.principal, VIEW_ONTOLOGY, namespaceId, probe=probe_targets.append),
                ),
                deps.request_timeout_s,
            )
        except TimeoutError:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_SERVICE_UNAVAILABLE,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code="",
                    code=SERVICE_UNAVAILABLE,
                    detail="authorization_timeout",
                ),
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)
        except Exception as exc:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_SERVICE_UNAVAILABLE,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code="",
                    code=SERVICE_UNAVAILABLE,
                    detail=f"authorization_unexpected:{type(exc).__name__}",
                ),
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)

        if not decision.allowed:
            code: ErrorCode = "SERVICE_UNAVAILABLE" if decision.code == SERVICE_UNAVAILABLE else "NAMESPACE_UNAVAILABLE"
            layer = LAYER_SERVICE_UNAVAILABLE if code == "SERVICE_UNAVAILABLE" else LAYER_CEDAR_DENIED
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=layer,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code=decision.code,
                    code=code,
                    candidate_count=decision.candidate_count,
                    base_reads=decision.base_reads,
                    probe_calls=decision.probe_calls,
                ),
            )
            return semantic_error_result(code, correlation_id=correlation_id)

        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(
                    deps.executor,
                    lambda: resolve_schema(
                        deps.state_dir,
                        namespaceId,
                        limit=min(maxResults, DISCOVERY_LIMIT_MAX),
                        include_properties=includeProperties,
                        class_filter=classFilter,
                        username=deps.username,
                        password=deps.password,
                        **({"adapter_factory": deps.adapter_factory} if deps.adapter_factory else {}),
                    ),
                ),
                deps.request_timeout_s,
            )
        except TimeoutError:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_DISCOVERY_FAILED,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code=decision.code,
                    code="SERVICE_UNAVAILABLE",
                    candidate_count=decision.candidate_count,
                    base_reads=decision.base_reads,
                    probe_calls=decision.probe_calls,
                    detail="discovery_timeout",
                ),
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)
        except DISCOVERY_ERRORS as exc:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_DISCOVERY_FAILED,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code=decision.code,
                    code="SERVICE_UNAVAILABLE",
                    candidate_count=decision.candidate_count,
                    base_reads=decision.base_reads,
                    probe_calls=decision.probe_calls,
                    detail=f"discovery_unexpected:{type(exc).__name__}",
                ),
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)

        if result.error is not None:
            _record(
                deps.audit_sink,
                LocalHttpAudit(
                    correlation_id=correlation_id,
                    status=200,
                    reject_layer=LAYER_DISCOVERY_FAILED,
                    principal_alias=identity.principal.user_id,
                    namespace_id=namespaceId,
                    action=VIEW_ONTOLOGY,
                    decision_code=decision.code,
                    code=result.error,
                    candidate_count=decision.candidate_count,
                    base_reads=decision.base_reads,
                    probe_calls=decision.probe_calls,
                ),
            )
            return to_tool_result(result)

        _record(
            deps.audit_sink,
            LocalHttpAudit(
                correlation_id=correlation_id,
                status=200,
                reject_layer="",
                principal_alias=identity.principal.user_id,
                namespace_id=namespaceId,
                action=VIEW_ONTOLOGY,
                decision_code=decision.code,
                code=ALLOWED,
                candidate_count=decision.candidate_count,
                base_reads=decision.base_reads,
                probe_calls=decision.probe_calls,
            ),
        )
        return to_tool_result(result)

    mcp.register_argument_validator(DISCOVERY_TOOL_NAME, validate_raw_arguments)

    # The order query joins the surface only through an explicit startup
    # decision; the default assembly stays discovery-only (spec: 启用本地订单
    # 查询 lists exactly describe_schema and query when enabled).
    if deps.query_client is not None:
        from .query import QUERY_TOOL_NAME, register_query_tool, validate_query_arguments

        register_query_tool(mcp, deps)
        mcp.register_argument_validator(QUERY_TOOL_NAME, validate_query_arguments)

    app = mcp.streamable_http_app()
    guard = GuardMiddleware(
        app,
        validator=deps.validator,
        identity_provider_factory=deps.identity_provider_factory,
        allowed_hosts=allowed_hosts,
        allowed_origins=frozenset(allowed_origins),
        mcp_allowed_clients=deps.mcp_allowed_clients,
        executor=deps.executor,
        request_timeout_s=deps.request_timeout_s,
        audit_sink=deps.audit_sink,
        correlation_factory=correlation_factory,
    )
    return mcp, guard


def _record(sink: AuditSink, record: LocalHttpAudit) -> None:
    """Persist one sanitized record; sink failures never change the result."""
    with contextlib.suppress(Exception):
        sink.write(record.as_dict())
