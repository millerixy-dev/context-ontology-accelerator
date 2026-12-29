# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Generic backend dispatch for the native MCP server (the extension point).

Assemblies register read-only routes here once at startup; the native handlers
ask the selector for a match and otherwise keep their default path unchanged.
A route states its match scope (an explicit strategy plus an optional
namespace restriction), parameter constraints, the per-request identity
dependency and the backend client factory. Routes only select dependencies —
they never execute a query or build a tool result: native validation,
capability gates, error mapping and result conversion stay in the handlers.

The selection order follows the change design (D1): a request the native gates
refuse never reaches the selector; a uniquely matching route is checked against
its constraints and then runs its own verify-bind-restrict-Cedar admission;
the default client is only used after the native path is confirmed.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from .auth.claims import CallerIdentity, ClaimsExtractionError
from .auth.grant_resolver import GrantResolutionError
from .local_auth.identity import IdentityUnavailableError
from .local_auth.oidc_binding import BindingUnavailableError
from .local_auth.oidc_identity import IdentityDeniedError, OidcIdentityUnavailableError, RequestIdentity
from .local_auth.oidc_token import LocalOidcDependencyError, LocalOidcError
from .local_auth.service import SERVICE_UNAVAILABLE
from .local_discovery import DISCOVERY_ERRORS, DiscoveryResult, resolve_schema

logger = structlog.get_logger(__name__)

# The native describe_schema tool documents the same page bound; matching it
# keeps one caller contract across surfaces.
DISCOVERY_LIMIT_MAX = 500

AuthorizeCall = Callable[[Any, str], Awaitable[RequestIdentity]]
DiscoveryRead = Callable[[str, int, bool, str | None], Awaitable[DiscoveryResult]]


@dataclass(frozen=True)
class QueryConstraints:
    """Parameter constraints a query route imposes on a matched request.

    Constraints are provided by the registrant at startup, never inferred from
    the request: a violated constraint is a controlled refusal and must not be
    interpreted as a route miss.
    """

    mode: str | None = None
    tier_override: int | None = None
    require_execution: bool = False

    def violation(self, *, execute: bool | None, mode: str | None, tier_override: int | None) -> str | None:
        """The caller-safe refusal reason for this request, or ``None`` when it may pass."""
        if self.require_execution and execute is False:
            return "execute=false is not supported by the selected backend"
        if self.mode is not None and mode is not None and mode != self.mode:
            return "mode is not supported by the selected backend"
        if self.tier_override is not None and tier_override is not None and tier_override != self.tier_override:
            return "tierOverride is not supported by the selected backend"
        return None


@dataclass(frozen=True)
class QueryRoute:
    """One explicit backend for a pinned ``query`` request."""

    match_strategy: str
    authorize: AuthorizeCall
    client_factory: Callable[[], Any]
    namespaces: frozenset[str] | None = None
    constraints: QueryConstraints = field(default_factory=QueryConstraints)


@dataclass(frozen=True)
class DiscoveryRoute:
    """One explicit backend for a ``describe_schema`` request."""

    authorize: AuthorizeCall
    read: DiscoveryRead
    namespaces: frozenset[str] | None = None


@dataclass(frozen=True)
class QuerySelection:
    """The resolver's answer for one query request: default path, match or refusal."""

    route: QueryRoute | None = None
    refusal: str | None = None


@dataclass(frozen=True)
class DiscoverySelection:
    """The resolver's answer for one discovery request: default path, match or refusal."""

    route: DiscoveryRoute | None = None
    refusal: str | None = None


class BackendSelector:
    """Startup-registered read-only routes; handlers resolve matches per request.

    Overlapping scopes are refused at registration so a conflicting assembly
    stops the process before it listens. Runtime ambiguity between registered
    routes is a controlled refusal — it never falls back to another backend.
    """

    def __init__(self) -> None:
        """Start with no routes: every backend must be registered at startup."""
        self._query_routes: list[QueryRoute] = []
        self._discovery_routes: list[DiscoveryRoute] = []

    def register_query_route(self, route: QueryRoute) -> None:
        """Register one query backend; overlapping scopes raise before listening."""
        for existing in self._query_routes:
            if existing.match_strategy == route.match_strategy and _overlaps(existing.namespaces, route.namespaces):
                raise ValueError(
                    f"query route for strategy {route.match_strategy!r} overlaps an already registered route"
                )
        self._query_routes.append(route)

    def register_discovery_route(self, route: DiscoveryRoute) -> None:
        """Register one discovery backend; overlapping scopes raise before listening."""
        for existing in self._discovery_routes:
            if _overlaps(existing.namespaces, route.namespaces):
                raise ValueError("discovery route overlaps an already registered route")
        self._discovery_routes.append(route)

    def query_routes(self) -> tuple[QueryRoute, ...]:
        """The registered query routes, in registration order (startup introspection)."""
        return tuple(self._query_routes)

    def discovery_routes(self) -> tuple[DiscoveryRoute, ...]:
        """The registered discovery routes, in registration order (startup introspection)."""
        return tuple(self._discovery_routes)

    def resolve_query(
        self,
        *,
        strategy: str | None,
        namespace_id: str,
        execute: bool | None,
        mode: str | None,
        tier_override: int | None,
    ) -> QuerySelection:
        """Select the query dependencies for one validated request.

        A request without an explicit strategy never matches an extension
        route; neither does a strategy no route registered. One candidate runs
        its constraints first — a violated constraint is a refusal, not a miss.
        """
        if strategy is None:
            return QuerySelection()
        candidates = [
            route
            for route in self._query_routes
            if route.match_strategy == strategy and _matches(route.namespaces, namespace_id)
        ]
        if not candidates:
            return QuerySelection()
        if len(candidates) > 1:
            logger.warning("query_route_ambiguous", strategy=strategy, namespace=namespace_id)
            return QuerySelection(refusal="the request matches more than one backend route")
        route = candidates[0]
        violation = route.constraints.violation(execute=execute, mode=mode, tier_override=tier_override)
        if violation is not None:
            logger.info("query_route_constraint_violation", strategy=strategy, namespace=namespace_id)
            return QuerySelection(refusal=violation)
        return QuerySelection(route=route)

    def resolve_discovery(self, *, namespace_id: str) -> DiscoverySelection:
        """Select the discovery dependencies for one validated request."""
        candidates = [route for route in self._discovery_routes if _matches(route.namespaces, namespace_id)]
        if not candidates:
            return DiscoverySelection()
        if len(candidates) > 1:
            logger.warning("discovery_route_ambiguous", namespace=namespace_id)
            return DiscoverySelection(refusal="the request matches more than one backend route")
        return DiscoverySelection(route=candidates[0])


_SELECTOR: BackendSelector | None = None


def selector() -> BackendSelector:
    """The process selector assemblies register routes into."""
    global _SELECTOR
    if _SELECTOR is None:
        _SELECTOR = BackendSelector()
    return _SELECTOR


def reset_selector() -> None:
    """Drop every registered route; used by tests between assemblies."""
    global _SELECTOR
    _SELECTOR = None


def pooled_runner(executor: ThreadPoolExecutor, timeout_s: float) -> Callable[[Callable[[], Any]], Awaitable[Any]]:
    """Run one blocking request step on a bounded pool under a wall-clock timeout.

    A timeout is a dependency failure (503), the same outcome the local HTTP
    guard answers; the thread itself keeps running detached.
    """

    async def run_blocking(function: Callable[[], Any]) -> Any:
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(loop.run_in_executor(executor, function), timeout_s)
        except TimeoutError:
            raise GrantResolutionError("503: local request step timed out", status_code=503) from None

    return run_blocking


def request_authorizer(
    *,
    validator: Any,
    allowed_clients: frozenset[str],
    identity_provider_factory: Any,
    service_factory: Any,
    run_blocking: Callable[[Callable[[], Any]], Awaitable[Any]],
    action: str,
) -> AuthorizeCall:
    """Bind one route's per-request admission discipline to a Cedar action.

    Verifies the bearer against the trusted OIDC configuration, resolves the
    stable principal, applies the verified token's namespace restriction and
    decides the route's action on the public namespace UUID. Every failure is
    raised as the native handler's own exception type, so its ``except``
    branches keep the caller-safe codes; nothing downstream runs before an
    allowed decision. The identity and authorization stacks are the assembly's
    own — one credential source per route, never shared with another route.
    """

    def _authorize(ctx: Any, namespace_id: str) -> RequestIdentity:
        try:
            token = validator.validate(_authorization_header(ctx), allowed_clients=allowed_clients)
        except LocalOidcError as error:
            raise ClaimsExtractionError(f"token validation failed: {error}") from None
        except LocalOidcDependencyError:
            raise GrantResolutionError("503: local authentication dependency unavailable", status_code=503) from None

        try:
            identity = identity_provider_factory().resolve(token)
        except IdentityDeniedError as error:
            raise GrantResolutionError(f"403: {error}", status_code=403) from None
        except (BindingUnavailableError, IdentityUnavailableError, OidcIdentityUnavailableError):
            raise GrantResolutionError("503: local identity resolution failed", status_code=503) from None

        # The verified token's namespace restriction may only narrow; a hit
        # stops before any role query, exactly as discovery does.
        if not identity.allows_namespace(namespace_id):
            raise GrantResolutionError("403: namespace not permitted by the verified token", status_code=403)

        try:
            decision = service_factory().require(identity.principal, action, namespace_id)
        except Exception as error:
            logger.warning("backend_authorization_unexpected", error_type=type(error).__name__)
            raise GrantResolutionError("503: local authorization failed", status_code=503) from None
        if not decision.allowed:
            if decision.code == SERVICE_UNAVAILABLE:
                raise GrantResolutionError("503: local authorization backend unavailable", status_code=503)
            raise GrantResolutionError("403: access denied", status_code=403)
        return identity

    async def authorize(ctx: Any, namespace_id: str) -> RequestIdentity:
        return await run_blocking(lambda: _authorize(ctx, namespace_id))

    return authorize


def ontology_reader(
    *,
    state_dir: Any,
    ttl: bool = False,
    ttl_root: Path | None = None,
    username: str,
    password: str,
    run_blocking: Callable[[Callable[[], Any]], Awaitable[Any]],
) -> DiscoveryRead:
    """Bind the shared active-deployment read as one route's discovery dependency.

    The blocking read runs on the assembly's pool; expected control and graph
    faults answer a caller-safe 503. The page bound matches the native tool's
    documented maximum so one caller contract holds across surfaces. With
    ``ttl_root`` the read resolves the engine's ACTIVE row per request.
    """

    async def read(
        namespace_id: str, max_results: int, include_properties: bool, class_filter: str | None
    ) -> DiscoveryResult:
        def _read() -> DiscoveryResult:
            try:
                return resolve_schema(
                    state_dir,
                    namespace_id,
                    ttl=ttl,
                    ttl_root=ttl_root,
                    limit=min(max_results, DISCOVERY_LIMIT_MAX),
                    include_properties=include_properties,
                    class_filter=class_filter,
                    username=username,
                    password=password,
                )
            except DISCOVERY_ERRORS as error:
                logger.warning("backend_discovery_failed", namespace=namespace_id, error_type=type(error).__name__)
                raise GrantResolutionError("503: local discovery failed", status_code=503) from None

        return await run_blocking(_read)

    return read


def audit_caller(identity: RequestIdentity) -> CallerIdentity:
    """The audit-only caller identity: no agent, no raw claims."""
    return CallerIdentity(user_id=identity.principal.user_id, agent_id=None, namespaces=[], roles=[], raw_claims={})


def validate_state_dir(path: Any) -> Any:
    """The state directory must exist and be readable before listening."""
    state_path = Path(path)
    if not state_path.is_dir():
        raise ValueError(f"state directory does not exist: {state_path}")
    if not os.access(state_path, os.R_OK):
        raise ValueError(f"state directory is not readable: {state_path}")
    return state_path


def _authorization_header(ctx: Any) -> str | None:
    """The raw Authorization header of the current request (``None`` when absent)."""
    try:
        request = ctx.request_context.request
    except (AttributeError, ValueError):
        return None
    if request is None or not hasattr(request, "headers"):
        return None
    return request.headers.get("authorization")


def _matches(namespaces: frozenset[str] | None, namespace_id: str) -> bool:
    """Whether a route's namespace scope covers this request."""
    return namespaces is None or namespace_id in namespaces


def _overlaps(left: frozenset[str] | None, right: frozenset[str] | None) -> bool:
    """Whether two scopes can both claim one request."""
    if left is None or right is None:
        return True
    return bool(left & right)
