# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A2: local assembly of the effective model and the minimal versioned rules.

The assembly constructs the existing ModelReader and authorization provider
from operator config; every refusal here happens before any business read, so
each test also pins the executor call count at zero where a strategy runs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from coa_serve.exceptions import StrategyUnavailableError
from coa_serve.local_serve import (
    DeferredDependency,
    LocalAssemblyError,
    LocalQueryConfig,
    bound_executor_factory,
    build_model_reader,
    build_orchestrator,
    build_query_authorization,
    build_query_executor,
    load_local_query_config,
)
from coa_serve.models import InvokeRequest
from coa_serve.tier2.cypher import strategy as cypher_strategy_module
from coa_serve.tier2.cypher.authorization import QueryAccessDeniedError
from coa_serve.tier2.cypher.model_reader import ModelUnavailableError
from coa_serve.tier2.cypher.strategy import CypherStrategy
from coa_serve.tier2.cypher.termination import CypherTerminationError, TerminationReason
from coa_serve.tier2.strategy import StrategyContext, StrategyOption, StructuredQueryTier
from coa_serve.trace import TraceCollector

from .vs02_fixtures import (
    DOMAIN,
    GENERATION,
    NAMESPACE_ID,
    RELEASE,
    SOURCE,
    bind,
    build_state,
    graph_target,
    probe_transport,
    read_only_proof,
)

RETAIL_UUID = NAMESPACE_ID


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server-side reader identity the online declaration probe requires."""
    monkeypatch.setenv("COA_VS01_READER_USER", "coa-reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "unit-test-reader")


def write_config(tmp_path: Path, state: dict[str, Any], **overrides: Any) -> Path:
    """Write one local query configuration file for the assembled state."""
    registry_path = tmp_path / "graph-registry.json"
    registry_path.write_text(json.dumps({"targets": [json.loads(graph_target().model_dump_json())]}), encoding="utf-8")
    grants_path = tmp_path / "query-grants.json"
    grants_path.write_text("[]", encoding="utf-8")
    payload: dict[str, Any] = {
        "stateDir": str(state["state"]),
        "querySources": {DOMAIN: SOURCE},
        "registryPath": str(registry_path),
        "grantsPath": str(grants_path),
    }
    payload.update(overrides)
    config_path = tmp_path / "local-query-config.json"
    config_path.write_text(json.dumps(payload), encoding="utf-8")
    return config_path


def minimal_grant(subject: str = "alice", **overrides: Any) -> dict[str, Any]:
    """The acceptance rule: O001 only, order_id and order_status only."""
    base: dict[str, Any] = {
        "subject": subject,
        "domain": DOMAIN,
        "graph_source": SOURCE,
        "rights": ["query"],
        "nodes": ["SalesOrder"],
        "filter_keys": ["order_id"],
        "readable_fields": ["order_id", "order_status"],
        "order_keys": ["O001"],
        "valid_from": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
        "valid_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "revision": 1,
    }
    base.update(overrides)
    return base


# ── 2.1 configuration loading and the effective model ────────────────────────


@pytest.fixture()
def assembled_state(tmp_path: Path):
    """Release B published, deployed and bound, with a local config file."""
    state = build_state(tmp_path)
    bind(state)
    return state, write_config(tmp_path, state)


@pytest.mark.unit
class TestConfigLoading:
    def test_valid_config_loads(self, assembled_state) -> None:
        _state, config_path = assembled_state
        config = load_local_query_config(config_path)
        assert config.query_sources == {DOMAIN: SOURCE}
        assert config.state_dir.exists()

    def test_missing_config_file_is_an_assembly_error(self, tmp_path: Path) -> None:
        with pytest.raises(LocalAssemblyError, match="unreadable"):
            load_local_query_config(tmp_path / "absent.json")

    def test_damaged_config_json_is_an_assembly_error(self, tmp_path: Path) -> None:
        path = tmp_path / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(LocalAssemblyError, match="unparsable"):
            load_local_query_config(path)

    def test_unknown_fields_are_refused(self, assembled_state) -> None:
        _state, config_path = assembled_state
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        payload["subject"] = "alice"  # identity never travels through config
        path = config_path.with_suffix(".injected.json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(LocalAssemblyError, match="invalid"):
            load_local_query_config(path)

    def test_missing_state_dir_is_refused_before_listening(self, tmp_path: Path) -> None:
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps(
                {
                    "stateDir": str(tmp_path / "nope"),
                    "querySources": {DOMAIN: SOURCE},
                    "registryPath": str(tmp_path / "r.json"),
                    "grantsPath": str(tmp_path / "g.json"),
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(LocalAssemblyError, match="not_a_directory"):
            load_local_query_config(path)


@pytest.mark.unit
class TestEffectiveModel:
    def test_uuid_resolves_to_retail_release_b_on_s2(self, assembled_state) -> None:
        state, config_path = assembled_state
        reader = build_model_reader(load_local_query_config(config_path), probe_transport=probe_transport())
        model = reader.read(RETAIL_UUID)
        assert model.domain == DOMAIN
        assert model.release == RELEASE
        assert model.graph_source == SOURCE
        assert model.generation == GENERATION
        # The unit fixture's reader account; the deployment sample configures
        # the independent query account (see deploy/macos/vs02a examples).
        assert model.target.username == "vs01_reader"

    def test_expired_binding_terminates_before_any_order_read(self, tmp_path: Path) -> None:
        state, config_path, report = assembled_state_local(tmp_path)
        reader = build_model_reader(load_local_query_config(config_path), probe_transport=probe_transport())
        # Re-activate against a different generation: the binding the request
        # resolved no longer matches the current deployment.
        bind(state, generation="other-generation", expected=report)
        with pytest.raises(ModelUnavailableError):
            reader.read(RETAIL_UUID)

    def test_wrong_generation_registry_terminates_before_any_order_read(self, assembled_state) -> None:
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        registry_path = tmp_registry(config.registry_path, generation="other-generation")
        replaced = LocalQueryConfig(
            state_dir=config.state_dir,
            query_sources=config.query_sources,
            registry_path=registry_path,
            grants_path=config.grants_path,
        )
        reader = build_model_reader(replaced, probe_transport=probe_transport())
        with pytest.raises(ModelUnavailableError):
            reader.read(RETAIL_UUID)

    def test_missing_online_declaration_terminates_before_any_order_read(self, assembled_state) -> None:
        state, config_path = assembled_state
        reader = build_model_reader(
            load_local_query_config(config_path),
            probe_transport=probe_transport(fail_iris=("https://example.org/sales#status",)),
        )
        with pytest.raises(ModelUnavailableError):
            reader.read(RETAIL_UUID)

    def test_unconfigured_source_terminates_before_any_order_read(self, assembled_state) -> None:
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        replaced = LocalQueryConfig(
            state_dir=config.state_dir,
            query_sources={},
            registry_path=config.registry_path,
            grants_path=config.grants_path,
        )
        reader = build_model_reader(replaced, probe_transport=probe_transport())
        with pytest.raises(ModelUnavailableError):
            reader.read(RETAIL_UUID)


def assembled_state_local(tmp_path: Path):
    state = build_state(tmp_path)
    report = bind(state)
    return state, write_config(tmp_path, state), report


def tmp_registry(source_path: Path, *, generation: str) -> Path:
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    payload["targets"][0]["generation"] = generation
    path = source_path.with_name("graph-registry-other.json")
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ── 2.2 versioned rule file and stable subject matching ──────────────────────


@pytest.mark.unit
class TestGrantsFileAssembly:
    def _config_with_grants(self, assembled_state, grants: list[dict[str, Any]]) -> LocalQueryConfig:
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        grants_path = config.grants_path
        grants_path.write_text(json.dumps(grants), encoding="utf-8")
        return config

    def test_valid_file_assembles_a_provider_that_grants_the_real_subject(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant()])
        provider = build_query_authorization(config)
        granted = provider.authorize(
            "alice",
            DOMAIN,
            SOURCE,
            SimpleNamespace(
                node="SalesOrder",
                filter_key="order_id",
                order_key="O001",
                projection=frozenset({"order_id", "order_status"}),
            ),
        )
        assert granted.revision == 1

    def test_rule_missing_for_this_subject_denies(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant(subject="bob")])
        provider = build_query_authorization(config)
        with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
            provider.authorize(
                "alice",
                DOMAIN,
                SOURCE,
                SimpleNamespace(
                    node="SalesOrder",
                    filter_key="order_id",
                    order_key="O001",
                    projection=frozenset({"order_id"}),
                ),
            )

    def test_future_rule_is_denied(self, assembled_state) -> None:
        now = datetime.now(UTC)
        config = self._config_with_grants(
            assembled_state,
            [
                minimal_grant(
                    valid_from=(now + timedelta(hours=1)).isoformat(),
                    valid_until=(now + timedelta(hours=2)).isoformat(),
                )
            ],
        )
        provider = build_query_authorization(config)
        with pytest.raises(QueryAccessDeniedError, match="rule_not_yet_valid"):
            provider.authorize(
                "alice",
                DOMAIN,
                SOURCE,
                SimpleNamespace(
                    node="SalesOrder",
                    filter_key="order_id",
                    order_key="O001",
                    projection=frozenset({"order_id"}),
                ),
            )

    def test_expired_latest_revision_is_denied(self, assembled_state) -> None:
        now = datetime.now(UTC)
        config = self._config_with_grants(
            assembled_state,
            [
                minimal_grant(revision=1),
                minimal_grant(
                    revision=2,
                    valid_from=(now - timedelta(hours=2)).isoformat(),
                    valid_until=(now - timedelta(hours=1)).isoformat(),
                ),
            ],
        )
        provider = build_query_authorization(config)
        with pytest.raises(QueryAccessDeniedError, match="rule_expired"):
            provider.authorize(
                "alice",
                DOMAIN,
                SOURCE,
                SimpleNamespace(
                    node="SalesOrder",
                    filter_key="order_id",
                    order_key="O001",
                    projection=frozenset({"order_id"}),
                ),
            )

    def test_damaged_rule_file_stops_startup(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant()])
        config.grants_path.write_text("{damaged", encoding="utf-8")
        with pytest.raises(LocalAssemblyError, match="grantsPath"):
            build_query_authorization(config)

    def test_rule_file_damaged_after_assembly_closes_the_path(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant()])
        provider = build_query_authorization(config)
        config.grants_path.write_text("{damaged", encoding="utf-8")
        with pytest.raises(ValueError):
            provider.authorize(
                "alice",
                DOMAIN,
                SOURCE,
                SimpleNamespace(
                    node="SalesOrder",
                    filter_key="order_id",
                    order_key="O001",
                    projection=frozenset({"order_id"}),
                ),
            )

    def test_fixed_test_subject_never_reaches_a_deployment_file(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant(subject="vs02-disposable-test-subject")])
        with pytest.raises(QueryAccessDeniedError, match="reserved_test_subject"):
            build_query_authorization(config)

    def test_subject_and_graph_source_must_both_match(self, assembled_state) -> None:
        config = self._config_with_grants(assembled_state, [minimal_grant(graph_source="other-source")])
        provider = build_query_authorization(config)
        with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
            provider.authorize(
                "alice",
                DOMAIN,
                SOURCE,
                SimpleNamespace(
                    node="SalesOrder",
                    filter_key="order_id",
                    order_key="O001",
                    projection=frozenset({"order_id"}),
                ),
            )

    def test_missing_grants_file_stops_startup(self, tmp_path: Path) -> None:
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps(
                {
                    "stateDir": str(tmp_path),
                    "querySources": {DOMAIN: SOURCE},
                    "registryPath": str(tmp_path / "r.json"),
                    "grantsPath": str(tmp_path / "absent-grants.json"),
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(LocalAssemblyError, match="grantsPath"):
            build_query_authorization(load_local_query_config(path))


# ── 2.3 the minimal authorization range, exercised through the strategy ──────


class _FakeBinder:
    """The delivered S2 lexicon terms, bound without a model."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def terms(self) -> dict[str, Any]:
        return {"订单": {"kind": "class"}, "金额": {"kind": "property"}, "状态": {"kind": "property"}}

    def bind_class(self, word: str) -> Any:
        return SimpleNamespace(label="SalesOrder")

    def bind_key(self, bound_class: Any) -> Any:
        return SimpleNamespace(field="order_id")

    def bind_field(self, word: str, *, bound_class: Any) -> Any:
        return SimpleNamespace(field={"金额": "order_amount", "状态": "order_status"}[word])


class _CountingExecutor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls = 0

    def execute(self, plan: Any, *, deadline: Any = None, ticket: Any = None) -> list[dict[str, Any]]:
        self.calls += 1
        return self.rows


@pytest.fixture()
def _binder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
    monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
    monkeypatch.setattr(cypher_strategy_module, "TermBinder", _FakeBinder)


def _strategy_with(assembled_state, grants: list[dict[str, Any]], executor: _CountingExecutor) -> StructuredQueryTier:
    state, config_path = assembled_state
    config = load_local_query_config(config_path)
    config.grants_path.write_text(json.dumps(grants), encoding="utf-8")
    strategy = CypherStrategy(
        model_reader=build_model_reader(config, probe_transport=probe_transport()),
        authorization=build_query_authorization(config),
        executor=executor,
        subject=lambda profile: profile.get("userId", ""),
        column_types={"order_id": str, "order_status": str, "order_amount": int},
    )
    return StructuredQueryTier(strategies=[strategy])


@pytest.mark.unit
class TestMinimalAuthorizationRange:
    @pytest.mark.asyncio
    async def test_status_only_query_is_granted_and_reads_one_row(self, assembled_state, _binder: None) -> None:
        executor = _CountingExecutor([{"order_id": "O001", "order_status": "PAID"}])
        tier = _strategy_with(assembled_state, [minimal_grant()], executor)
        context = StrategyContext(trace=TraceCollector(), profile={"userId": "alice"}, options={"maxResults": 10})

        result = await tier.resolve("订单 O001 的状态", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)

        assert result is not None
        assert result.rows == [{"order_id": "O001", "order_status": "PAID"}]
        assert result.columns == ["order_id", "order_status"]
        assert executor.calls == 1

    @pytest.mark.asyncio
    async def test_amount_question_is_denied_with_zero_reads(self, assembled_state, _binder: None) -> None:

        executor = _CountingExecutor([{"order_id": "O001", "order_amount": 10000}])
        tier = _strategy_with(assembled_state, [minimal_grant()], executor)
        context = StrategyContext(trace=TraceCollector(), profile={"userId": "alice"}, options={"maxResults": 10})

        with pytest.raises(CypherTerminationError) as caught:
            await tier.resolve("订单 O001 的金额", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)

        assert caught.value.reason == TerminationReason.QUERY_ACCESS_DENIED
        assert executor.calls == 0

    @pytest.mark.asyncio
    async def test_out_of_range_order_is_denied_with_zero_reads(self, assembled_state, _binder: None) -> None:

        executor = _CountingExecutor([{"order_id": "O003", "order_status": "CANCELLED"}])
        tier = _strategy_with(assembled_state, [minimal_grant()], executor)
        context = StrategyContext(trace=TraceCollector(), profile={"userId": "alice"}, options={"maxResults": 10})

        with pytest.raises(CypherTerminationError) as caught:
            await tier.resolve("订单 O003 的状态", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)

        assert caught.value.reason == TerminationReason.QUERY_ACCESS_DENIED
        assert executor.calls == 0

    @pytest.mark.asyncio
    async def test_replaced_grant_revision_opens_the_new_field_and_keeps_the_old_range_closed(
        self, assembled_state, _binder: None
    ) -> None:
        """Same build, replaced rule file: the new range applies on the next request."""

        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        config.grants_path.write_text(json.dumps([minimal_grant()]), encoding="utf-8")
        executor = _CountingExecutor([{"order_id": "O001", "order_amount": 10000}])
        strategy = CypherStrategy(
            model_reader=build_model_reader(config, probe_transport=probe_transport()),
            authorization=build_query_authorization(config),
            executor=executor,
            subject=lambda profile: profile.get("userId", ""),
            column_types={"order_id": str, "order_status": str, "order_amount": int},
        )
        tier = StructuredQueryTier(strategies=[strategy])
        context = StrategyContext(trace=TraceCollector(), profile={"userId": "alice"}, options={"maxResults": 10})

        with pytest.raises(CypherTerminationError) as caught:
            await tier.resolve("订单 O001 的金额", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)
        assert caught.value.reason == TerminationReason.QUERY_ACCESS_DENIED

        # The operator ships revision 2: amount readable, order range unchanged.
        config.grants_path.write_text(
            json.dumps([minimal_grant(revision=2, readable_fields=["order_id", "order_status", "order_amount"])]),
            encoding="utf-8",
        )
        result = await tier.resolve("订单 O001 的金额", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)
        assert result is not None
        assert result.rows[0]["order_amount"] == 10000
        assert executor.calls == 1

        # The order range never widens with the field range.
        with pytest.raises(CypherTerminationError) as caught:
            await tier.resolve("订单 O003 的状态", RETAIL_UUID, context, option=StrategyOption.NL_TO_CYPHER)
        assert caught.value.reason == TerminationReason.QUERY_ACCESS_DENIED


# ── 4.1 the local orchestrator and formal executor assembly ──────────────────


class _ZeroReader:
    """A model reader that fails the test the moment it is engaged."""

    def __init__(self) -> None:
        self.reads = 0

    def read(self, namespace: str, deadline: Any = None) -> Any:
        self.reads += 1
        raise AssertionError("model read on a refused request")


def _invoke_request(**overrides: Any) -> InvokeRequest:
    payload: dict[str, Any] = {
        "query": "订单 O001 的状态",
        "namespace": RETAIL_UUID,
        "profile": {"userId": "alice"},
        "options": {"strategy": "nl_to_cypher", "tierOverride": 2, "maxResults": 10},
        "requestId": "req-1",
    }
    payload.update(overrides)
    return InvokeRequest(**payload)


def _assembled_orchestrator(assembled_state, grants: list[dict[str, Any]], executor: _CountingExecutor):
    state, config_path = assembled_state
    config = load_local_query_config(config_path)
    config.grants_path.write_text(json.dumps(grants), encoding="utf-8")
    factory_calls: list[Any] = []

    def factory(model: Any) -> _CountingExecutor:
        factory_calls.append(model)
        return executor

    orchestrator = build_orchestrator(
        config,
        model_reader=build_model_reader(config, probe_transport=probe_transport()),
        authorization=build_query_authorization(config),
        executor_factory=factory,
        column_types={"order_id": str, "order_status": str, "order_amount": int},
    )
    return orchestrator, factory_calls


@pytest.mark.unit
class TestOrchestratorAssembly:
    @pytest.mark.asyncio
    async def test_explicit_dispatch_runs_the_single_strategy_without_deferred_tiers(
        self, assembled_state, _binder: None
    ) -> None:
        executor = _CountingExecutor([{"order_id": "O001", "order_status": "PAID"}])
        orchestrator, factory_calls = _assembled_orchestrator(assembled_state, [minimal_grant()], executor)

        response = await orchestrator.resolve(_invoke_request())

        assert response is not None
        assert response.result.tier == 2
        assert executor.calls == 1
        # The factory bound this request to exactly the verified snapshot.
        assert [model.domain for model in factory_calls] == [DOMAIN]
        assert [model.graph_source for model in factory_calls] == [SOURCE]
        # The explicit path never touched the deferred Tier 1 / Tier 3 deps.
        assert orchestrator._metric_resolver.touches == []  # noqa: SLF001
        assert orchestrator._knowledge_retriever.touches == []  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_unwired_execution_refuses_with_zero_reads(self, assembled_state, _binder: None) -> None:
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        config.grants_path.write_text(json.dumps([minimal_grant()]), encoding="utf-8")
        orchestrator = build_orchestrator(
            config,
            model_reader=build_model_reader(config, probe_transport=probe_transport()),
            authorization=build_query_authorization(config),
        )
        # The orchestrator boundary maps the strategy's controlled termination
        # (unwired execution = TARGET_UNAVAILABLE) onto the Serve error contract.
        with pytest.raises(StrategyUnavailableError):
            await orchestrator.resolve(_invoke_request())

    @pytest.mark.asyncio
    async def test_version_mismatch_refuses_before_any_model_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.3.0")
        reader = _ZeroReader()
        orchestrator = build_orchestrator(
            LocalQueryConfig(state_dir=Path("."), query_sources={}, registry_path=Path("."), grants_path=Path(".")),
            model_reader=reader,
            authorization=None,  # type: ignore[arg-type]
        )
        with pytest.raises(StrategyUnavailableError):
            await orchestrator.resolve(_invoke_request())
        assert reader.reads == 0

    @pytest.mark.asyncio
    async def test_disabled_extension_refuses_before_any_model_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "0")
        monkeypatch.delenv("COA_LPG_CYPHER_TARGET_VERSION", raising=False)
        reader = _ZeroReader()
        orchestrator = build_orchestrator(
            LocalQueryConfig(state_dir=Path("."), query_sources={}, registry_path=Path("."), grants_path=Path(".")),
            model_reader=reader,
            authorization=None,  # type: ignore[arg-type]
        )
        with pytest.raises(StrategyUnavailableError):
            await orchestrator.resolve(_invoke_request())
        assert reader.reads == 0

    def test_deferred_dependency_raises_and_records_every_touch(self) -> None:
        deferred = DeferredDependency("metric_resolver")
        with pytest.raises(RuntimeError, match="metric_resolver"):
            deferred.list_all("ns")
        assert deferred.touches == ["list_all"]

    def test_bound_executor_factory_freezes_the_model_snapshot(self, assembled_state) -> None:
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        reader = build_model_reader(config, probe_transport=probe_transport())
        model = reader.read(RETAIL_UUID)
        formal = object()  # the adapter only forwards; identity is what the test pins
        adapter = bound_executor_factory(formal)(model)
        assert adapter._executor is formal  # noqa: SLF001
        assert adapter.request.domain == DOMAIN
        assert adapter.request.graph_source == SOURCE
        assert adapter.request.expected.release == RELEASE
        assert adapter.request.expected.generation == GENERATION


@pytest.mark.unit
class TestQueryExecutorAssembly:
    def _config(self, assembled_state) -> LocalQueryConfig:
        _state, config_path = assembled_state
        return load_local_query_config(config_path)

    def _write_proof(self, tmp_path: Path, name: str) -> Path:
        path = tmp_path / name
        path.write_text(read_only_proof(graph_target()).model_dump_json(), encoding="utf-8")
        return path

    def test_missing_proof_paths_never_build_a_formal_executor(self, assembled_state) -> None:
        with pytest.raises(LocalAssemblyError, match="activationProofPath"):
            build_query_executor(self._config(assembled_state))

    def test_half_configured_proofs_are_refused(self, assembled_state, tmp_path: Path) -> None:
        config = self._config(assembled_state)
        replaced = LocalQueryConfig(
            state_dir=config.state_dir,
            query_sources=config.query_sources,
            registry_path=config.registry_path,
            grants_path=config.grants_path,
            activation_proof_path=self._write_proof(tmp_path, "activation-proof.json"),
            query_proof_path=None,
        )
        with pytest.raises(LocalAssemblyError, match="queryProofPath"):
            build_query_executor(replaced)

    def test_damaged_proof_file_is_refused(self, assembled_state, tmp_path: Path) -> None:
        config = self._config(assembled_state)
        damaged = tmp_path / "broken-proof.json"
        damaged.write_text("{not json", encoding="utf-8")
        replaced = LocalQueryConfig(
            state_dir=config.state_dir,
            query_sources=config.query_sources,
            registry_path=config.registry_path,
            grants_path=config.grants_path,
            activation_proof_path=damaged,
            query_proof_path=self._write_proof(tmp_path, "query-proof.json"),
        )
        with pytest.raises(LocalAssemblyError, match="activationProofPath"):
            build_query_executor(replaced)

    def test_valid_proofs_assemble_the_formal_executor_over_the_state_control_db(
        self, assembled_state, tmp_path: Path
    ) -> None:
        config = self._config(assembled_state)
        replaced = LocalQueryConfig(
            state_dir=config.state_dir,
            query_sources=config.query_sources,
            registry_path=config.registry_path,
            grants_path=config.grants_path,
            activation_proof_path=self._write_proof(tmp_path, "activation-proof.json"),
            query_proof_path=self._write_proof(tmp_path, "query-proof.json"),
        )
        executor = build_query_executor(replaced, credentials=lambda name: "secret")
        assert executor._control_db == config.state_dir / "control.sqlite3"  # noqa: SLF001
        assert executor._activation_proof.target.username == "vs01_reader"  # noqa: SLF001


# ── 4.4 the audited execution trail: success, domain denial, graph fault ─────


QUERY_ROLES = ("PUBLIC", "vs02_query")


def _audited_formal_executor(state, driver, audit: list[Any], *, driver_available: Any = None):
    """The formal executor behind a re-bound activation report, recording audits."""
    from coa_model_runtime import proof_digest
    from coa_model_runtime import resolve as resolve_binding
    from coa_serve.tier2.cypher.verified_executor import VerifiedNeo4jExecutor

    # The fixture already activated the test-sentinel report: replace it with
    # the formal one whose proof digest the executor gates on.
    current = resolve_binding(state["database"], DOMAIN, SOURCE)
    activation = read_only_proof(graph_target())
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    bind(state, proof_sha256=proof_digest(activation), expected=current.digest())
    return VerifiedNeo4jExecutor(
        control_db=state["database"],
        activation_proof=activation,
        query_proof=query,
        credentials=lambda name: "secret",
        driver_factory=lambda uri, auth, **kwargs: driver,
        driver_available=driver_available or (lambda: True),
        audit_sink=audit.append,
    )


@pytest.mark.unit
class TestAuditSampling:
    """4.4 spot check: one record per outcome, sanitized fields, no phantom reads."""

    def _orchestrator_with(
        self,
        assembled_state,
        grants: list[dict[str, Any]],
        formal: Any,
    ):
        state, config_path = assembled_state
        config = load_local_query_config(config_path)
        config.grants_path.write_text(json.dumps(grants), encoding="utf-8")
        return build_orchestrator(
            config,
            model_reader=build_model_reader(config, probe_transport=probe_transport()),
            authorization=build_query_authorization(config),
            executor_factory=bound_executor_factory(formal),
            column_types={"order_id": str, "order_status": str, "order_amount": int},
        )

    @pytest.mark.asyncio
    async def test_success_record_carries_request_stage_and_digests_only(self, assembled_state, _binder: None) -> None:
        from .vs02_fixtures import FakeDriver

        audit: list[Any] = []
        driver = FakeDriver(
            user="vs02_query", roles=QUERY_ROLES, business_rows=[{"order_id": "O001", "order_status": "PAID"}]
        )
        formal = _audited_formal_executor(assembled_state[0], driver, audit)
        orchestrator = self._orchestrator_with(assembled_state, [minimal_grant()], formal)

        response = await orchestrator.resolve(_invoke_request())
        assert response is not None
        assert len(audit) == 1
        record = audit[0].to_dict() if hasattr(audit[0], "to_dict") else json.loads(audit[0].to_json())
        assert record["request_id"] == "req-1"
        assert record["outcome"] == "executed"
        assert record["row_count"] == 1
        assert record["truncated"] is False
        # Sanitized by construction: digests and durations, never statements,
        # parameters, credentials or connection addresses.
        assert set(record) == {
            "request_id",
            "outcome",
            "engine",
            "model_digests",
            "authorization_digest",
            "statement_digest",
            "duration_ms",
            "row_count",
            "truncated",
            "stage",
            "reason",
            "replay_of",
        }
        assert "O001" not in record["statement_digest"]
        assert "secret" not in json.dumps(record)

    @pytest.mark.asyncio
    async def test_domain_denial_leaves_no_execution_record_at_all(self, assembled_state, _binder: None) -> None:
        """A refusal before execution must not invent a business read."""
        from coa_serve.exceptions import QueryAccessDeniedError

        from .vs02_fixtures import FakeDriver

        audit: list[Any] = []
        driver = FakeDriver(
            user="vs02_query", roles=QUERY_ROLES, business_rows=[{"order_id": "O001", "order_amount": 10000}]
        )
        formal = _audited_formal_executor(assembled_state[0], driver, audit)
        orchestrator = self._orchestrator_with(assembled_state, [minimal_grant()], formal)

        with pytest.raises(QueryAccessDeniedError):
            await orchestrator.resolve(_invoke_request(query="订单 O001 的金额"))
        # No executor record exists: nothing was read, nothing is fabricated.
        assert audit == []
        assert driver.calls == []

    @pytest.mark.asyncio
    async def test_graph_source_fault_is_refused_with_stage_and_reason(self, assembled_state, _binder: None) -> None:
        from .vs02_fixtures import FakeDriver

        audit: list[Any] = []
        driver = FakeDriver(
            user="vs02_query", roles=QUERY_ROLES, business_rows=[{"order_id": "O001", "order_status": "PAID"}]
        )
        formal = _audited_formal_executor(assembled_state[0], driver, audit, driver_available=lambda: False)
        orchestrator = self._orchestrator_with(assembled_state, [minimal_grant()], formal)

        from coa_serve.exceptions import StrategyUnavailableError

        with pytest.raises(StrategyUnavailableError):
            await orchestrator.resolve(_invoke_request())
        assert len(audit) == 1
        record = json.loads(audit[0].to_json())
        assert record["request_id"] == "req-1"
        assert record["outcome"] == "refused"
        assert record["stage"] == "read"
        assert record["reason"] == "executor.driver_unavailable"
        assert record["row_count"] is None  # nothing was delivered
        assert driver.calls == []  # the sealed read never started
