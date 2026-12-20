# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The single-namespace, read-only VS01 stdio entry point for local test data."""

import argparse
import asyncio
import os
from pathlib import Path
from typing import Annotated

from coa_ontology.local.jena import build_jena_adapter
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .contracts import DescribeSchemaToolResult, semantic_error_result
from .local_discovery import DISCOVERY_ERRORS, resolve_schema, to_tool_result, validate_request_uuid


def build_server(state: Path, namespace_id: str, username: str, password: str) -> FastMCP:
    """Bind a local server to an operator-selected test namespace."""
    from coa_ontology.local.control import validate_public_uuid

    validate_public_uuid(namespace_id)
    server = FastMCP("coa-vs01")

    def read_schema(limit: int, include_properties: bool, class_filter: str | None) -> DescribeSchemaToolResult:
        result = resolve_schema(
            state,
            namespace_id,
            limit=limit,
            include_properties=include_properties,
            class_filter=class_filter,
            username=username,
            password=password,
            adapter_factory=build_jena_adapter,
        )
        return to_tool_result(result)

    @server.tool()
    async def describe_schema(
        namespaceId: str,
        maxResults: Annotated[int, Field(ge=1)] = 100,
        includeProperties: bool = True,
        classFilter: str | None = None,
    ) -> DescribeSchemaToolResult:
        """Describe classes and properties from the active local ontology deployment."""
        if validate_request_uuid(namespaceId) is not None:
            return semantic_error_result("INVALID_REQUEST")
        if namespaceId != namespace_id:
            return semantic_error_result("NAMESPACE_UNAVAILABLE")
        try:
            return await asyncio.to_thread(read_schema, min(maxResults, 500), includeProperties, classFilter)
        except DISCOVERY_ERRORS:
            return semantic_error_result("SERVICE_UNAVAILABLE")

    return server


def main() -> None:
    """Start the local MCP process on standard input and output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=os.environ.get("COA_VS01_STATE"), required=False)
    parser.add_argument("--namespace-id", required=True)
    args = parser.parse_args()
    if args.state is None:
        parser.error("provide --state or COA_VS01_STATE")
    username = os.environ.get("COA_VS01_READER_USER")
    password = os.environ.get("COA_VS01_READER_PASSWORD")
    if not username or not password:
        parser.error("set COA_VS01_READER_USER and COA_VS01_READER_PASSWORD")
    from coa_ontology.local.control import validate_public_uuid

    try:
        validate_public_uuid(args.namespace_id)
    except ValueError as exc:
        parser.error(str(exc))
    server = build_server(args.state, args.namespace_id, username, password)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
