# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Raw probe-row validation before the generic row-count truncation.

Group 5.3: the probe result is judged *raw* — empty, one row, duplicate keys,
foreign keys, nulls, type errors, probe-limit exhaustion — and only then may
the caller-facing row cap see the rows. ``maxResults=1`` on a two-row
duplicate therefore returns ``QUERY_INCOMPLETE`` instead of delivering one of
the duplicates; no partial result is ever returned.
"""

import pytest
from coa_serve.exceptions import QueryIncompleteError
from coa_serve.tier2.cypher.executor import order_query_plan
from coa_serve.tier2.cypher.result_check import apply_row_cap, complete_result, validate_probe_rows

TYPES = {"order_id": str, "order_status": str, "amount_cents": int}


def status_plan(order_id: str = "O001"):
    return order_query_plan(order_id=order_id, projection={"order_status", "amount_cents"})


def row(**overrides):
    base = {"order_id": "O001", "amount_cents": 10000, "order_status": "PAID"}
    return {**base, **overrides}


class TestValidateProbeRows:
    def test_an_empty_result_is_complete(self):
        validate_probe_rows(status_plan(), [])

    def test_one_matching_row_is_complete(self):
        validate_probe_rows(status_plan(), [row()], column_types=TYPES)

    def test_a_duplicate_key_is_incomplete(self):
        rows = [row(), row()]
        with pytest.raises(QueryIncompleteError, match="incomplete.duplicate_key"):
            validate_probe_rows(status_plan(), rows)

    def test_a_foreign_key_is_incomplete(self):
        with pytest.raises(QueryIncompleteError, match="incomplete.wrong_key"):
            validate_probe_rows(status_plan(), [row(order_id="O003")])

    def test_a_null_value_is_incomplete(self):
        with pytest.raises(QueryIncompleteError, match="incomplete.null_value"):
            validate_probe_rows(status_plan(), [row(order_status=None)])

    def test_a_type_error_is_incomplete(self):
        with pytest.raises(QueryIncompleteError, match=r"incomplete.type:amount_cents"):
            validate_probe_rows(status_plan(), [row(amount_cents="10000")], column_types=TYPES)

    def test_a_type_error_is_incomplete_for_a_string_column(self):
        with pytest.raises(QueryIncompleteError, match=r"incomplete.type:order_status"):
            validate_probe_rows(status_plan(), [row(order_status=1)], column_types=TYPES)

    def test_untyped_columns_only_check_nulls(self):
        # Without column_types a string amount passes: the type contract is the
        # strategy layer's to supply, keyed by the verified mapping.
        validate_probe_rows(status_plan(), [row(amount_cents="10000")])

    def test_extra_columns_are_incomplete(self):
        with pytest.raises(QueryIncompleteError, match="incomplete.row_columns"):
            validate_probe_rows(status_plan(), [row(note="leak")])

    def test_probe_limit_exhaustion_is_incomplete(self):
        # A probe limit of one cannot prove the key unique, whatever it returns.
        plan = order_query_plan(order_id="O001", projection={"order_status"}, probe_limit=1)
        single = {"order_id": "O001", "order_status": "PAID"}
        with pytest.raises(QueryIncompleteError, match="incomplete.truncated"):
            validate_probe_rows(plan, [single])


class TestRowCap:
    def test_the_cap_only_sees_validated_rows(self):
        """maxResults=1 on a two-row duplicate is QUERY_INCOMPLETE, not one row."""
        with pytest.raises(QueryIncompleteError, match="incomplete.duplicate_key"):
            complete_result(status_plan(), [row(), row()], max_results=1)

    def test_a_cap_over_a_single_row_truncates_nothing(self):
        rows, truncated = complete_result(status_plan(), [row()], max_results=5)
        assert rows == [row()] and truncated is False

    def test_the_cap_reports_truncation(self):
        rows, truncated = apply_row_cap([row(), row(order_id="O003")], 1)
        assert len(rows) == 1 and truncated is True

    def test_no_cap_means_no_truncation_flag(self):
        rows, truncated = complete_result(status_plan(), [row()], max_results=None)
        assert truncated is False


class TestExecutorsValidateBeforeDelivery:
    """Both adapters judge the raw rows at their delivery gate."""

    def test_verified_adapter_refuses_a_duplicate_key(self, tmp_path):
        from coa_model_runtime import proof_digest
        from coa_serve.tier2.cypher.verified_executor import VerifiedNeo4jExecutor

        from .vs02_fixtures import (
            DOMAIN,
            SOURCE,
            FakeDriver,
            build_state,
            graph_target,
            read_only_proof,
        )
        from .vs02_fixtures import bind as bind_report

        state = build_state(tmp_path)
        activation = read_only_proof(graph_target())
        bind_report(state, proof_sha256=proof_digest(activation))
        query = read_only_proof(graph_target(), username="vs02_query", roles=("PUBLIC", "vs02_query"))
        driver = FakeDriver(user="vs02_query", roles=("PUBLIC", "vs02_query"), business_rows=[row(), row()])
        executor = VerifiedNeo4jExecutor(
            control_db=state["database"],
            activation_proof=activation,
            query_proof=query,
            credentials=lambda env: "secret",
            driver_factory=lambda uri, auth, **kwargs: driver,
            driver_available=lambda: True,
        )
        with pytest.raises(QueryIncompleteError, match="incomplete.duplicate_key"):
            executor.execute(status_plan(), domain=DOMAIN, graph_source=SOURCE)

    def test_local_adapter_refuses_a_null_value(self, tmp_path):
        from coa_model_runtime import save_test_binding, sha256
        from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor

        from .vs02_fixtures import FakeDriver, disposable_binding, run_context

        control = tmp_path / "control.sqlite3"
        save_test_binding(control, disposable_binding(sha256(b"report")))
        driver = FakeDriver(business_rows=[row(order_status=None)])
        executor = LocalCommunityExecutor(
            driver=driver,
            control_db=control,
            report_digest=sha256(b"report"),
            context=run_context(),
        )
        with pytest.raises(QueryIncompleteError, match="incomplete.null_value"):
            executor.execute(status_plan())
