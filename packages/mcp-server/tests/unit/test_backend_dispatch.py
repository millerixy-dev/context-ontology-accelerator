# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the generic backend selector and its shared assembly factories.

Registration conflicts must fail before listening, runtime resolution must
answer exactly one of default path, matched route or controlled refusal, and
a violated parameter constraint is never reinterpreted as a route miss.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from coa_mcp import backend_dispatch
from coa_mcp.auth.grant_resolver import GrantResolutionError
from coa_mcp.local_discovery import DiscoveryResult

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"


def stub_authorize() -> Any:
    async def authorize(ctx: Any, namespace_id: str) -> Any:
        raise AssertionError("authorize must not run in selector tests")

    return authorize


def make_query_route(
    strategy: str = "nl_to_sql",
    namespaces: frozenset[str] | None = None,
    constraints: backend_dispatch.QueryConstraints | None = None,
) -> backend_dispatch.QueryRoute:
    return backend_dispatch.QueryRoute(
        match_strategy=strategy,
        authorize=stub_authorize(),
        client_factory=lambda: object(),
        namespaces=namespaces,
        constraints=constraints or backend_dispatch.QueryConstraints(),
    )


def make_discovery_route(namespaces: frozenset[str] | None = None) -> backend_dispatch.DiscoveryRoute:
    async def read(
        namespace_id: str, max_results: int, include_properties: bool, class_filter: str | None
    ) -> DiscoveryResult:
        raise AssertionError("read must not run in selector tests")

    return backend_dispatch.DiscoveryRoute(authorize=stub_authorize(), read=read, namespaces=namespaces)


@pytest.fixture()
def reset_dispatch() -> Any:
    yield
    backend_dispatch.reset_selector()


@pytest.mark.unit
class TestQueryResolution:
    """The selector answers default, matched or refusal for one query request."""

    def test_no_strategy_takes_the_default_path(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route())
        selection = selector.resolve_query(
            strategy=None, namespace_id=RETAIL, execute=True, mode=None, tier_override=None
        )
        assert selection.route is None
        assert selection.refusal is None

    def test_unknown_strategy_takes_the_default_path(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(strategy="nl_to_sql"))
        selection = selector.resolve_query(
            strategy="nl_to_cypher", namespace_id=RETAIL, execute=True, mode=None, tier_override=None
        )
        assert selection.route is None
        assert selection.refusal is None

    def test_unique_match_returns_the_route(self, reset_dispatch: None) -> None:
        route = make_query_route()
        selector = backend_dispatch.selector()
        selector.register_query_route(route)
        selection = selector.resolve_query(
            strategy="nl_to_sql", namespace_id=RETAIL, execute=True, mode="standard", tier_override=2
        )
        assert selection.route is route
        assert selection.refusal is None

    def test_out_of_scope_namespace_takes_the_default_path(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(namespaces=frozenset({RETAIL})))
        selection = selector.resolve_query(
            strategy="nl_to_sql", namespace_id=LOGISTICS, execute=True, mode=None, tier_override=None
        )
        assert selection.route is None
        assert selection.refusal is None

    def test_disjoint_routes_never_ambiguate(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(namespaces=frozenset({RETAIL})))
        selector.register_query_route(make_query_route(namespaces=frozenset({LOGISTICS})))
        selection = selector.resolve_query(
            strategy="nl_to_sql", namespace_id=RETAIL, execute=True, mode=None, tier_override=None
        )
        assert selection.route is not None
        assert selection.refusal is None

    def test_constraint_violation_is_a_refusal_not_a_miss(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(
            make_query_route(
                constraints=backend_dispatch.QueryConstraints(mode="standard", tier_override=2, require_execution=True)
            )
        )
        selection = selector.resolve_query(
            strategy="nl_to_sql", namespace_id=RETAIL, execute=False, mode="standard", tier_override=2
        )
        assert selection.route is None
        assert selection.refusal is not None


@pytest.mark.unit
class TestQueryConstraints:
    """Registrant-provided constraints refuse conflicting parameters."""

    def test_execute_false_refused_when_execution_required(self) -> None:
        constraints = backend_dispatch.QueryConstraints(require_execution=True)
        assert constraints.violation(execute=False, mode=None, tier_override=None) is not None
        assert constraints.violation(execute=True, mode=None, tier_override=None) is None
        assert constraints.violation(execute=None, mode=None, tier_override=None) is None

    def test_mode_mismatch_refused(self) -> None:
        constraints = backend_dispatch.QueryConstraints(mode="standard")
        assert constraints.violation(execute=True, mode="deep-reasoning", tier_override=None) is not None
        assert constraints.violation(execute=True, mode=None, tier_override=None) is None
        assert constraints.violation(execute=True, mode="standard", tier_override=None) is None

    def test_tier_mismatch_refused(self) -> None:
        constraints = backend_dispatch.QueryConstraints(tier_override=2)
        assert constraints.violation(execute=True, mode=None, tier_override=3) is not None
        assert constraints.violation(execute=True, mode=None, tier_override=None) is None
        assert constraints.violation(execute=True, mode=None, tier_override=2) is None

    def test_empty_constraints_accept_everything(self) -> None:
        constraints = backend_dispatch.QueryConstraints()
        assert constraints.violation(execute=False, mode="deep-reasoning", tier_override=3) is None


@pytest.mark.unit
class TestDiscoveryResolution:
    """Discovery resolution follows the same default-match-refusal contract."""

    def test_no_routes_takes_the_default_path(self, reset_dispatch: None) -> None:
        selection = backend_dispatch.selector().resolve_discovery(namespace_id=RETAIL)
        assert selection.route is None
        assert selection.refusal is None

    def test_unique_match_returns_the_route(self, reset_dispatch: None) -> None:
        route = make_discovery_route()
        selector = backend_dispatch.selector()
        selector.register_discovery_route(route)
        selection = selector.resolve_discovery(namespace_id=RETAIL)
        assert selection.route is route
        assert selection.refusal is None

    def test_out_of_scope_namespace_takes_the_default_path(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_discovery_route(make_discovery_route(namespaces=frozenset({RETAIL})))
        selection = selector.resolve_discovery(namespace_id=LOGISTICS)
        assert selection.route is None
        assert selection.refusal is None


@pytest.mark.unit
class TestRegistrationConflicts:
    """Overlapping scopes are refused at registration, before the server listens."""

    def test_same_strategy_overlapping_scope_is_refused(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(strategy="nl_to_sql"))
        with pytest.raises(ValueError, match="overlaps"):
            selector.register_query_route(make_query_route(strategy="nl_to_sql", namespaces=frozenset({RETAIL})))

    def test_same_strategy_any_scope_is_refused(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(strategy="nl_to_sql", namespaces=frozenset({RETAIL})))
        with pytest.raises(ValueError, match="overlaps"):
            selector.register_query_route(make_query_route(strategy="nl_to_sql"))

    def test_different_strategies_may_coexist(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_query_route(make_query_route(strategy="nl_to_sql"))
        selector.register_query_route(make_query_route(strategy="nl_to_cypher"))
        assert len(selector.query_routes()) == 2

    def test_discovery_overlapping_scope_is_refused(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_discovery_route(make_discovery_route(namespaces=frozenset({RETAIL})))
        with pytest.raises(ValueError, match="overlaps"):
            selector.register_discovery_route(make_discovery_route())

    def test_discovery_disjoint_scopes_may_coexist(self, reset_dispatch: None) -> None:
        selector = backend_dispatch.selector()
        selector.register_discovery_route(make_discovery_route(namespaces=frozenset({RETAIL})))
        selector.register_discovery_route(make_discovery_route(namespaces=frozenset({LOGISTICS})))
        assert len(selector.discovery_routes()) == 2


@pytest.mark.unit
class TestPooledRunner:
    """The pooled runner bounds one blocking step and answers 503 on timeout."""

    async def test_returns_the_step_result(self) -> None:
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            run_blocking = backend_dispatch.pooled_runner(executor, 5.0)
            assert await run_blocking(lambda: 41 + 1) == 42
        finally:
            executor.shutdown(wait=False)

    async def test_timeout_is_a_dependency_failure(self) -> None:
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            run_blocking = backend_dispatch.pooled_runner(executor, 0.01)

            def slow() -> None:
                asyncio.run(asyncio.sleep(0.2))

            with pytest.raises(GrantResolutionError) as error:
                await run_blocking(slow)
            assert error.value.status_code == 503
        finally:
            executor.shutdown(wait=False)


@pytest.mark.unit
class TestStateDirValidation:
    """The state directory must exist and be readable before listening."""

    def test_missing_directory_is_refused(self, tmp_path: Any) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            backend_dispatch.validate_state_dir(tmp_path / "nope")

    def test_existing_directory_passes_through(self, tmp_path: Any) -> None:
        assert backend_dispatch.validate_state_dir(tmp_path) == tmp_path
