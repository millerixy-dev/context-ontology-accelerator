# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Termination: remaining budget, cancellation, resource release, classification.

Group 5.4: a read that ends abnormally is classified before any generic
exception merging — timeout, disconnect, database authentication failure and
cancellation each carry one controlled reason; the driver's own text never
leaves the adapter; a cancelled transport delivers no rows.
"""

import time

import pytest
from coa_serve.tier2.cypher.executor import ExecutionRefusedError, ExecutionTicket, order_query_plan
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor
from coa_serve.tier2.cypher.termination import (
    ExecutionTerminatedError,
    TerminationReason,
    classify_driver_error,
)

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

STATUS_ROWS = [{"order_id": "O001", "amount_cents": 10000, "order_status": "PAID"}]
QUERY_ROLES = ("PUBLIC", "vs02_query")


# Stand-in exception classes named like the driver's, so classification sees
# exactly what the real driver would raise.
class AuthError(Exception):
    """Bolt handshake rejected the credentials."""


class ServiceUnavailable(Exception):
    """The server is not reachable."""


class SessionExpired(Exception):
    """The session's connection went away."""


@pytest.mark.parametrize(
    "error, reason",
    [
        (AuthError("authentication failed for bolt://secret:7687"), TerminationReason.DATABASE_AUTH_FAILED),
        (TimeoutError("took too long"), TerminationReason.TIMEOUT),
        (ServiceUnavailable("connection refused"), TerminationReason.CONNECTION_FAILED),
        (SessionExpired("dead"), TerminationReason.CONNECTION_FAILED),
        (RuntimeError("anything else"), None),
    ],
)
def test_classification_by_exception_class(error, reason):
    assert classify_driver_error(error) is reason


@pytest.fixture
def state(tmp_path):
    return build_state(tmp_path)


def verified_executor(state, driver, *, factory=None):
    from coa_model_runtime import proof_digest
    from coa_serve.tier2.cypher.verified_executor import VerifiedNeo4jExecutor

    activation = read_only_proof(graph_target())
    bind_report(state, proof_sha256=proof_digest(activation))
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    return VerifiedNeo4jExecutor(
        control_db=state["database"],
        activation_proof=activation,
        query_proof=query,
        credentials=lambda env: "secret",
        driver_factory=factory or (lambda uri, auth, **kwargs: driver),
        driver_available=lambda: True,
    )


def plan():
    return order_query_plan(order_id="O001", projection={"order_status", "amount_cents"})


class TestVerifiedTermination:
    def test_database_auth_failure_is_classified_and_sanitized(self, state):
        driver = FakeDriver(
            user="vs02_query",
            roles=QUERY_ROLES,
            fail_on_business=AuthError("Failed to authenticate, received bolt://10.0.0.9:7687"),
        )
        executor = verified_executor(state, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE)
        assert stopped.value.reason is TerminationReason.DATABASE_AUTH_FAILED
        # The driver's text — credentials hints, endpoints — never leaves the adapter.
        assert str(stopped.value) == "executor.terminated:DATABASE_AUTH_FAILED"
        assert "bolt" not in str(stopped.value) and "authenticate" not in str(stopped.value)
        assert driver.closed  # the driver is released even on termination

    def test_connection_failure_is_classified(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, fail_on_business=ServiceUnavailable("down"))
        executor = verified_executor(state, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE)
        assert stopped.value.reason is TerminationReason.CONNECTION_FAILED
        assert driver.closed

    def test_cancellation_before_the_statement_runs_nothing(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor = verified_executor(state, driver)
        ticket = ExecutionTicket(request_id="r-1", cancel=lambda: True)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE, ticket=ticket)
        assert stopped.value.reason is TerminationReason.CANCELLED
        assert driver.calls == []  # nothing ran, nothing delivered

    def test_cancellation_during_the_read_discards_the_rows(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        flag = {"cancelled": False}

        def factory(uri, auth, **kwargs):
            # The transport cancels while the statement is in flight.
            flag["cancelled"] = True
            return driver

        executor = verified_executor(state, driver, factory=factory)
        ticket = ExecutionTicket(request_id="r-2", cancel=lambda: flag["cancelled"])
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE, ticket=ticket)
        assert stopped.value.reason is TerminationReason.CANCELLED
        ran = [call for call in driver.calls if call[1].startswith("MATCH")]
        assert len(ran) == 1  # the read ran — and its rows were never delivered

    def test_the_remaining_budget_bounds_the_transaction(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor = verified_executor(state, driver)
        deadline = time.monotonic() + 30
        executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE, deadline=deadline)
        options = driver.session_kwargs[-1]
        assert options["database"] == "neo4j"
        # The locked driver refuses a session-level default_transaction_timeout;
        # the budget travels on the read work's unit-of-timeout contract.
        work = driver.works[-1]
        assert 0 < work.timeout <= 30

    def test_a_budget_exhausted_mid_read_terminates_with_timeout(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS, slow=0.2)
        executor = verified_executor(state, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE, deadline=time.monotonic() + 0.05)
        assert stopped.value.reason is TerminationReason.TIMEOUT
        assert driver.closed

    def test_an_exhausted_budget_refuses_before_any_session(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor = verified_executor(state, driver)
        with pytest.raises(ExecutionRefusedError, match="deadline_exceeded"):
            executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE, deadline=time.monotonic() - 1)
        assert driver.calls == []


class TestLocalTermination:
    def _executor(self, tmp_path, driver):
        from coa_model_runtime import save_test_binding, sha256

        control = tmp_path / "control.sqlite3"
        save_test_binding(control, disposable_binding(sha256(b"report")))
        return LocalCommunityExecutor(
            driver=driver, control_db=control, report_digest=sha256(b"report"), context=run_context()
        )

    def test_database_auth_failure_is_classified(self, tmp_path):
        driver = FakeDriver(fail_on_business=AuthError("nope"))
        executor = self._executor(tmp_path, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan())
        assert stopped.value.reason is TerminationReason.DATABASE_AUTH_FAILED
        assert not driver.closed  # the fixture owns this driver, not the executor

    def test_cancellation_discards_the_rows(self, tmp_path):
        driver = FakeDriver(business_rows=STATUS_ROWS)
        flag = {"cancelled": False}

        class CancellingDriver(FakeDriver):
            def rows_for(self, query):
                if query.startswith("MATCH"):
                    flag["cancelled"] = True
                return super().rows_for(query)

        driver = CancellingDriver(business_rows=STATUS_ROWS)
        executor = self._executor(tmp_path, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), ticket=ExecutionTicket(cancel=lambda: flag["cancelled"]))
        assert stopped.value.reason is TerminationReason.CANCELLED

    def test_the_budget_bounds_the_transaction(self, tmp_path):
        driver = FakeDriver(business_rows=STATUS_ROWS)
        executor = self._executor(tmp_path, driver)
        executor.execute(plan(), deadline=time.monotonic() + 30)
        assert 0 < driver.works[-1].timeout <= 30

    def test_a_budget_exhausted_mid_read_terminates_with_timeout(self, tmp_path):
        driver = FakeDriver(business_rows=STATUS_ROWS, slow=0.2)
        executor = self._executor(tmp_path, driver)
        with pytest.raises(ExecutionTerminatedError) as stopped:
            executor.execute(plan(), deadline=time.monotonic() + 0.05)
        assert stopped.value.reason is TerminationReason.TIMEOUT
