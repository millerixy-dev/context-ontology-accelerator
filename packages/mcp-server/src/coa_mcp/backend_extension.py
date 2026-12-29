# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Explicit backend extension assembly for the native MCP server (``SCL_MCPX_*``).

Registers additional read-only routes beside the native path without touching
the native default dispatch, the process environment or the default SDK
session: shared ontology discovery plus one explicit-strategy query backend
(``nl_to_sql``) served by the independently started loopback SQL entry. The
identity and authorization stacks are this assembly's own — the binding DAO
and the authorization service read explicitly bound endpoint resources per
request, never the ambient environment.

Without ``SCL_MCPX_*`` nothing here is registered and the native server
dispatches exactly as before.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import structlog
from coa_model_runtime.active import verify_deployment
from coa_model_runtime.control import validate_public_uuid

from . import backend_dispatch
from .clients.local_serve import LocalServeClient, validate_loopback_endpoint
from .config import MCPConfig
from .local_auth.cli import _binding_dao
from .local_auth.endpoint import EndpointConfig, from_process_env
from .local_auth.endpoint import validate as validate_endpoint
from .local_auth.http_identity import build_http_identity
from .local_auth.runtime import build_explicit_service
from .local_auth.service import VIEW_ONTOLOGY
from .local_native import (
    DEFAULT_MAX_WORKERS,
    DEFAULT_MCP_ALLOWED_CLIENT,
    DEFAULT_QUERY_TIMEOUT_S,
    DEFAULT_REQUEST_TIMEOUT_S,
    QUERY_ACTION,
)

logger = structlog.get_logger(__name__)

SQL_STRATEGY = "nl_to_sql"

_STATE: ThreadPoolExecutor | None = None


def enabled() -> bool:
    """Whether this process was started with the extension assembly."""
    return _STATE is not None


def install(config: MCPConfig, *, query_client_factory: Callable[[], Any] | None = None) -> bool:
    """Register the extension routes when the startup configuration enables them.

    Called before the server listens. Returns ``False`` on the default native
    path; raises on any invalid extension configuration so the process stops
    instead of silently serving the default backend with extension settings
    present. ``query_client_factory`` replaces the loopback SQL client —
    tests pass a recording client implementing the same protocol.
    """
    global _STATE, _TTL_ROOT
    if _STATE is not None:
        raise RuntimeError("the dispatch extension is already installed")
    if config.mcpx_oidc_config is None or config.mcpx_sql_endpoint is None:
        return False

    endpoint_config = _validated_endpoint()
    manifest = config.mcpx_ttl_manifest
    ttl_root = config.mcpx_ttl_release_root
    state_dir = ttl_root or manifest or backend_dispatch.validate_state_dir(config.mcpx_state_dir)
    username = os.environ.get("COA_VS01_READER_USER", "")
    password = os.environ.get("COA_VS01_READER_PASSWORD", "")
    if manifest is None and ttl_root is None and (not username or not password):
        raise ValueError("set COA_VS01_READER_USER and COA_VS01_READER_PASSWORD for extension ontology discovery")
    sql_endpoint = validate_loopback_endpoint(config.mcpx_sql_endpoint)
    namespaces = _parse_namespaces(config.mcpx_sql_namespaces)

    validator, identity_provider_factory = build_http_identity(
        oidc_config=config.mcpx_oidc_config,
        trust_config=config.mcpx_trust_config,
        test_accounts=None,
        allowed_clients=frozenset({DEFAULT_MCP_ALLOWED_CLIENT}),
        check_oidc_clients=True,
        binding_dao_factory=lambda: _binding_dao(endpoint_config),
    )

    executor = ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS, thread_name_prefix="coa-mcpx")
    run_blocking = backend_dispatch.pooled_runner(executor, DEFAULT_REQUEST_TIMEOUT_S)
    authorize_kwargs: dict[str, Any] = {
        "validator": validator,
        "allowed_clients": frozenset({DEFAULT_MCP_ALLOWED_CLIENT}),
        "identity_provider_factory": identity_provider_factory,
        "service_factory": lambda: build_explicit_service(endpoint_config),
        "run_blocking": run_blocking,
    }
    backend_dispatch.selector().register_discovery_route(
        backend_dispatch.DiscoveryRoute(
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=VIEW_ONTOLOGY),
            read=backend_dispatch.ontology_reader(
                state_dir=state_dir,
                ttl=manifest is not None or ttl_root is not None,
                ttl_root=ttl_root,
                username=username,
                password=password,
                run_blocking=run_blocking,
            ),
        )
    )
    backend_dispatch.selector().register_query_route(
        backend_dispatch.QueryRoute(
            match_strategy=SQL_STRATEGY,
            namespaces=namespaces,
            constraints=backend_dispatch.QueryConstraints(mode="standard", tier_override=2, require_execution=True),
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=QUERY_ACTION),
            client_factory=query_client_factory
            if query_client_factory is not None
            else (lambda: LocalServeClient(endpoint=sql_endpoint, timeout_s=DEFAULT_QUERY_TIMEOUT_S)),
        )
    )
    _STATE = executor
    _TTL_ROOT = ttl_root
    logger.info(
        "backend_extension_installed",
        sql_endpoint=sql_endpoint,
        namespaces=len(namespaces),
        state_dir=str(state_dir),
    )
    return True


OPS_VERIFY_PATH = "/ops/deploy-verify"

_TTL_ROOT: Path | None = None


def register_deploy_verify(mcp: Any) -> bool:
    """Expose the reader-confirm endpoint when this assembly serves ACTIVE releases.

    The deployment's readers step POSTs the trusted deployment identity here;
    the handler resolves the candidate from the shared release root itself and
    answers its digest. Registered on the SDK's custom-route list, which rides
    the streamable HTTP app without authentication — the process binds loopback
    only and the endpoint reveals a digest of a file the caller just wrote.
    """
    global _TTL_ROOT
    if _STATE is None or _TTL_ROOT is None:
        return False
    root = _TTL_ROOT

    async def deploy_verify(request: Any) -> Any:
        from starlette.concurrency import run_in_threadpool
        from starlette.responses import JSONResponse

        try:
            body = await request.json()
            digest = await run_in_threadpool(
                verify_deployment, body["namespaceId"], body["deploymentId"], release_root=root
            )
        except KeyError:
            return JSONResponse({"ok": False, "error": "namespaceId and deploymentId are required"}, status_code=400)
        except ValueError as error:
            return JSONResponse({"ok": False, "error": str(error)[:200]})
        except Exception:  # noqa: BLE001 - the step must fail, not crash the listener
            return JSONResponse({"ok": False, "error": "deploy verify failed"}, status_code=500)
        return JSONResponse({"ok": True, "digest": digest})

    mcp.custom_route(OPS_VERIFY_PATH, methods=["POST"])(deploy_verify)
    return True


def _validated_endpoint() -> EndpointConfig:
    """Read and validate the explicitly bound authorization endpoint configuration."""
    endpoint_config = from_process_env()
    errors = validate_endpoint(endpoint_config)
    if errors:
        raise ValueError("invalid dispatch extension authorization endpoint: " + ", ".join(errors))
    return endpoint_config


def _parse_namespaces(raw: str | None) -> frozenset[str]:
    """Parse the comma-separated SQL backend namespace scope; every entry must be a public UUID."""
    if raw is None or not raw.strip():
        raise ValueError("SCL_MCPX_SQL_NAMESPACES must list at least one namespace UUID")
    namespaces = []
    for item in raw.split(","):
        namespace = item.strip()
        try:
            validate_public_uuid(namespace)
        except ValueError:
            raise ValueError(f"SCL_MCPX_SQL_NAMESPACES contains an invalid namespace UUID: {item!r}") from None
        namespaces.append(namespace)
    return frozenset(namespaces)
