# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Optional local tool dispatch for the native MCP server (macOS VS02A mode).

When ``python -m coa_mcp`` is started with the ``SCL_LOCAL_*`` configuration,
the native server keeps its tool list and request contracts unchanged, but two
tools are dispatched to the local assembly instead of the AWS backends:
``describe_schema`` reads the active ontology deployment through the shared
local discovery, and an explicit Tier 2 ``nl_to_cypher`` ``query`` forwards to
the independently started loopback Serve entry with the caller's own bearer
token. Every other tool keeps the native identity check and backend call.

Every dispatched call re-runs the full local discipline inside the request:
verify the bearer against the trusted OIDC configuration, resolve the
``(issuer, sub)`` binding to the stable COA principal, re-check the verified
token's namespace restriction (it may only narrow), and ask Cedar for the
tool's action on the public namespace UUID — all before any discovery read or
forwarding. Failures are raised as the native handler's own exception types,
so the native ``except`` branches keep mapping them onto the same caller-safe
codes; the dispatch itself answers only the pure input-validation branch and
audits the success path with the request's correlation id.

Without ``SCL_LOCAL_*`` nothing here is constructed: :func:`install` returns
immediately, the module stays inert and the native server dispatches exactly
as before.
"""

from __future__ import annotations

import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import structlog
from coa_model_runtime.control import validate_public_uuid

from .audit import log_tool_invocation
from .auth.claims import CallerIdentity, ClaimsExtractionError
from .auth.grant_resolver import GrantResolutionError
from .clients.local_serve import LocalServeClient, validate_loopback_endpoint
from .config import MCPConfig
from .contracts import (
    DescribeSchemaToolResult,
    QueryToolResult,
    normalize_query,
    semantic_error_result,
    successful_result,
)
from .local_auth.endpoint import from_process_env
from .local_auth.endpoint import install as install_endpoint
from .local_auth.http_identity import build_http_identity
from .local_auth.identity import IdentityUnavailableError
from .local_auth.oidc_binding import BindingUnavailableError
from .local_auth.oidc_identity import IdentityDeniedError, OidcIdentityUnavailableError, RequestIdentity
from .local_auth.oidc_token import LocalOidcDependencyError, LocalOidcError
from .local_auth.runtime import build_service
from .local_auth.service import SERVICE_UNAVAILABLE, VIEW_ONTOLOGY
from .local_discovery import DISCOVERY_ERRORS, DiscoveryResult, resolve_schema, to_tool_result
from .tools.execution import RequestValidationError, execute_query

logger = structlog.get_logger(__name__)

# The local HTTP MCP accepts this client on its guarded route; the native
# local mode serves the same trusted assembly and therefore the same client.
DEFAULT_MCP_ALLOWED_CLIENT = "coa-local-mcp"
DEFAULT_MAX_WORKERS = 8
DEFAULT_REQUEST_TIMEOUT_S = 10.0
DEFAULT_QUERY_TIMEOUT_S = 120.0
# The native describe_schema tool documents the same page bound; matching it
# keeps one caller contract across surfaces.
DISCOVERY_LIMIT_MAX = 500
QUERY_ACTION = "query"

_STATE: LocalNativeDispatch | None = None


def enabled() -> bool:
    """Whether this process was started with the local assembly."""
    return _STATE is not None


def instance() -> LocalNativeDispatch | None:
    """The assembled local dispatch; ``None`` keeps the default native path."""
    return _STATE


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
    state_dir = _validate_state_dir(config.local_state_dir)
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

    _STATE = LocalNativeDispatch(
        validator=validator,
        identity_provider_factory=identity_provider_factory,
        service_factory=build_service,
        state_dir=state_dir,
        username=username,
        password=password,
        query_client=LocalServeClient(endpoint=endpoint, timeout_s=DEFAULT_QUERY_TIMEOUT_S),
        executor=ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS, thread_name_prefix="coa-local-native"),
        request_timeout_s=DEFAULT_REQUEST_TIMEOUT_S,
        allowed_clients=frozenset({DEFAULT_MCP_ALLOWED_CLIENT}),
    )
    logger.info("local_native_dispatch_installed", query_endpoint=endpoint, state_dir=str(state_dir))
    return True


class LocalNativeDispatch:
    """The assembled local dispatch; both tool methods run the request discipline."""

    def __init__(
        self,
        *,
        validator: Any,
        identity_provider_factory: Any,
        service_factory: Any,
        state_dir: Path,
        username: str,
        password: str,
        query_client: LocalServeClient,
        executor: ThreadPoolExecutor,
        request_timeout_s: float,
        allowed_clients: frozenset[str],
    ) -> None:
        """Bind every dependency at startup; nothing is resolved per request here."""
        self._validator = validator
        self._identity_provider_factory = identity_provider_factory
        self._service_factory = service_factory
        self._state_dir = state_dir
        self._username = username
        self._password = password
        self._query_client = query_client
        self._executor = executor
        self._request_timeout_s = request_timeout_s
        self._allowed_clients = allowed_clients

    # ── describe_schema ───────────────────────────────────────────────

    async def describe_schema(
        self,
        ctx: Any,
        namespace_id: str,
        max_results: int,
        include_properties: bool,
        class_filter: str | None,
    ) -> DescribeSchemaToolResult:
        """Dispatch the native ``describe_schema`` tool to the local assembly.

        A bad namespace UUID is answered directly from the tool's argument
        contract; everything after it runs the shared authorize-then-discover
        discipline on the bounded pool.
        """
        start = time.perf_counter()
        try:
            validate_public_uuid(namespace_id)
        except ValueError:
            return semantic_error_result("INVALID_REQUEST")

        identity = await self._run(lambda: self._authorize(ctx, VIEW_ONTOLOGY, namespace_id))
        discovery = await self._run(lambda: self._discover(namespace_id, max_results, include_properties, class_filter))
        log_tool_invocation(
            _caller_for(identity),
            "describe_schema",
            namespace_id,
            duration_ms=int((time.perf_counter() - start) * 1000),
        )
        return to_tool_result(discovery)

    # ── query ─────────────────────────────────────────────────────────

    async def query(
        self,
        ctx: Any,
        query: str,
        namespace_id: str,
        *,
        execute: bool | None,
        tier_override: int | None,
        mode: str | None,
        strategy: str | None,
        include_debug_info: bool,
        max_results: int,
        timeout_ms: int | None,
        allow_clarification: bool | None,
        request_id: str,
    ) -> QueryToolResult:
        """Dispatch the native ``query`` tool's explicit Cypher request to local Serve.

        The native handler calls this only for a pinned ``nl_to_cypher``
        request whose raw arguments and capability gate already passed, so the
        one admission path here is identity, restriction and Cedar ``query``
        — then the forward carries this request's bearer token and the
        handler's correlation id as the request id.
        """
        start = time.perf_counter()
        try:
            validate_public_uuid(namespace_id)
        except ValueError:
            # The native handler answers INVALID_REQUEST with its own
            # correlation id, keeping one error envelope per request.
            raise RequestValidationError("invalid_namespace_id") from None

        identity = await self._run(lambda: self._authorize(ctx, QUERY_ACTION, namespace_id))

        # The trusted profile carries the stable user id the binding resolved
        # and the public domain UUID (the same profile Serve rebuilds
        # server-side); nothing in it widens what the token already proves.
        profile = {"userId": identity.principal.user_id, "namespace": namespace_id}
        result = await execute_query(
            self._query_client,
            query,
            namespace_id,
            profile,
            _bearer_token(ctx),
            execute=execute,
            tier_override=tier_override,
            mode=mode,
            strategy=strategy,
            include_debug_info=include_debug_info,
            max_results=max_results,
            timeout_ms=timeout_ms,
            allow_clarification=allow_clarification,
            request_id=request_id,
        )
        log_tool_invocation(
            _caller_for(identity),
            "query",
            namespace_id,
            duration_ms=int((time.perf_counter() - start) * 1000),
            correlation_id=request_id,
            include_debug_info=include_debug_info,
        )
        return successful_result(normalize_query(result))

    # ── shared request discipline ─────────────────────────────────────

    def _authorize(self, ctx: Any, action: str, namespace_id: str) -> RequestIdentity:
        """The blocking pre-read discipline both dispatched tools share.

        Verifies the bearer, resolves the stable principal, applies the
        verified token's namespace restriction and decides the tool's Cedar
        action. Every failure is raised as the native handler's own exception
        type so its ``except`` branches keep the caller-safe codes; nothing
        reaches discovery or Serve before an allowed decision.
        """
        try:
            token = self._validator.validate(_authorization_header(ctx), allowed_clients=self._allowed_clients)
        except LocalOidcError as error:
            raise ClaimsExtractionError(f"token validation failed: {error}") from None
        except LocalOidcDependencyError:
            raise GrantResolutionError("503: local authentication dependency unavailable", status_code=503) from None

        try:
            identity = self._identity_provider_factory().resolve(token)
        except IdentityDeniedError as error:
            raise GrantResolutionError(f"403: {error}", status_code=403) from None
        except (BindingUnavailableError, IdentityUnavailableError, OidcIdentityUnavailableError):
            raise GrantResolutionError("503: local identity resolution failed", status_code=503) from None

        # The verified token's namespace restriction may only narrow; a hit
        # stops before any role query, exactly as discovery does.
        if not identity.allows_namespace(namespace_id):
            raise GrantResolutionError("403: namespace not permitted by the verified token", status_code=403)

        try:
            decision = self._service_factory().require(identity.principal, action, namespace_id)
        except Exception as error:
            logger.warning("local_authorization_unexpected", error_type=type(error).__name__)
            raise GrantResolutionError("503: local authorization failed", status_code=503) from None
        if not decision.allowed:
            if decision.code == SERVICE_UNAVAILABLE:
                raise GrantResolutionError("503: local authorization backend unavailable", status_code=503)
            raise GrantResolutionError("403: access denied", status_code=403)
        return identity

    def _discover(
        self, namespace_id: str, max_results: int, include_properties: bool, class_filter: str | None
    ) -> DiscoveryResult:
        """One discovery read of the active deployment; expected faults answer 503."""
        try:
            return resolve_schema(
                self._state_dir,
                namespace_id,
                limit=min(max_results, DISCOVERY_LIMIT_MAX),
                include_properties=include_properties,
                class_filter=class_filter,
                username=self._username,
                password=self._password,
            )
        except DISCOVERY_ERRORS as error:
            logger.warning("local_discovery_failed", namespace=namespace_id, error_type=type(error).__name__)
            raise GrantResolutionError("503: local discovery failed", status_code=503) from None

    async def _run(self, function: Any) -> Any:
        """Run one blocking step on the bounded pool under the request timeout.

        A timeout is a dependency failure (503), the same outcome the local
        HTTP guard answers; the thread itself keeps running detached.
        """
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(loop.run_in_executor(self._executor, function), self._request_timeout_s)
        except TimeoutError:
            raise GrantResolutionError("503: local request step timed out", status_code=503) from None


def _validate_state_dir(path: Path) -> Path:
    """The state directory must exist and be readable before listening."""
    if not path.is_dir():
        raise ValueError(f"state directory does not exist: {path}")
    if not os.access(path, os.R_OK):
        raise ValueError(f"state directory is not readable: {path}")
    return path


def _caller_for(identity: RequestIdentity) -> CallerIdentity:
    """The audit-only caller identity: no agent, no raw claims."""
    return CallerIdentity(user_id=identity.principal.user_id, agent_id=None, namespaces=[], roles=[], raw_claims={})


def _authorization_header(ctx: Any) -> str | None:
    """The raw Authorization header of the current request (``None`` when absent)."""
    try:
        request = ctx.request_context.request
    except (AttributeError, ValueError):
        return None
    if request is None or not hasattr(request, "headers"):
        return None
    return request.headers.get("authorization")


def _bearer_token(ctx: Any) -> str:
    """The raw bearer token of this request, read only at forward time.

    The forwarding call takes the credential straight from the guarded
    request, keeps it out of the authorization discipline, the audit and any
    cache, and hands it to exactly one outbound call.
    """
    header = _authorization_header(ctx) or ""
    if header.lower().startswith("bearer "):
        return header[7:]
    return ""
