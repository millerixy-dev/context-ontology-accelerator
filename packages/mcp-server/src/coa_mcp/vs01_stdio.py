# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The single-namespace, read-only VS01 stdio entry point for local test data."""

import argparse
import asyncio
import os
import sqlite3
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from coa_ontology.local.control import LocalControl, validate_public_uuid
from coa_ontology.local.jena import CrossDomainGraphError, JenaTransportError, SlotEndpoint, build_jena_adapter
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .contracts import DescribeSchemaToolResult, normalize_describe_schema, semantic_error_result, successful_result


def build_server(state: Path, namespace_id: str, username: str, password: str) -> FastMCP:
    """Bind a local server to an operator-selected test namespace."""
    validate_public_uuid(namespace_id)
    server = FastMCP("coa-vs01")

    def read_schema(limit: int, include_properties: bool, class_filter: str | None) -> DescribeSchemaToolResult:
        with LocalControl(state / "control.sqlite3", read_only=True) as control:
            namespace = control.resolve_namespace(namespace_id)
            if namespace is None:
                return semantic_error_result("NAMESPACE_UNAVAILABLE")
            deployment = control.current_deployment(namespace.domain_key)
            if deployment is None or deployment.read_endpoint is None:
                return semantic_error_result("NAMESPACE_UNAVAILABLE")
            graph_names = tuple(
                entry.graph_iri for entry in control.release_graphs(namespace.domain_key, deployment.release)
            )

        endpoint = urlsplit(deployment.read_endpoint)
        if (
            endpoint.scheme != "http"
            or endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}
            or endpoint.username is not None
            or endpoint.query
            or endpoint.fragment
            or endpoint.path != "/coa/query"
        ):
            return semantic_error_result("SERVICE_UNAVAILABLE")
        slot = SlotEndpoint(f"{endpoint.scheme}://{endpoint.netloc}", username=username, password=password)
        classes = build_jena_adapter(slot, namespace.domain_key).get_namespace_schema(graph_names)
        matching = []
        for uri, item in classes.items():
            if class_filter and not (
                uri == class_filter or (class_filter.endswith(("#", "/")) and uri.startswith(class_filter))
            ):
                continue
            if not include_properties:
                item = {key: value for key, value in item.items() if key != "properties"}
            matching.append(item)
            if len(matching) == limit:
                break
        return successful_result(
            normalize_describe_schema({"classes": matching, "ontologyVersion": deployment.release})
        )

    @server.tool()
    async def describe_schema(
        namespaceId: str,
        maxResults: Annotated[int, Field(ge=1)] = 100,
        includeProperties: bool = True,
        classFilter: str | None = None,
    ) -> DescribeSchemaToolResult:
        """Describe classes and properties from the active local ontology deployment."""
        try:
            validate_public_uuid(namespaceId)
        except ValueError:
            return semantic_error_result("INVALID_REQUEST")
        if namespaceId != namespace_id:
            return semantic_error_result("NAMESPACE_UNAVAILABLE")
        try:
            return await asyncio.to_thread(read_schema, min(maxResults, 500), includeProperties, classFilter)
        except (sqlite3.Error, CrossDomainGraphError, JenaTransportError, ValueError, KeyError):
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
    try:
        server = build_server(args.state, args.namespace_id, username, password)
    except ValueError as exc:
        parser.error(str(exc))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
