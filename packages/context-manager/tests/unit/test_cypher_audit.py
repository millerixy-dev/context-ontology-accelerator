# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Correlatable, sanitized execution records.

Group 5.5: an actual execution, a refusal and a fixed-plan replay are three
distinguishable audit outcomes. Every record carries the request id, the
sanitized authorization digest, the model/source version digests, the actual
engine, the statement *structure* digest, duration and completeness — and by
construction no raw question, no plaintext business parameter, no credential
and no connection address.
"""

import pytest
from coa_model_runtime import proof_digest, save_test_binding, sha256
from coa_serve.exceptions import QueryIncompleteError
from coa_serve.tier2.cypher.audit import REFUSED, ExecutionAudit, statement_digest
from coa_serve.tier2.cypher.authorization import QueryAccessDeniedError
from coa_serve.tier2.cypher.executor import ExecutionRefusedError, ExecutionTicket, order_query_plan
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor
from coa_serve.tier2.cypher.termination import TerminationReason
from coa_serve.tier2.cypher.verified_executor import VerifiedNeo4jExecutor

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


class AuthError(Exception):
    """Named like the driver's, for the termination classifier."""


def plan():
    return order_query_plan(order_id="O001", projection={"order_status", "amount_cents"})


@pytest.fixture
def state(tmp_path):
    return build_state(tmp_path)


def verified_executor(state, driver, *, audit):
    activation = read_only_proof(graph_target())
    report = bind_report(state, proof_sha256=proof_digest(activation))
    query = read_only_proof(graph_target(), username="vs02_query", roles=QUERY_ROLES)
    executor = VerifiedNeo4jExecutor(
        control_db=state["database"],
        activation_proof=activation,
        query_proof=query,
        credentials=lambda env: "secret",
        driver_factory=lambda uri, auth, **kwargs: driver,
        driver_available=lambda: True,
        audit_sink=audit.append if isinstance(audit, list) else audit,
    )
    return executor, activation, report


class TestVerifiedAudits:
    def test_three_outcomes_are_distinguishable(self, state):
        audits: list[ExecutionAudit] = []
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, activation, active_report = verified_executor(state, driver, audit=audits)

        # 1. An actual execution.
        executor.execute(
            plan(),
            domain=DOMAIN,
            graph_source=SOURCE,
            ticket=ExecutionTicket(request_id="r-exec", subject_digest="s1"),
        )
        # 2. A refusal before execution: the binding moves to test evidence.
        rebind = bind_report(state, expected=active_report)  # the VS02 test sentinel
        with pytest.raises(ExecutionRefusedError):
            executor.execute(
                plan(),
                domain=DOMAIN,
                graph_source=SOURCE,
                ticket=ExecutionTicket(request_id="r-refuse", subject_digest="s1"),
            )
        # 3. A fixed-plan replay of a recorded request.
        bind_report(state, proof_sha256=proof_digest(activation), expected=rebind)
        executor.execute(
            plan(),
            domain=DOMAIN,
            graph_source=SOURCE,
            ticket=ExecutionTicket(request_id="r-replay", subject_digest="s1", replay_of="r-exec"),
        )

        by_request = {audit.request_id: audit for audit in audits}
        executed, refused, replayed = by_request["r-exec"], by_request["r-refuse"], by_request["r-replay"]
        assert {a.outcome for a in (executed, refused, replayed)} == {"executed", "refused", "replayed"}
        # The executed read: rows delivered, no refusal stage, model digests set.
        assert executed.row_count == 1 and executed.stage is None and executed.engine == "nl_to_cypher"
        assert executed.model_digests.startswith("schema=") and "@" in executed.model_digests
        assert executed.authorization_digest == "s1"
        # The refusal: stage and controlled reason, no fabricated rows.
        assert refused.outcome == REFUSED and refused.row_count is None
        assert refused.stage == "bind" and refused.reason == "executor.test_evidence_refused"
        # The replay: the recorded request it answers to.
        assert replayed.replay_of == "r-exec"

    def test_termination_leaves_a_sanitized_refusal_record(self, state):
        audits: list[ExecutionAudit] = []
        driver = FakeDriver(
            user="vs02_query", roles=QUERY_ROLES, fail_on_business=AuthError("basic realm bolt://10.0.0.9 secret")
        )
        executor, _, _ = verified_executor(state, driver, audit=audits)
        from coa_serve.tier2.cypher.termination import ExecutionTerminatedError

        with pytest.raises(ExecutionTerminatedError):
            executor.execute(
                plan(),
                domain=DOMAIN,
                graph_source=SOURCE,
                ticket=ExecutionTicket(request_id="r-term", subject_digest="s1"),
            )
        (audit,) = audits
        assert audit.outcome == REFUSED
        assert audit.stage == "read"
        assert audit.reason == TerminationReason.DATABASE_AUTH_FAILED.value
        assert audit.row_count is None
        # The driver's original text — realm hints, endpoints — is nowhere.
        record = audit.to_json()
        assert "bolt" not in record and "secret" not in record and "realm" not in record

    def test_an_incomplete_delivery_is_a_refused_record(self, state):
        audits: list[ExecutionAudit] = []
        duplicate_rows = [STATUS_ROWS[0], STATUS_ROWS[0]]
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=duplicate_rows)
        executor, _, _ = verified_executor(state, driver, audit=audits)
        with pytest.raises(QueryIncompleteError, match="incomplete.duplicate_key"):
            executor.execute(
                plan(),
                domain=DOMAIN,
                graph_source=SOURCE,
                ticket=ExecutionTicket(request_id="r-incomplete", subject_digest="s1"),
            )
        (audit,) = audits
        assert audit.outcome == REFUSED and audit.stage == "delivery"
        assert audit.reason == "incomplete.duplicate_key" and audit.row_count is None

    def test_an_authorization_denial_is_a_refused_record(self, state):
        audits: list[ExecutionAudit] = []
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, _, _ = verified_executor(state, driver, audit=audits)
        with pytest.raises(QueryAccessDeniedError):
            executor.execute(
                plan(),
                domain=DOMAIN,
                graph_source=SOURCE,
                ticket=ExecutionTicket(
                    request_id="r-denied",
                    subject_digest="s1",
                    authorize=lambda: (_ for _ in ()).throw(QueryAccessDeniedError("no_rule_for_scope")),
                ),
            )
        (audit,) = audits
        assert audit.stage == "authorize" and audit.reason == "no_rule_for_scope"

    def test_no_sink_records_nothing(self, state):
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, _, _ = verified_executor(state, driver, audit=None)  # no sink at all
        rows = executor.execute(plan(), domain=DOMAIN, graph_source=SOURCE)
        assert rows == STATUS_ROWS


class TestSanitization:
    def test_the_record_carries_digests_only(self, state):
        audits: list[ExecutionAudit] = []
        driver = FakeDriver(user="vs02_query", roles=QUERY_ROLES, business_rows=STATUS_ROWS)
        executor, _, _ = verified_executor(state, driver, audit=audits)
        executor.execute(
            plan(),
            domain=DOMAIN,
            graph_source=SOURCE,
            ticket=ExecutionTicket(request_id="r-1", subject_digest="digest-of-subject"),
        )
        record = audits[0].to_json()
        # No raw question, no plaintext business parameter, no credential,
        # no connection address — anywhere in the record.
        for forbidden in ("O001", "10000", "PAID", "secret", "bolt://", "vs02_query", "retail"):
            assert forbidden not in record, forbidden
        # The statement digest is a digest, not the statement.
        assert audits[0].statement_digest == statement_digest(plan().statement)
        assert len(audits[0].statement_digest) == 16


class TestLocalAudits:
    def _executor(self, control, driver, audit):
        return LocalCommunityExecutor(
            driver=driver,
            control_db=control,
            report_digest=sha256(b"report"),
            context=run_context(),
            audit_sink=audit.append,
        )

    def test_executed_and_refused_records_from_the_disposable_adapter(self, tmp_path):
        audits: list[ExecutionAudit] = []
        control = tmp_path / "control.sqlite3"
        save_test_binding(control, disposable_binding(sha256(b"report")))
        driver = FakeDriver(business_rows=STATUS_ROWS)
        executor = self._executor(control, driver, audits)
        executor.execute(plan(), ticket=ExecutionTicket(request_id="local-1", subject_digest="s1"))

        writable = FakeDriver(access="read-write", business_rows=STATUS_ROWS)
        executor_refused = self._executor(control, writable, audits)
        with pytest.raises(ExecutionRefusedError, match="database_not_read_only"):
            executor_refused.execute(plan(), ticket=ExecutionTicket(request_id="local-2", subject_digest="s1"))

        executed, refused = audits
        assert executed.outcome == "executed" and executed.row_count == 1
        assert executed.model_digests.startswith("report=")
        assert refused.outcome == REFUSED and refused.reason == "executor.database_not_read_only"
        assert refused.stage == "bind"
