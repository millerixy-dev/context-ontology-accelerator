# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compiling the semantic plan into the audited statement, and its boundaries.

Group 4.4 and 4.5: two orders compile to the same statement with only the
parameter moving; a mapping change moves the compilation; a status-only query
never reads the amount; the server probe limit is fixed at 2. Raw Cypher,
dynamic identifiers, injections, writes, procedures, cross-database reads,
extra statements and whole-node returns are refused before any business read.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from coa_model_runtime import save_test_binding, sha256
from coa_model_runtime.lpg import NodeMapping, NodeSpec
from coa_serve.tier2.cypher.compiler import PROBE_LIMIT, compile_order_query
from coa_serve.tier2.cypher.executor import ControlledPlan, ExecutionRefusedError, order_query_plan
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor
from coa_serve.tier2.cypher.planner import plan_order_question
from coa_serve.tier2.cypher.terms import TermBinder

from .vs02_fixtures import FakeDriver, disposable_binding, run_context

pytestmark = pytest.mark.unit

REPORT = sha256(b"report-of-this-run")
O001_ROWS = [{"order_id": "O001", "amount_cents": 10000, "order_status": "PAID"}]


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch):
    """The server-side reader identity the online probe requires."""
    monkeypatch.setenv("COA_VS01_READER_USER", "coa-reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "unit-test-reader")


@pytest.fixture
def model(tmp_path):
    """The effective model of the deployed, bound release B."""
    from .vs02_fixtures import NAMESPACE_ID, bind, build_state, reader

    state = build_state(tmp_path)
    bind(state)
    return reader(state).read(NAMESPACE_ID)


@pytest.fixture
def binder(model):
    return TermBinder(model)


def compiled(binder, question: str):
    return compile_order_query(plan_order_question(question, binder))


class TestCompilation:
    def test_two_orders_compile_to_the_same_structure_with_different_parameters(self, binder):
        first = compiled(binder, "订单 O001 的金额和支付状态是什么？")
        second = compiled(binder, "查询订单 O003 的金额和支付状态。")

        assert first.statement == second.statement
        assert first.columns == second.columns == ("order_id", "amount_cents", "order_status")
        assert first.parameters["orderId"] == "O001"
        assert second.parameters["orderId"] == "O003"
        for statement in (first.statement, second.statement):
            assert "O001" not in statement and "O003" not in statement
            assert statement.count("$orderId") == 1

    def test_the_compiled_statement_is_the_audited_one(self, binder):
        """The compiler and the fixed S2 plan shape produce the very same statement."""
        audited = order_query_plan(order_id="O003", projection={"amount_cents", "order_status"})
        produced = compiled(binder, "订单 O003 的金额和支付状态是什么？")
        assert produced.statement == audited.statement
        assert produced.columns == audited.columns
        assert produced.parameters == {"orderId": "O003", "probeLimit": 2}
        assert (
            produced.statement == "MATCH (o:SalesOrder) WHERE o.order_id = $orderId "
            "RETURN o.order_id AS order_id, o.amount_cents AS amount_cents, "
            "o.order_status AS order_status LIMIT $probeLimit"
        )

    def test_a_mapping_change_moves_the_compilation(self, model):
        """The same question over a renamed field compiles to that field: mappings drive the statement."""
        node = model.mapping.nodes["SalesOrder"]
        renamed = {"state" if name == "order_status" else name: term for name, term in node.fields.items()}
        mapping = model.mapping.model_copy(
            update={"nodes": {**model.mapping.nodes, "SalesOrder": NodeMapping(term=node.term, fields=renamed)}}
        )
        schema_node = model.schema.nodes["SalesOrder"]
        renamed_specs = {"state" if name == "order_status" else name: spec for name, spec in schema_node.fields.items()}
        schema = model.schema.model_copy(
            update={"nodes": {**model.schema.nodes, "SalesOrder": NodeSpec(key=schema_node.key, fields=renamed_specs)}}
        )
        binder = TermBinder(replace(model, schema=schema, mapping=mapping))
        produced = compiled(binder, "订单 O003 的支付状态是什么？")
        assert "o.state AS state" in produced.statement
        assert "order_status" not in produced.statement
        assert produced.columns == ("order_id", "state")

    def test_the_probe_limit_is_always_two(self, binder):
        """Two rows detect a duplicated key; no caller can lower the server-side probe."""
        for question in ("订单 O001 的金额是什么？", "订单 O005 的支付状态是什么？"):
            produced = compiled(binder, question)
            assert produced.parameters["probeLimit"] == PROBE_LIMIT == 2


class TestExecutionThroughTheExecutor:
    @pytest.fixture
    def bound_control(self, tmp_path):
        control = tmp_path / "control.sqlite3"
        save_test_binding(control, disposable_binding(REPORT))
        return control

    def _executor(self, driver: FakeDriver, bound_control) -> LocalCommunityExecutor:
        return LocalCommunityExecutor(
            driver=driver, control_db=bound_control, report_digest=REPORT, context=run_context()
        )

    def test_a_status_only_query_never_reads_the_amount(self, binder, bound_control):
        driver = FakeDriver(business_rows=[{"order_id": "O005", "order_status": "PENDING"}])
        rows = self._executor(driver, bound_control).execute(compiled(binder, "订单 O005 的支付状态是什么？"))

        assert rows == [{"order_id": "O005", "order_status": "PENDING"}]
        business = [call for call in driver.calls if call[1].startswith("MATCH")]
        assert len(business) == 1
        assert "amount_cents" not in business[0][1]

    def test_the_amount_is_delivered_in_integer_cents(self, binder, bound_control):
        """MCP receives the integer 10000 cents; 100 元 is the Agent's display convention (÷100)."""
        rows = self._executor(FakeDriver(business_rows=O001_ROWS), bound_control).execute(
            compiled(binder, "订单 O001 的金额和支付状态是什么？")
        )
        assert rows[0]["amount_cents"] == 10000
        assert isinstance(rows[0]["amount_cents"], int)
        assert rows[0]["amount_cents"] // 100 == 100


class TestStatementBoundaries:
    def test_injected_order_ids_stay_parameters(self, binder):
        plan = plan_order_question("订单 O001 的金额和支付状态是什么？", binder)
        injected = replace(plan, order_id="O001' OR '1'='1")
        produced = compile_order_query(injected)
        assert "OR" not in produced.statement and "'" not in produced.statement
        assert produced.parameters["orderId"] == "O001' OR '1'='1"

    def test_dynamic_identifiers_are_refused_at_compilation(self, binder):
        plan = plan_order_question("订单 O001 的金额和支付状态是什么？", binder)
        for evil in (
            replace(plan, order_class=replace(plan.order_class, label="SalesOrder) DETACH DELETE //")),
            replace(plan, key=replace(plan.key, field="order_id AS x, o.secret")),
            replace(plan, projection=(replace(plan.projection[0], field="amount_cents} //"),)),
        ):
            with pytest.raises(ExecutionRefusedError, match="compile.identifier"):
                compile_order_query(evil)

    @pytest.mark.parametrize(
        ("statement", "parameters", "reason"),
        [
            (
                "MATCH (o:SalesOrder) DETACH DELETE o RETURN o.order_id AS order_id LIMIT $probeLimit",
                {"probeLimit": 2},
                "plan.forbidden_clause",
            ),
            (
                "MATCH (o:SalesOrder) CALL db.labels() RETURN o.order_id AS order_id LIMIT $probeLimit",
                {"probeLimit": 2},
                "plan.forbidden_clause",
            ),
            (
                "USE neo4j MATCH (o:SalesOrder) RETURN o.order_id AS order_id LIMIT $probeLimit",
                {"probeLimit": 2},
                "plan.not_a_single_read",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id; MATCH (n) RETURN n",
                {"orderId": "O001"},
                "plan.multiple_statements",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o LIMIT $probeLimit",
                {"orderId": "O001", "probeLimit": 2},
                "plan.full_node_return",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN order_id AS order_id LIMIT $probeLimit",
                {"orderId": "O001", "probeLimit": 2},
                "plan.return_item",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id",
                {"orderId": "O001"},
                "plan.probe_limit_missing",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id LIMIT 2",
                {"orderId": "O001"},
                "plan.probe_limit_missing",
            ),
            (
                "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id LIMIT $probeLimit",
                {"orderId": "O001", "probeLimit": "2"},
                "plan.probe_limit_parameter",
            ),
        ],
    )
    def test_unaudited_statements_are_refused_and_never_reach_the_database(self, statement, parameters, reason):
        """No plan exists for the executor to run: the refusal is at the plan boundary."""
        driver = FakeDriver(business_rows=O001_ROWS)
        with pytest.raises(ExecutionRefusedError, match=reason):
            ControlledPlan(statement=statement, parameters=parameters, columns=("order_id",))
        assert driver.calls == []
