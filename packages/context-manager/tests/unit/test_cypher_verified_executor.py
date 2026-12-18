# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The deployment adapter behind two independent read-only proofs.

Group 3.5: the activation proof is bound to the report by digest, the query
proof is validated on its own, and the two registrations must describe the
same target apart from the account name. Different accounts on one target
pass; a substituted proof, an expired proof, mismatched roles, identity or
database, an inconsistent target or a test-evidence report all fail — and
deleting the test marker cannot bypass the formal check.
"""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from coa_model_runtime import proof_digest, save_test_binding
from coa_serve.tier2.cypher.executor import ExecutionRefusedError, order_query_plan
from coa_serve.tier2.cypher.verified_executor import VerifiedNeo4jExecutor

from .vs02_fixtures import (
    DOMAIN,
    SOURCE,
    FakeDriver,
    build_state,
    disposable_binding,
    graph_target,
    read_only_proof,
)
from .vs02_fixtures import bind as bind_report

STATUS_ROWS = [{"order_id": "O001", "amount_cents": 10000, "order_status": "PAID"}]
QUERY_ROLES = ("PUBLIC", "vs02_query")

PLAN = lambda: order_query_plan(order_id="O001", projection={"order_status"})  # noqa: E731 - fresh plan per call


@pytest.fixture
def state(tmp_path):
    return build_state(tmp_path)


def formal_bind(state, proof):
    """Activate a formal report whose proof digest is this activation proof's."""
    return bind_report(state, proof_sha256=proof_digest(proof))


def make_executor(state, *, activation_proof, query_proof, driver, credentials=lambda env: "secret"):
    factory_calls = []

    def factory(uri, auth, **kwargs):
        factory_calls.append({"uri": uri, "auth": auth, "kwargs": kwargs})
        return driver

    executor = VerifiedNeo4jExecutor(
        control_db=state["database"],
        activation_proof=activation_proof,
        query_proof=query_proof,
        credentials=credentials,
        driver_factory=factory,
    )
    return executor, factory_calls


def test_two_accounts_on_one_target_pass(state):
    """The activation account and the query account differ; the target is the same."""
    activation = read_only_proof(graph_target())  # vs01_reader verified the graph
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    formal_bind(state, activation)

    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, factory_calls = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

    rows = executor.execute(
        order_query_plan(order_id="O001", projection={"order_status", "amount_cents"}),
        domain=DOMAIN,
        graph_source=SOURCE,
    )

    assert rows == STATUS_ROWS
    # The driver was built from the query registration, not the activation one.
    assert factory_calls[0]["uri"] == graph_target().uri
    assert factory_calls[0]["auth"] == ("vs02_query", "secret")
    assert driver.closed
    # The business statement ran after the identity, role and database probes.
    ran = [call for call in driver.calls if call[1].startswith("MATCH")]
    assert len(ran) == 1 and ran[0][2] == {"orderId": "O001", "probeLimit": 2}
    assert [call[1] for call in driver.calls].index("SHOW CURRENT USER") < driver.calls.index(ran[0])


def test_test_evidence_report_is_refused(state):
    """A report written with the disposable-test proof never passes the formal gate."""
    bind_report(state)  # proof digest is the VS02 test sentinel
    activation = read_only_proof(graph_target())
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

    with pytest.raises(ExecutionRefusedError, match="test_evidence_refused"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_deleting_the_test_marker_does_not_bypass_the_formal_check(state):
    """With or without the marker row, the formal gate is the proof digest — not the marker."""
    report = bind_report(state)
    save_test_binding(state["database"], disposable_binding(report))
    activation = read_only_proof(graph_target())
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

    with pytest.raises(ExecutionRefusedError, match="test_evidence_refused"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)

    with sqlite3.connect(state["database"]) as connection:
        connection.execute("DELETE FROM lpg_test_bindings")
    with pytest.raises(ExecutionRefusedError, match="test_evidence_refused"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_substituted_proof_is_refused(state):
    """The query proof cannot stand in for the activation digest."""
    activation = read_only_proof(graph_target())
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    # The report was activated under the *query* registration's digest, not the activation proof's.
    formal_bind(state, query)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="activation_digest_mismatch"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


@pytest.mark.parametrize("expired", ["activation", "query"])
def test_expired_proof_is_refused(state, expired):
    past = datetime.now(UTC) - timedelta(hours=1)
    recorded = read_only_proof(graph_target())
    formal_bind(state, recorded)
    activation = read_only_proof(graph_target(), expires_at=past) if expired == "activation" else recorded
    query = (
        read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        if expired == "activation"
        else read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES, expires_at=past)
    )
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match=f"{expired}_proof_invalid"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_expired_activation_recorded_digest_also_fails(state):
    """An expired recorded proof cannot be re-used by matching its digest alone."""
    past = datetime.now(UTC) - timedelta(hours=1)
    expired = read_only_proof(graph_target(), expires_at=past)
    formal_bind(state, expired)  # the record was activated under a proof that has since expired
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=expired, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="activation_proof_invalid"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


@pytest.mark.parametrize(
    "driver, reason",
    [
        (FakeDriver(user="someone-else", roles=QUERY_ROLES, business_rows=STATUS_ROWS), "identity_mismatch"),
        (FakeDriver(user="vs02_query", roles=("PUBLIC", "admin"), business_rows=STATUS_ROWS), "roles_mismatch"),
    ],
)
def test_live_identity_or_role_mismatch_is_refused(state, driver, reason):
    activation = read_only_proof(graph_target())
    formal_bind(state, activation)
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match=reason):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert not [call for call in driver.calls if call[1].startswith("MATCH")]


def test_inconsistent_target_between_registrations_is_refused(state):
    activation = read_only_proof(graph_target())
    formal_bind(state, activation)
    # The query registration points at another endpoint for the "same" graph.
    other_uri = graph_target(uri="bolt://127.0.0.1:7999")
    query = read_only_proof(other_uri, username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="registrations_inconsistent"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_generation_change_between_report_and_registrations_is_refused(state):
    activation = read_only_proof(graph_target())
    # The binding's generation moved on after the report was written.
    bind_report(state, generation="s2-batch-002", proof_sha256=proof_digest(activation))
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="registrations_inconsistent"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_missing_credentials_refuse_without_touching_the_driver(state):
    activation = read_only_proof(graph_target())
    formal_bind(state, activation)
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _ = make_executor(
        state, activation_proof=activation, query_proof=query, driver=driver, credentials=lambda env: None
    )
    with pytest.raises(ExecutionRefusedError, match="missing_credentials"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []
