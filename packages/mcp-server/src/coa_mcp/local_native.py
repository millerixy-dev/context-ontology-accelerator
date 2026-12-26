# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Optional local tool dispatch for the native MCP server (macOS VS02A mode).

When ``python -m coa_mcp`` is started with the ``SCL_LOCAL_*`` configuration,
the native server keeps its tool list and request contracts unchanged, but
``describe_schema`` and the explicit Tier 2 ``nl_to_cypher`` ``query`` are
dispatched through the generic backend selector to the local assembly: this
module only assembles and registers the two routes — discovery reads the
active ontology deployment through the shared local discovery, and the pinned
Cypher query forwards to the independently started loopback Serve entry with
the caller's own bearer token. Every other tool keeps the native identity
check and backend call.

The routes carry the shared request discipline from :mod:`.backend_dispatch`:
each dispatched call verifies the bearer against the trusted OIDC
configuration, resolves the ``(issuer, sub)`` binding to the stable COA
principal, re-checks the verified token's namespace restriction and asks Cedar
for the route's action on the public namespace UUID — all before any discovery
read or forwarding. Failures are raised as the native handler's own exception
types, so the native ``except`` branches keep mapping them onto the same
caller-safe codes.

Without ``SCL_LOCAL_*`` nothing here is registered: :func:`install` returns
immediately, the module stays inert and the native server dispatches exactly
as before.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import structlog
from coa_serve.tier2.cypher import capability as cypher_capability

from . import backend_dispatch
from .clients.local_serve import LocalServeClient, validate_loopback_endpoint
from .config import MCPConfig
from .local_auth.endpoint import from_process_env
from .local_auth.endpoint import install as install_endpoint
from .local_auth.http_identity import build_http_identity
from .local_auth.runtime import build_service
from .local_auth.service import VIEW_ONTOLOGY

logger = structlog.get_logger(__name__)

# The local HTTP MCP accepts this client on its guarded route; the native
# local mode serves the same trusted assembly and therefore the same client.
DEFAULT_MCP_ALLOWED_CLIENT = "coa-local-mcp"
DEFAULT_MAX_WORKERS = 8
DEFAULT_REQUEST_TIMEOUT_S = 10.0
DEFAULT_QUERY_TIMEOUT_S = 120.0
QUERY_ACTION = "query"

_STATE: ThreadPoolExecutor | None = None


def enabled() -> bool:
    """Whether this process was started with the local assembly."""
    return _STATE is not None


def install(config: MCPConfig) -> bool:
    """Assemble the local dispatch when the startup configuration enables it.

    Called before the server listens. Returns ``False`` on the default native
    path; raises on any invalid local configuration so the process stops
    instead of silently serving the AWS backends with local settings present.
    """
    global _STATE
    if _STATE is not None:
        raise RuntimeError("local native dispatch is already installed")
    if config.local_oidc_config is None or config.local_query_endpoint is None or config.local_state_dir is None:
        return False

    endpoint = validate_loopback_endpoint(config.local_query_endpoint)
    state_dir = backend_dispatch.validate_state_dir(config.local_state_dir)
    username = os.environ.get("COA_VS01_READER_USER", "")
    password = os.environ.get("COA_VS01_READER_PASSWORD", "")
    if not username or not password:
        raise ValueError("set COA_VS01_READER_USER and COA_VS01_READER_PASSWORD for local ontology discovery")

    # Controlled endpoint environment before any DAO or SDK construction: the
    # identity provider factory and the authorization service factory read the
    # installed, fail-fast configuration lazily per request.
    install_endpoint(from_process_env())
    validator, identity_provider_factory = build_http_identity(
        oidc_config=config.local_oidc_config,
        trust_config=config.local_trust_config,
        test_accounts=None,
        allowed_clients=frozenset({DEFAULT_MCP_ALLOWED_CLIENT}),
        check_oidc_clients=True,
    )

    executor = ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS, thread_name_prefix="coa-local-native")
    run_blocking = backend_dispatch.pooled_runner(executor, DEFAULT_REQUEST_TIMEOUT_S)
    authorize_kwargs: dict[str, Any] = {
        "validator": validator,
        "allowed_clients": frozenset({DEFAULT_MCP_ALLOWED_CLIENT}),
        "identity_provider_factory": identity_provider_factory,
        "service_factory": build_service,
        "run_blocking": run_blocking,
    }
    backend_dispatch.selector().register_discovery_route(
        backend_dispatch.DiscoveryRoute(
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=VIEW_ONTOLOGY),
            read=backend_dispatch.ontology_reader(
                state_dir=state_dir, username=username, password=password, run_blocking=run_blocking
            ),
        )
    )
    backend_dispatch.selector().register_query_route(
        backend_dispatch.QueryRoute(
            match_strategy=cypher_capability.STRATEGY,
            authorize=backend_dispatch.request_authorizer(**authorize_kwargs, action=QUERY_ACTION),
            client_factory=lambda: LocalServeClient(endpoint=endpoint, timeout_s=DEFAULT_QUERY_TIMEOUT_S),
        )
    )
    _STATE = executor
    logger.info("local_native_dispatch_installed", query_endpoint=endpoint, state_dir=str(state_dir))
    return True
