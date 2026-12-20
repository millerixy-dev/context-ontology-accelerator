# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authorized, single-namespace stdio entry point for local ontology discovery.

Unlike the offline VS01 entry point, this process requires a trusted identity
and an authorization service at startup and gates every request with Cedar
before touching LocalControl or Fuseki. It exposes only ``describe_schema`` and
never falls back to the offline path or another backend.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

from coa_ontology.local.control import validate_public_uuid
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .contracts import DescribeSchemaToolResult, ErrorCode, semantic_error_result
from .local_auth.identity import (
    IdentityProvider,
    IdentityUnavailableError,
    PrincipalDisabledError,
)
from .local_auth.service import ALLOWED, DENIED, SERVICE_UNAVAILABLE, AuthorizationService
from .local_discovery import DISCOVERY_ERRORS, resolve_schema, to_tool_result

# Audit logger writes to stderr so it never contaminates the stdio protocol.
_AUDIT = logging.getLogger("coa_mcp.authorized_stdio")
if not _AUDIT.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _AUDIT.addHandler(_handler)
    _AUDIT.setLevel(logging.INFO)


@dataclass
class AuditRecord:
    """A redacted audit record for one tool call."""

    correlation_id: str
    user_id: str
    namespace_id: str
    action: str
    code: str
    probe_calls: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize the record with no grant content or graph data."""
        return {
            "correlation_id": self.correlation_id,
            "user_id": self.user_id,
            "namespace_id": self.namespace_id,
            "action": self.action,
            "code": self.code,
            "probe_calls": self.probe_calls,
            "notes": self.notes,
        }


def _new_correlation_id() -> str:
    return str(uuid.uuid4())


def build_server(
    state: Path,
    namespace_id: str,
    username: str,
    password: str,
    *,
    identity_provider: IdentityProvider,
    auth_service: AuthorizationService,
    adapter_factory: Callable[[Any, str], Any] | None = None,
) -> FastMCP:
    """Build the authorized server, failing at startup if a dependency is missing.

    The namespace UUID is validated at construction; the process refuses to
    start with a malformed binding, missing identity provider or missing
    authorization service. ``validate_public_uuid`` raises ``ValueError`` on a
    bad UUID, which the CLI turns into a startup error.
    """
    if identity_provider is None or auth_service is None:
        raise ValueError("authorized stdio requires an identity provider and an authorization service")
    if not username or not password:
        raise ValueError("authorized stdio requires reader credentials")
    validate_public_uuid(namespace_id)

    # The discovery probe records that the target UUID reached the read path
    # exactly once on an allowed decision. It carries no grant content.
    probe_calls: list[str] = []

    def probe(target: str) -> None:
        probe_calls.append(target)

    server = FastMCP("coa-authorized")

    @server.tool()
    async def describe_schema(
        namespaceId: str,
        maxResults: Annotated[int, Field(ge=1)] = 100,
        includeProperties: bool = True,
        classFilter: str | None = None,
    ) -> DescribeSchemaToolResult:
        """Describe classes from the active local ontology deployment (authorized)."""
        correlation_id = _new_correlation_id()
        user_id = ""
        try:
            validate_public_uuid(namespaceId)
        except ValueError:
            _AUDIT.info(
                json.dumps(AuditRecord(correlation_id, "", namespaceId, "viewOntology", "INVALID_REQUEST").as_dict())
            )
            return semantic_error_result("INVALID_REQUEST", correlation_id=correlation_id)
        if namespaceId != namespace_id:
            _AUDIT.info(json.dumps(AuditRecord(correlation_id, "", namespaceId, "viewOntology", DENIED).as_dict()))
            return semantic_error_result("NAMESPACE_UNAVAILABLE", correlation_id=correlation_id)

        try:
            identity = identity_provider.resolve()
            user_id = identity.user_id
        except PrincipalDisabledError:
            _AUDIT.info(json.dumps(AuditRecord(correlation_id, user_id, namespaceId, "viewOntology", DENIED).as_dict()))
            return semantic_error_result("NAMESPACE_UNAVAILABLE", correlation_id=correlation_id)
        except IdentityUnavailableError:
            _AUDIT.info(
                json.dumps(
                    AuditRecord(correlation_id, user_id, namespaceId, "viewOntology", SERVICE_UNAVAILABLE).as_dict()
                )
            )
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)

        probe_calls.clear()
        decision = auth_service.require(identity, "viewOntology", namespaceId, probe=probe)
        record = AuditRecord(
            correlation_id=correlation_id,
            user_id=user_id,
            namespace_id=namespaceId,
            action="viewOntology",
            code=decision.code,
            probe_calls=decision.probe_calls,
        )
        if not decision.allowed:
            code: ErrorCode = "SERVICE_UNAVAILABLE" if decision.code == SERVICE_UNAVAILABLE else "NAMESPACE_UNAVAILABLE"
            _AUDIT.info(json.dumps(record.as_dict()))
            return semantic_error_result(code, correlation_id=correlation_id)

        try:
            result = await asyncio.to_thread(
                resolve_schema,
                state,
                namespaceId,
                limit=min(maxResults, 500),
                include_properties=includeProperties,
                class_filter=classFilter,
                username=username,
                password=password,
                **({"adapter_factory": adapter_factory} if adapter_factory else {}),
            )
        except DISCOVERY_ERRORS:
            record.code = SERVICE_UNAVAILABLE
            _AUDIT.info(json.dumps(record.as_dict()))
            return semantic_error_result("SERVICE_UNAVAILABLE", correlation_id=correlation_id)
        if result.error is not None:
            # A discovery-level failure (no active deployment, bad endpoint, ...)
            # must be reflected in the audit record, not left as an allow.
            record.code = result.error
            _AUDIT.info(json.dumps(record.as_dict()))
            return to_tool_result(result)
        record.code = ALLOWED
        record.probe_calls = len(probe_calls)
        _AUDIT.info(json.dumps(record.as_dict()))
        return to_tool_result(result)

    return server


def main() -> None:
    """Start the authorized MCP process on standard input and output."""
    from .local_auth.endpoint import EndpointConfig, from_process_env, install
    from .local_auth.identity import FileIdentityProvider
    from .local_auth.runtime import build_service

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=os.environ.get("COA_VS01_STATE"), required=False)
    parser.add_argument("--namespace-id", required=True)
    parser.add_argument("--trust-config", type=Path, default=os.environ.get("COA_AUTH_TRUST_CONFIG"), required=False)
    parser.add_argument("--subject", required=True, help="stable principal id bound at startup")
    args = parser.parse_args()

    if args.state is None:
        parser.error("provide --state or COA_VS01_STATE")
    if args.trust_config is None:
        parser.error("provide --trust-config or COA_AUTH_TRUST_CONFIG")
    username = os.environ.get("COA_VS01_READER_USER")
    password = os.environ.get("COA_VS01_READER_PASSWORD")
    if not username or not password:
        parser.error("set COA_VS01_READER_USER and COA_VS01_READER_PASSWORD")

    config: EndpointConfig = from_process_env()
    try:
        install(config)
        identity = FileIdentityProvider(args.trust_config, args.subject)
        service = build_service()
        server = build_server(
            args.state,
            args.namespace_id,
            username,
            password,
            identity_provider=identity,
            auth_service=service,
        )
    except ValueError as exc:
        parser.error(str(exc))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
