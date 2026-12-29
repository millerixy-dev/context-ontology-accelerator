# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared read-only ontology discovery used by both stdio entry points.

Both the offline VS01 entry point and the authorized entry point resolve the
current deployment, validate the loopback reader endpoint and filter classes
through this module. Authorization is intentionally *not* performed here: the
authorized entry point gates the call before reaching :func:`read_schema`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from coa_model_runtime.active import read_active
from coa_model_runtime.control import LocalControl, validate_public_uuid
from coa_model_runtime.jena import CrossDomainGraphError, JenaTransportError, SlotEndpoint, build_jena_adapter
from coa_model_runtime.ttl import read_release

from .contracts import (
    DescribeSchemaToolResult,
    normalize_describe_schema,
    semantic_error_result,
    successful_result,
)

JenaAdapterFactory = Callable[[SlotEndpoint, str], Any]


@dataclass(frozen=True)
class DiscoveryResult:
    """The resolved schema payload, or a semantic error code."""

    payload: dict[str, Any] | None = None
    error: str | None = None


def validate_reader_endpoint(endpoint: str) -> str | None:
    """Return an error code when *endpoint* is not an accepted loopback reader URL.

    Accepts only plain ``http`` on a loopback host with the exact ``/coa/query``
    path and no user info, query or fragment. The accepted host set and path
    are identical to the historical VS01 entry point.
    """
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != "/coa/query"
    ):
        return "SERVICE_UNAVAILABLE"
    return None


def resolve_schema(
    state: Path,
    namespace_id: str,
    *,
    limit: int,
    include_properties: bool,
    class_filter: str | None,
    username: str,
    password: str,
    ttl: bool = False,
    ttl_root: Path | None = None,
    adapter_factory: JenaAdapterFactory = build_jena_adapter,
) -> DiscoveryResult:
    """Resolve the active deployment's schema for a bound namespace.

    The caller has already validated the public UUID and the namespace binding.
    LocalControl is read in a short-lived read-only connection; the Fuseki
    endpoint is validated before any graph request. Returns a payload or a
    caller-safe error code; never raises for expected control/graph conditions.
    With ``ttl_root`` the engine's ACTIVE row is resolved per request instead of
    a static manifest path.
    """
    if ttl and ttl_root is not None:
        artifact = read_active(namespace_id, release_root=ttl_root)
        snapshot = read_release(artifact.path, namespace_id)
        classes = snapshot.classes
        release = snapshot.release
    elif ttl:
        snapshot = read_release(state, namespace_id)
        classes = snapshot.classes
        release = snapshot.release
    else:
        with LocalControl(state / "control.sqlite3", read_only=True) as control:
            namespace = control.resolve_namespace(namespace_id)
            if namespace is None:
                return DiscoveryResult(error="NAMESPACE_UNAVAILABLE")
            deployment = control.current_deployment(namespace.domain_key)
            if deployment is None or deployment.read_endpoint is None:
                return DiscoveryResult(error="NAMESPACE_UNAVAILABLE")
            graph_names = tuple(
                entry.graph_iri for entry in control.release_graphs(namespace.domain_key, deployment.release)
            )

        error = validate_reader_endpoint(deployment.read_endpoint)
        if error is not None:
            return DiscoveryResult(error=error)

        parsed = urlsplit(deployment.read_endpoint)
        slot = SlotEndpoint(f"{parsed.scheme}://{parsed.netloc}", username=username, password=password)
        classes = adapter_factory(slot, namespace.domain_key).get_namespace_schema(graph_names)

        release = deployment.release
    matching: list[dict[str, Any]] = []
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
    payload = normalize_describe_schema({"classes": matching, "ontologyVersion": release})
    return DiscoveryResult(payload=payload)


def to_tool_result(result: DiscoveryResult) -> DescribeSchemaToolResult:
    """Convert a discovery result into the MCP tool result contract."""
    if result.error is not None:
        return semantic_error_result(result.error)  # type: ignore[arg-type]
    assert result.payload is not None
    return successful_result(result.payload)


def validate_request_uuid(namespace_id: str) -> str | None:
    """Validate a caller-supplied public UUID; return an error code or ``None``."""
    try:
        validate_public_uuid(namespace_id)
    except ValueError:
        return "INVALID_REQUEST"
    return None


DISCOVERY_ERRORS = (sqlite3.Error, CrossDomainGraphError, JenaTransportError, ValueError, KeyError)
