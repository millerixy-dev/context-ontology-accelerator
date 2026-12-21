# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Group 6: the explicit Cypher strategy must be a terminal Tier 2 path."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from coa_serve.exceptions import QueryIncompleteError
from coa_serve.tier2 import strategy as strategy_module
from coa_serve.tier2.cypher import strategy as cypher_strategy_module
from coa_serve.tier2.cypher.strategy import CypherStrategy
from coa_serve.tier2.cypher.termination import CypherTerminationError, TerminationReason
from coa_serve.tier2.strategy import StrategyContext, StrategyOption, StructuredQueryTier
from coa_serve.trace import TraceCollector


class _FakeReader:
    def read(self, namespace_uuid, *, deadline=None):
        return SimpleNamespace(
            domain="retail",
            graph_source="s2",
            release="B",
            generation="g1",
        )


class _FakeAuthorization:
    def decide(self, subject, domain, graph_source, request):
        from coa_serve.tier2.cypher.authorization import QueryDecision

        return QueryDecision(
            subject=subject or "test-subject",
            domain=domain,
            graph_source=graph_source,
            revision=1,
            rule_digest="rule-1",
            grant_rule=SimpleNamespace(readable_fields=frozenset({"order_id", "order_amount", "order_status"})),
        )

    def authorize(self, subject, domain, graph_source, request):
        decision = self.decide(subject, domain, graph_source, request)
        decision.require_readable(request.projection)
        return decision.granted


class _FakeExecutor:
    def __init__(self, rows=None, error=None):
        self.rows = rows if rows is not None else [{"order_id": "O001", "order_amount": 10000}]
        self.error = error
        self.calls = 0
        self.tickets = []
        self.deadlines = []

    def execute(self, plan, *, deadline=None, ticket=None):
        self.calls += 1
        self.deadlines.append(deadline)
        self.tickets.append(ticket)
        if self.error is not None:
            raise self.error
        return self.rows


class _FakeBinder:
    """A controlled vocabulary that the planner can bind without a model."""

    def __init__(self, model):
        self._model = model

    def terms(self):
        return {
            "订单": {"kind": "class"},
            "金额": {"kind": "property"},
            "状态": {"kind": "property"},
        }

    def bind_class(self, word):
        return SimpleNamespace(label="SalesOrder")

    def bind_key(self, bound_class):
        return SimpleNamespace(field="order_id")

    def bind_field(self, word, *, bound_class):
        return SimpleNamespace(field={"金额": "order_amount", "状态": "order_status"}[word])


@pytest.fixture(autouse=True)
def _cypher_enabled(monkeypatch):
    monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", "1")
    monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
    monkeypatch.setattr(cypher_strategy_module, "TermBinder", _FakeBinder)


def _strategy(executor):
    return CypherStrategy(
        model_reader=_FakeReader(),
        authorization=_FakeAuthorization(),
        executor=executor,
        subject=lambda profile: "test-subject",
    )


@pytest.mark.asyncio
async def test_pinned_cypher_returns_integer_cents_and_metadata():
    executor = _FakeExecutor()
    tier = StructuredQueryTier(strategies=[_strategy(executor)])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={"maxResults": 10})

    result = await tier.resolve("订单 O001 的金额", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert result is not None
    assert result.strategy_name == StrategyOption.NL_TO_CYPHER
    assert result.rows[0]["order_amount"] == 10000
    assert result.columns == ["order_id", "order_amount"]
    assert result.row_count == 1
    assert result.truncated is False
    assert executor.calls == 1
    steps = [step.step for step in context.trace.steps]
    assert "t2.cypher.execute" in steps
    assert "t2.cypher.validate" in steps


@pytest.mark.asyncio
async def test_empty_answer_is_not_degraded_by_confidence_floor():
    tier = StructuredQueryTier(strategies=[_strategy(_FakeExecutor(rows=[]))])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={})

    result = await tier.resolve("订单 O999 的金额", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert result is not None
    assert result.empty_answer is True
    assert result.confidence >= strategy_module.EMPTY_RESULT_CONFIDENCE_FLOOR


@pytest.mark.asyncio
async def test_termination_does_not_fall_through_to_another_strategy():
    class _NeverCalled:
        name = StrategyOption.NL_TO_SQL.value
        supported_backends = frozenset()

        async def resolve(self, query, namespace, context):
            pytest.fail("a Cypher termination must never fall through to another strategy")

    executor = _FakeExecutor(error=QueryIncompleteError("incomplete.duplicate_key"))
    tier = StructuredQueryTier(strategies=[_NeverCalled(), _strategy(executor)])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={})

    with pytest.raises(CypherTerminationError) as caught:
        await tier.resolve("订单 O001 的金额", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert caught.value.reason == TerminationReason.QUERY_INCOMPLETE
    assert caught.value.stage == "execute"
    steps = [step.step for step in context.trace.steps]
    assert "t2.cypher.failed" in steps
    assert "t2.vkg.execute" not in steps
    assert "t2.sql.execute" not in steps


@pytest.mark.asyncio
async def test_implicit_order_key_denies_the_whole_read_before_execution():
    """A readable status but an unreadable order key refuses the compiled columns whole."""
    from coa_serve.tier2.cypher.authorization import TEST_SUBJECT, TrustedQueryAuthorizationProvider, test_grant

    provider = TrustedQueryAuthorizationProvider(
        rules=lambda: (
            test_grant(graph_source="s2", readable_fields=frozenset({"order_status"}), order_keys=frozenset({"O001"})),
        )
    )
    executor = _FakeExecutor(rows=[{"order_id": "O001", "order_status": "PAID"}])
    strategy = CypherStrategy(
        model_reader=_FakeReader(),
        authorization=provider,
        executor=executor,
        subject=lambda profile: TEST_SUBJECT,
    )
    tier = StructuredQueryTier(strategies=[strategy])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={})

    with pytest.raises(CypherTerminationError) as caught:
        await tier.resolve("订单 O001 的状态", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert caught.value.reason == TerminationReason.QUERY_ACCESS_DENIED
    assert caught.value.stage == "compile"
    assert executor.calls == 0  # the read never happened


@pytest.mark.asyncio
async def test_restored_order_key_reading_returns_two_columns():
    from coa_serve.tier2.cypher.authorization import TEST_SUBJECT, TrustedQueryAuthorizationProvider, test_grant

    provider = TrustedQueryAuthorizationProvider(
        rules=lambda: (
            test_grant(
                graph_source="s2",
                readable_fields=frozenset({"order_id", "order_status"}),
                order_keys=frozenset({"O001"}),
            ),
        )
    )
    executor = _FakeExecutor(rows=[{"order_id": "O001", "order_status": "PAID"}])
    strategy = CypherStrategy(
        model_reader=_FakeReader(),
        authorization=provider,
        executor=executor,
        subject=lambda profile: TEST_SUBJECT,
    )
    tier = StructuredQueryTier(strategies=[strategy])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={"maxResults": 10})

    result = await tier.resolve("订单 O001 的状态", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert result is not None
    assert result.columns == ["order_id", "order_status"]
    assert result.rows[0] == {"order_id": "O001", "order_status": "PAID"}
    assert executor.calls == 1


@pytest.mark.asyncio
async def test_request_ticket_and_absolute_deadline_reach_the_executor():
    """The strategy hands the executor a correlation ticket and a monotonic instant."""
    import time as time_module

    from coa_serve.tier2.cypher.authorization import TEST_SUBJECT

    executor = _FakeExecutor(rows=[{"order_id": "O001", "order_status": "PAID"}])
    strategy = CypherStrategy(
        model_reader=_FakeReader(),
        authorization=_FakeAuthorization(),
        executor=executor,
        subject=lambda profile: TEST_SUBJECT,
    )
    tier = StructuredQueryTier(strategies=[strategy])
    context = StrategyContext(
        trace=TraceCollector(),
        profile={},
        options={},
        request_id="req-42",
        deadline=SimpleNamespace(remaining_s=lambda: 5.0),
    )

    result = await tier.resolve("订单 O001 的状态", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert result is not None
    ticket = executor.tickets[-1]
    assert ticket.request_id == "req-42"
    assert ticket.subject_digest == "rule-1"
    deadline = executor.deadlines[-1]
    # The remaining budget became an absolute instant on this clock, not a
    # remaining-seconds value that would compare as a past deadline.
    assert deadline is not None and deadline > time_module.monotonic()


@pytest.mark.asyncio
async def test_executor_factory_binds_the_model_per_request():
    """With a factory, execution runs on a per-request executor built from the model."""
    from coa_serve.tier2.cypher.authorization import TEST_SUBJECT

    seen_models: list[str] = []
    bound_reads: list[dict] = []

    class _BoundExecutor:
        def execute(self, plan, *, deadline=None, ticket=None):
            bound_reads.append({"plan": plan, "deadline": deadline, "ticket": ticket})
            return [{"order_id": "O001", "order_status": "PAID"}]

    def factory(model):
        seen_models.append(model.generation)
        return _BoundExecutor()

    fixed = _FakeExecutor(rows=[{"order_id": "O001", "order_status": "PAID"}])
    strategy = CypherStrategy(
        model_reader=_FakeReader(),
        authorization=_FakeAuthorization(),
        executor=fixed,
        executor_factory=factory,
        subject=lambda profile: TEST_SUBJECT,
    )
    tier = StructuredQueryTier(strategies=[strategy])
    context = StrategyContext(trace=TraceCollector(), profile={}, options={}, request_id="req-7")

    result = await tier.resolve("订单 O001 的状态", "retail", context, option=StrategyOption.NL_TO_CYPHER)

    assert result is not None
    assert seen_models == ["g1"]  # built from the verified model, once per request
    assert fixed.calls == 0  # the fixed executor stayed idle
    assert bound_reads[0]["ticket"].request_id == "req-7"


def test_cypher_is_not_a_candidate_in_default_or_best_chains():
    class _Other:
        name = StrategyOption.NL_TO_SQL.value
        supported_backends = frozenset({strategy_module.StructuredBackend.SQL})

        async def resolve(self, query, namespace, context):
            return None

    tier = StructuredQueryTier(strategies=[_Other(), _strategy(_FakeExecutor())])
    assert [s.name for s in tier._strategies_for(StrategyOption.BEST)] == [_Other.name]
    assert [s.name for s in tier._strategies_for(StrategyOption.NL_TO_SQL_FIRST)] == [_Other.name]
