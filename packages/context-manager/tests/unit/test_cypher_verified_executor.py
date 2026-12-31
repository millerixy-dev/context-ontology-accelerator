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
from coa_serve.tier2.cypher.authorization import QueryAccessDeniedError
from coa_serve.tier2.cypher.executor import ExecutionRefusedError, ExecutionTicket, order_query_plan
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


def make_executor(state, *, activation_proof, query_proof, driver, credentials=None, driver_available=None):
    factory_calls = []
    credential_calls = []

    def factory(uri, auth, **kwargs):
        factory_calls.append({"uri": uri, "auth": auth, "kwargs": kwargs})
        return driver

    def recording_credentials(env):
        credential_calls.append(env)
        return "secret"

    executor = VerifiedNeo4jExecutor(
        control_db=state["database"],
        activation_proof=activation_proof,
        query_proof=query_proof,
        credentials=credentials or recording_credentials,
        driver_factory=factory,
        driver_available=driver_available or (lambda: True),
    )
    return executor, factory_calls, credential_calls


def test_two_accounts_on_one_target_pass(state):
    """The activation account and the query account differ; the target is the same."""
    activation = read_only_proof(graph_target())  # vs01_reader verified the graph
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    formal_bind(state, activation)

    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, factory_calls, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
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
    executor, _, _ = make_executor(state, activation_proof=expired, query_proof=query, driver=driver)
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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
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
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="registrations_inconsistent"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_generation_change_between_report_and_registrations_is_refused(state):
    activation = read_only_proof(graph_target())
    # The binding's generation moved on after the report was written.
    bind_report(state, generation="s2-batch-002", proof_sha256=proof_digest(activation))
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
    with pytest.raises(ExecutionRefusedError, match="registrations_inconsistent"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


def test_missing_credentials_refuse_without_touching_the_driver(state):
    activation = read_only_proof(graph_target())
    formal_bind(state, activation)
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
    executor, _, _ = make_executor(
        state, activation_proof=activation, query_proof=query, driver=driver, credentials=lambda env: None
    )
    with pytest.raises(ExecutionRefusedError, match="missing_credentials"):
        executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
    assert driver.calls == []


class TestDriverGate:
    """Group 5.1: the locked driver loads lazily; a deployment without it is dark."""

    def test_unavailable_driver_reads_no_credentials_and_builds_no_driver(self, state):
        """No lpg-cypher extra: no password lookup, no driver, no session."""
        activation = read_only_proof(graph_target())
        formal_bind(state, activation)
        query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, factory_calls, credential_calls = make_executor(
            state,
            activation_proof=activation,
            query_proof=query,
            driver=driver,
            driver_available=lambda: False,
        )
        with pytest.raises(ExecutionRefusedError, match="driver_unavailable"):
            executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
        assert credential_calls == []  # the password environment was never read
        assert factory_calls == []
        assert driver.calls == []

    def test_missing_proofs_execute_no_driver(self, state):
        """The formal gate refuses before the driver exists at all."""
        activation = read_only_proof(graph_target())
        # No formal bind: the report is test evidence, refused at the gate.
        bind_report(state)
        query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, factory_calls, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)
        with pytest.raises(ExecutionRefusedError, match="test_evidence_refused"):
            executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
        assert factory_calls == []  # proofs missing -> the factory never ran

    def test_the_driver_dependency_is_locked_to_one_version(self):
        """The optional lpg-cypher extra pins the exact driver version."""
        import tomllib

        from .vs02_fixtures import REPO

        with (REPO / "packages" / "context-manager" / "pyproject.toml").open("rb") as manifest:
            project = tomllib.load(manifest)
        assert project["project"]["optional-dependencies"]["lpg-cypher"] == ["neo4j==6.4.1"]

    def test_importing_the_executor_does_not_load_the_driver(self):
        """The module import stays lazy: no neo4j in a fresh interpreter."""
        import subprocess
        import sys

        from .vs02_fixtures import REPO

        code = (
            "import sys; "
            f"sys.path.insert(0, {str(REPO / 'packages' / 'context-manager' / 'src')!r}); "
            "import coa_serve.tier2.cypher.verified_executor; "
            "assert 'neo4j' not in sys.modules, 'driver imported eagerly'; "
            "print('lazy-ok')"
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert "lazy-ok" in result.stdout


class TestDeliveryGate:
    """Group 5.2: what ran is not what may be delivered — re-verify, then deliver."""

    def test_concurrent_generation_switch_discards_the_read(self, state):
        """The operator rebinds the graph mid-flight: the statement ran, the rows do not leave."""
        activation = read_only_proof(graph_target())
        first_report = formal_bind(state, activation)
        query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)

        def factory(uri, auth, **kwargs):
            # Between the pre-statement snapshot and the delivery re-check, the
            # active binding moves to the next generation.
            bind_report(state, generation="s2-batch-002", proof_sha256=proof_digest(activation), expected=first_report)
            return driver

        executor = VerifiedNeo4jExecutor(
            control_db=state["database"],
            activation_proof=activation,
            query_proof=query,
            credentials=lambda env: "secret",
            driver_factory=factory,
            driver_available=lambda: True,
        )
        with pytest.raises(ExecutionRefusedError, match="binding_changed"):
            executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE)
        ran = [call for call in driver.calls if call[1].startswith("MATCH")]
        assert len(ran) == 1  # the read really happened — and was discarded whole

    def test_authorization_revoked_before_delivery_discards_the_rows(self, state):
        """A revocation landing between statement and delivery hides the old values."""
        activation = read_only_proof(graph_target())
        formal_bind(state, activation)
        query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, _, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

        checks = {"count": 0}

        def authorize():
            checks["count"] += 1
            if checks["count"] >= 2:  # the second check is the delivery gate
                raise QueryAccessDeniedError("no_rule_for_scope")

        with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
            executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE, ticket=ExecutionTicket(authorize=authorize))
        ran = [call for call in driver.calls if call[1].startswith("MATCH")]
        assert len(ran) == 1  # statement ran, rows discarded, no partial delivery
        assert checks["count"] == 2

    def test_authorization_denied_before_the_statement_runs_nothing(self, state):
        """The first check failing means no session, no driver read at all."""
        activation = read_only_proof(graph_target())
        formal_bind(state, activation)
        query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, factory_calls, _ = make_executor(state, activation_proof=activation, query_proof=query, driver=driver)

        def authorize():
            raise QueryAccessDeniedError("no_rule_for_scope")

        with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
            executor.execute(PLAN(), domain=DOMAIN, graph_source=SOURCE, ticket=ExecutionTicket(authorize=authorize))
        assert driver.calls == []
