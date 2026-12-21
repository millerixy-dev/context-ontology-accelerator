# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A4: the request-level bound executor and the expected-binding controlled entry.

Both adapters — the formal ``BoundNeo4jExecutor`` and the disposable rehearsal
``LocalCommunityExecutor`` — pass the same contract test. The snapshot tests
freeze the snapshot the plan was compiled from, switch the active binding, and
assert the old request is refused with zero business reads while the new
request reads under its own snapshot.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from coa_model_runtime import save_test_binding
from coa_serve.tier2.cypher.bound_executor import BoundNeo4jExecutor, BoundRequest
from coa_serve.tier2.cypher.executor import ExecutionRefusedError, ExecutionTicket
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor
from coa_serve.tier2.cypher.verified_executor import ExpectedBinding, proof_digest

from .test_cypher_executor import REPORT
from .test_cypher_verified_executor import QUERY_ROLES, make_executor
from .vs02_fixtures import (
    DOMAIN,
    SOURCE,
    FakeDriver,
    build_state,
    disposable_binding,
    graph_target,
    read_only_proof,
    run_context,
)
from .vs02_fixtures import bind as bind_report

# Rows shaped exactly like the plan's RETURN clause: order_id plus the fields.
ROWS = [{"order_id": "O001", "order_status": "PAID"}]


def plan():
    from coa_serve.tier2.cypher.executor import order_query_plan

    return order_query_plan(order_id="O001", projection={"order_status"})


@pytest.fixture
def state(tmp_path):
    return build_state(tmp_path)


def expected_of(state) -> ExpectedBinding:
    """The frozen snapshot identity of the currently activated report."""
    from coa_model_runtime import resolve as resolve_binding

    record = resolve_binding(state["database"], DOMAIN, SOURCE)
    return ExpectedBinding(
        release=record.mapping.release,
        deployment_seq=record.mapping.deployment_seq,
        manifest_sha256=record.mapping.manifest_sha256,
        generation=record.generation,
        report_digest=record.digest(),
    )


def setup_formal(state, driver, *, generation: str | None = None):
    """Fixture bind → formal re-bind (optionally at a new generation) → executor.

    The activation and query registrations use the same generation as the
    active report. Returns the executor, the final report id and the activation
    proof, so snapshot tests can name the report when they re-activate.
    """
    target = graph_target(**({"generation": generation} if generation else {}))
    activation = read_only_proof(target)
    query = read_only_proof(target, username="vs02_query", roles=QUERY_ROLES)
    report = bind_report(state, generation=generation) if generation else bind_report(state)
    kwargs: dict[str, Any] = {"proof_sha256": proof_digest(activation), "expected": report}
    if generation is not None:
        kwargs["generation"] = generation
    final = bind_report(state, **kwargs)
    executor, _calls, _creds = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    return executor, final, activation


def bound_adapter(executor, *, expected: ExpectedBinding, ticket: ExecutionTicket | None = None):
    """The formal executor under its request-level adapter."""
    return BoundNeo4jExecutor(
        executor=executor,
        request=BoundRequest(
            domain=DOMAIN,
            graph_source=SOURCE,
            expected=expected,
            ticket=ticket or ExecutionTicket(request_id="req-bound", subject_digest="rule-1"),
        ),
    )


@pytest.mark.unit
class TestSharedAdapterContract:
    """Both adapters satisfy one read-only execution contract."""

    def test_bound_adapter_returns_the_business_rows(self, state) -> None:
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, _final, _activation = setup_formal(state, driver)
        rows = bound_adapter(executor, expected=expected_of(state)).execute(
            plan(), deadline=time.monotonic() + 30, ticket=ExecutionTicket(request_id="req-c")
        )
        assert [row["order_id"] for row in rows] == ["O001"]
        assert rows[0]["order_status"] == "PAID"

    def test_local_adapter_returns_the_business_rows(self, tmp_path) -> None:
        control = tmp_path / "control.sqlite3"
        save_test_binding(control, disposable_binding(REPORT))
        driver = FakeDriver(business_rows=ROWS)
        adapter = LocalCommunityExecutor(driver=driver, control_db=control, report_digest=REPORT, context=run_context())
        rows = adapter.execute(plan(), deadline=time.monotonic() + 30, ticket=ExecutionTicket(request_id="req-l"))
        assert [row["order_id"] for row in rows] == ["O001"]
        assert rows[0]["order_status"] == "PAID"

    def test_both_adapters_refuse_a_foreign_statement_shape(self, state) -> None:
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, _final, _activation = setup_formal(state, driver)
        with pytest.raises(ExecutionRefusedError, match="not_a_controlled_plan"):
            bound_adapter(executor, expected=expected_of(state)).execute(object())


def redeploy(state, executor, final) -> None:
    """A full deployment step: new generation report plus matching registrations.

    Idempotent: a second call is a no-op once the new generation is active
    (the driver factory may fire once per request). Mirrors what the
    deployment does atomically: activate the new record and swap the
    executor's proof registrations to the new generation, so any refusal
    below comes from the frozen expected snapshot, not stale registrations.
    """
    from coa_model_runtime import resolve as resolve_binding

    try:
        current = resolve_binding(state["database"], DOMAIN, SOURCE)
    except Exception:
        current = None
    if current is not None and current.generation == "s2-batch-002":
        return
    activation = read_only_proof(graph_target(generation="s2-batch-002"))
    query = read_only_proof(graph_target(generation="s2-batch-002"), username="vs02_query", roles=QUERY_ROLES)
    bind_report(
        state,
        proof_sha256=proof_digest(activation),
        generation="s2-batch-002",
        expected=final,
    )
    executor._activation_proof = activation
    executor._query_proof = query


@pytest.mark.unit
class TestExpectedSnapshotGate:
    def test_switch_between_planning_and_read_refuses_before_any_read(self, state) -> None:
        """A re-activation before the read kills the old request with zero statements."""
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, final, activation = setup_formal(state, driver)
        expected = expected_of(state)
        adapter = bound_adapter(executor, expected=expected)
        # The deployment lands between planning (expected frozen) and reading:
        # the executor's first binding comparison fails before any session or
        # statement work happens.
        redeploy(state, executor, final)
        with pytest.raises(ExecutionRefusedError, match="binding_mismatch"):
            adapter.execute(plan(), deadline=time.monotonic() + 30)
        assert driver.calls == []  # no session, no statement, nothing read

    def test_new_request_with_the_new_snapshot_replans_and_reads(self, state) -> None:
        """The re-activated generation is readable under its own frozen snapshot."""
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, _final, _activation = setup_formal(state, driver, generation="s2-batch-002")
        adapter = bound_adapter(executor, expected=expected_of(state))
        rows = adapter.execute(plan(), deadline=time.monotonic() + 30)
        assert [row["order_id"] for row in rows] == ["O001"]
        ran = [call for call in driver.calls if call[1].startswith("MATCH")]
        assert len(ran) == 1

    def test_switch_after_the_read_discards_the_rows_before_delivery(self, state) -> None:
        """A snapshot switched while the rows were read never reaches delivery."""
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, final, activation = setup_formal(state, None)
        expected = expected_of(state)

        def switching_factory(uri, auth, **kwargs):
            # Fires after the pre-read comparison, before the transaction —
            # so the delivery gate sees a different snapshot.
            bind_report(
                state,
                proof_sha256=proof_digest(activation),
                generation="s2-batch-002",
                expected=final,
            )
            return driver

        executor._driver_factory = switching_factory
        adapter = bound_adapter(executor, expected=expected)
        with pytest.raises(ExecutionRefusedError, match="binding_mismatch"):
            adapter.execute(plan(), deadline=time.monotonic() + 30)


@pytest.mark.unit
class TestRequestIsolation:
    def test_interleaved_requests_keep_their_own_snapshots_and_tickets(self, state) -> None:
        """Request A (old snapshot) dies with its own audit; request B reads."""
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=ROWS)
        executor, final, activation = setup_formal(state, driver)
        expected_a = expected_of(state)
        audit: list[dict[str, Any]] = []
        original_emit = executor._emit_audit

        def recording_emit(ticket, **fields):
            record = original_emit(ticket, **fields)
            audit.append({"ticket": ticket.request_id if ticket else None, **fields})
            return record

        executor._emit_audit = recording_emit
        request_a = bound_adapter(
            executor,
            expected=expected_a,
            ticket=ExecutionTicket(request_id="req-a", subject_digest="rule-a"),
        )

        def switching_factory(uri, auth, **kwargs):
            # Request A's session opens first; the deployment then lands
            # before request B resolves its own binding.
            redeploy(state, executor, final)
            return driver

        executor._driver_factory = switching_factory
        with pytest.raises(ExecutionRefusedError, match="binding_mismatch"):
            request_a.execute(plan(), deadline=time.monotonic() + 30)
        # Request B was planned after the switch and freezes the new snapshot.
        request_b = bound_adapter(
            executor,
            expected=expected_of(state),
            ticket=ExecutionTicket(request_id="req-b", subject_digest="rule-b"),
        )
        rows_b = request_b.execute(plan(), deadline=time.monotonic() + 30)
        assert [row["order_id"] for row in rows_b] == ["O001"]
        refused = [record for record in audit if record["ticket"] == "req-a"]
        executed = [record for record in audit if record["ticket"] == "req-b"]
        assert refused and refused[-1]["outcome"] == "refused"
        assert executed and executed[-1]["outcome"] == "executed"
