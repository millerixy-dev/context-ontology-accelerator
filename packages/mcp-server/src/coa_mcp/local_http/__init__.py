# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local HTTP MCP entry point: one loopback address, per-request identities.

The package assembles a dedicated FastMCP instance that exposes only the
read-only ``describe_schema`` tool over a stateless Streamable HTTP
``/mcp`` endpoint. A pure ASGI guard runs before the SDK on every request:

1. generate a server-side correlation id and echo it back on every response;
2. reject mismatched Host values (421) and unapproved Origins (403) before
   any credential processing;
3. validate the single Bearer access token and re-resolve the trusted local
   principal per request, so revocation and disablement take effect
   immediately;
4. expose the immutable per-request identity and correlation id to the tool
   through the request scope state only — never through arguments, globals
   or session storage.
"""

from .audit import (
    LAYER_AUTH_FAILED,
    LAYER_CEDAR_DENIED,
    LAYER_DISCOVERY_FAILED,
    LAYER_HOST_FORBIDDEN,
    LAYER_IDENTITY_DENIED,
    LAYER_INVALID_REQUEST,
    LAYER_NAMESPACE_RESTRICTED,
    LAYER_ORIGIN_FORBIDDEN,
    LAYER_SERVICE_UNAVAILABLE,
    FileAuditSink,
    LocalHttpAudit,
    LoggerAuditSink,
)
from .guard import (
    AUTH_TIMEOUT_DETAIL,
    CALL_CONTEXT_KEY,
    LOOPBACK_HOSTS,
    GuardMiddleware,
    LocalHttpCallContext,
    allowed_host_values,
    allowed_origin_values,
    is_loopback_host,
)
from .main import main
from .server import (
    DISCOVERY_TOOL_NAME,
    LocalHttpFastMCP,
    ServerDeps,
    validate_raw_arguments,
)

__all__ = [
    "AUTH_TIMEOUT_DETAIL",
    "CALL_CONTEXT_KEY",
    "DISCOVERY_TOOL_NAME",
    "FileAuditSink",
    "GuardMiddleware",
    "LAYER_AUTH_FAILED",
    "LAYER_CEDAR_DENIED",
    "LAYER_DISCOVERY_FAILED",
    "LAYER_HOST_FORBIDDEN",
    "LAYER_IDENTITY_DENIED",
    "LAYER_INVALID_REQUEST",
    "LAYER_NAMESPACE_RESTRICTED",
    "LAYER_ORIGIN_FORBIDDEN",
    "LAYER_SERVICE_UNAVAILABLE",
    "LocalHttpAudit",
    "LocalHttpCallContext",
    "LocalHttpFastMCP",
    "LoggerAuditSink",
    "LOOPBACK_HOSTS",
    "ServerDeps",
    "allowed_host_values",
    "allowed_origin_values",
    "is_loopback_host",
    "main",
    "validate_raw_arguments",
]
