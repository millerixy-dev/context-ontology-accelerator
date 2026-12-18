# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The controlled read-only execution boundary of the disposable adapter.

Group 3.3: the query chain can only submit controlled plans with typed
parameters; it never obtains a connection, a session or a text-execute
interface; and a target that is not this run's sealed disposable database —
a persistent container, a copied state directory, a re-writable database —
is refused before any business statement runs.
"""

import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest
from coa_model_runtime import save_test_binding, sha256
from coa_serve.exceptions import QueryIncompleteError
from coa_serve.tier2.cypher.executor import (
    ControlledPlan,
    ExecutionRefusedError,
    order_query_plan,
)
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor

from .vs02_fixtures import RUN_ID, FakeDriver, disposable_binding, run_context

REPORT = sha256(b"report-of-this-run")
# Column order matches the plan's RETURN clause: order_id first, then sorted fields.
STATUS_ROWS = [{"order_id": "O001", "amount_cents": 10000, "order_status": "PAID"}]


def executor_with(driver: FakeDriver, *, context=None, control_db=None, clock=None) -> LocalCommunityExecutor:
    """An executor over ``driver``, bound to ``control_db`` and the given run context."""
    return LocalCommunityExecutor(
        driver=driver,
        control_db=control_db,
        report_digest=REPORT,
        context=context or run_context(),
        clock=clock,
    )


@pytest.fixture
def bound_control(tmp_path):
    """A control store holding the test binding of this run's report."""
    control = tmp_path / "control.sqlite3"
    save_test_binding(control, disposable_binding(REPORT))
    return control


def business_calls(driver: FakeDriver) -> list[tuple[str | None, str, dict | None]]:
    return [call for call in driver.calls if call[1].startswith("MATCH")]


def test_executes_the_controlled_plan_on_the_sealed_database(bound_control):
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control)
    plan = order_query_plan(order_id="O001", projection={"order_status", "amount_cents"})

    rows = executor.execute(plan)

    assert rows == STATUS_ROWS
    ran = business_calls(driver)
    assert len(ran) == 1
    database, statement, parameters = ran[0]
    assert database == "neo4j"  # the business database, not the system store
    assert parameters == {"orderId": "O001", "probeLimit": 2}
    assert statement.count("$orderId") == 1 and "O001" not in statement.replace("$orderId", "")
    # The access probe ran on the system database, before the business read.
    probes = [call for call in driver.calls if call[1].startswith("SHOW DATABASES")]
    assert probes and probes[0][0] == "system"
    assert driver.calls.index(probes[0]) < driver.calls.index(ran[0])


def test_only_controlled_plans_are_accepted(bound_control):
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control)

    for raw in ("MATCH (o:SalesOrder) RETURN o", b"MATCH (o) RETURN o", None, 42):
        with pytest.raises(ExecutionRefusedError, match="not_a_controlled_plan"):
            executor.execute(raw)
    assert business_calls(driver) == []


def test_unaudited_statements_cannot_become_plans():
    # A read-shaped statement smuggling a procedure call behind the RETURN.
    with pytest.raises(ExecutionRefusedError, match="plan.forbidden_clause"):
        ControlledPlan(
            statement="MATCH (o:SalesOrder) RETURN o.order_id AS order_id CALL db.labels()",
            parameters={},
            columns=("order_id",),
        )
    with pytest.raises(ExecutionRefusedError, match="plan.multiple_statements"):
        ControlledPlan(
            statement="MATCH (o:SalesOrder) RETURN o.order_id; MATCH (n) RETURN n",
            parameters={},
            columns=("order_id",),
        )
    with pytest.raises(ExecutionRefusedError, match="plan.not_a_single_read"):
        ControlledPlan(statement="RETURN 1", parameters={}, columns=("1",))
    with pytest.raises(ExecutionRefusedError, match="plan.parameter_type"):
        ControlledPlan(
            statement="MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id",
            parameters={"orderId": True},
            columns=("order_id",),
        )


def test_plans_are_immutable():
    plan = order_query_plan(order_id="O001", projection={"order_status"})
    with pytest.raises(AttributeError):
        plan.statement = "MATCH (n) RETURN n"


def test_writable_target_is_refused_before_any_business_read(bound_control):
    driver = FakeDriver(access="read-write", business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control)
    with pytest.raises(ExecutionRefusedError, match="database_not_read_only"):
        executor.execute(order_query_plan(order_id="O001", projection={"order_status"}))
    assert business_calls(driver) == []


def test_missing_marker_is_refused(tmp_path):
    control = tmp_path / "control.sqlite3"
    control.touch()  # a store that exists but holds no test binding at all
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=control)
    with pytest.raises(ExecutionRefusedError, match="test_binding:.*missing"):
        executor.execute(order_query_plan(order_id="O001", projection={"order_status"}))
    assert business_calls(driver) == []


def test_persistent_or_copied_targets_are_refused(bound_control):
    """A binding pinned to another run — e.g. the persistent VS01 container — never matches."""
    driver = FakeDriver(business_rows=STATUS_ROWS)
    for other in (
        run_context(run_id="coa-vs02-other-run"),  # a copied state directory
        run_context(container="coa-vs01-retail-neo4j"),  # the persistent container
        run_context(volume="coa-vs01-retail-data"),  # the persistent volume
        run_context(database="sales"),  # another database
        run_context(generation="s2-batch-002"),  # another generation
    ):
        executor = executor_with(driver, context=other, control_db=bound_control)
        with pytest.raises(ExecutionRefusedError, match="test_binding:.*run_mismatch"):
            executor.execute(order_query_plan(order_id="O001", projection={"order_status"}))
    assert business_calls(driver) == []


def test_tampered_binding_is_refused(bound_control):
    with sqlite3.connect(bound_control) as connection:
        row = connection.execute("SELECT record FROM lpg_test_bindings").fetchone()
        connection.execute(
            "UPDATE lpg_test_bindings SET record = ?",
            (row[0].replace(f'"{RUN_ID}"', '"intruder"'),),
        )
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control)
    with pytest.raises(ExecutionRefusedError, match="test_binding:.*tampered"):
        executor.execute(order_query_plan(order_id="O001", projection={"order_status"}))


def test_expired_run_is_refused(bound_control):
    late = lambda: datetime.now(UTC) + timedelta(hours=2)  # noqa: E731 - past the binding's expiry
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control, clock=late)
    with pytest.raises(ExecutionRefusedError, match="test_binding:.*expired"):
        executor.execute(order_query_plan(order_id="O001", projection={"order_status"}))


def test_exhausted_deadline_refuses_before_reading(bound_control):
    driver = FakeDriver(business_rows=STATUS_ROWS)
    executor = executor_with(driver, control_db=bound_control)
    with pytest.raises(ExecutionRefusedError, match="deadline_exceeded"):
        executor.execute(
            order_query_plan(order_id="O001", projection={"order_status"}),
            deadline=time.monotonic() - 1,
        )
    assert driver.calls == []


def test_rows_carry_exactly_the_plan_columns(bound_control):
    unexpected = [{"order_id": "O001", "amount_cents": 10000, "order_status": "PAID", "note": "leak"}]
    driver = FakeDriver(business_rows=unexpected)
    executor = executor_with(driver, control_db=bound_control)
    with pytest.raises(QueryIncompleteError, match="incomplete.row_columns"):
        executor.execute(order_query_plan(order_id="O001", projection={"order_status", "amount_cents"}))


def test_executor_exposes_no_driver_session_or_connection(bound_control):
    executor = executor_with(FakeDriver(), control_db=bound_control)
    public = [name for name in dir(executor) if not name.startswith("_")]
    assert public == ["execute"]
    for hidden in ("driver", "session", "connection", "credentials"):
        assert not hasattr(executor, hidden)


class TestLocalDeliveryGate:
    """Group 5.2: the disposable run must still be this run when rows leave."""

    def test_binding_expiring_mid_read_discards_the_rows(self, bound_control):
        """The binding is valid before the statement and expired at delivery."""
        calls = {"count": 0}

        def clock():
            calls["count"] += 1
            return datetime.now(UTC) + (timedelta(hours=2) if calls["count"] > 1 else timedelta(0))

        driver = FakeDriver(business_rows=STATUS_ROWS)
        executor = executor_with(driver, control_db=bound_control, clock=clock)
        with pytest.raises(ExecutionRefusedError, match="test_binding:.*expired"):
            executor.execute(order_query_plan(order_id="O001", projection={"order_status", "amount_cents"}))
        assert len(business_calls(driver)) == 1  # the read ran; the rows never left

    def test_authorization_revoked_before_delivery_discards_the_rows(self, bound_control):
        """The latest business authorization is re-checked before delivery."""
        from coa_serve.tier2.cypher.authorization import QueryAccessDeniedError
        from coa_serve.tier2.cypher.executor import ExecutionTicket

        driver = FakeDriver(business_rows=STATUS_ROWS)
        executor = executor_with(driver, control_db=bound_control)
        checks = {"count": 0}

        def authorize():
            checks["count"] += 1
            if checks["count"] >= 2:
                raise QueryAccessDeniedError("no_rule_for_scope")

        with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
            executor.execute(
                order_query_plan(order_id="O001", projection={"order_status", "amount_cents"}),
                ticket=ExecutionTicket(authorize=authorize),
            )
        assert len(business_calls(driver)) == 1
        assert checks["count"] == 2
