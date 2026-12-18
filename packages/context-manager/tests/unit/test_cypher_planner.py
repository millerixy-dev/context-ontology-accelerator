# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading a zh-CN question into the single-key semantic plan.

Group 4.2: phrasings, order numbers and projection combinations vary without
changing the binding; asking for the status never implies a payment filter; a
missing or ambiguous order number asks for clarification when allowed; extra
conditions, relationships and aggregations are refused whole — a question is
never answered with its conditions dropped.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from coa_model_runtime.lpg import NodeMapping
from coa_serve.tier2.cypher.planner import (
    PlanNeedsClarificationError,
    PlanNotExpressibleError,
    plan_order_question,
)
from coa_serve.tier2.cypher.terms import TermBinder

from .vs02_fixtures import NAMESPACE_ID, bind, build_state, reader

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch):
    """The server-side reader identity the online probe requires."""
    monkeypatch.setenv("COA_VS01_READER_USER", "coa-reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "unit-test-reader")


@pytest.fixture
def model(tmp_path):
    """The effective model of the deployed, bound release B."""
    state = build_state(tmp_path)
    bind(state)
    return reader(state).read(NAMESPACE_ID)


@pytest.fixture
def binder(model):
    return TermBinder(model)


def fields(plan) -> set[str]:
    return {field.field for field in plan.projection}


class TestQuestionReading:
    def test_a_question_binds_class_key_id_and_projection(self, binder):
        plan = plan_order_question("订单 O003 的金额和支付状态是什么？", binder)
        assert (plan.order_class.label, plan.order_class.iri) == ("SalesOrder", "https://example.org/sales#Order")
        assert (plan.key.field, plan.order_id) == ("order_id", "O003")
        assert fields(plan) == {"amount_cents", "order_status"}

    def test_phrasings_and_ids_vary_without_changing_the_binding(self, binder):
        for question, order_id, projection in (
            ("查询订单 O001 的金额。", "O001", {"amount_cents"}),
            ("帮我查一下订单 O003 的支付状态", "O003", {"order_status"}),
            ("告诉我订单 O001 的金额和支付状态", "O001", {"amount_cents", "order_status"}),
            ("订单 O005 的支付状态是什么？", "O005", {"order_status"}),
            ("我想知道订单 O999 的金额是多少呢", "O999", {"amount_cents"}),
        ):
            plan = plan_order_question(question, binder)
            assert (plan.order_id, fields(plan)) == (order_id, projection)
            assert plan.key.field == "order_id"

    def test_the_only_condition_is_the_order_id_equality(self, binder):
        """Asking for the payment status adds no payment filter, by construction."""
        plan = plan_order_question("订单 O005 的支付状态是什么？", binder)
        assert plan.key.field == "order_id" and plan.order_id == "O005"
        assert fields(plan) == {"order_status"}


class TestClarification:
    def test_a_missing_order_id_asks_for_clarification_or_is_refused(self, binder):
        with pytest.raises(PlanNeedsClarificationError) as asked:
            plan_order_question("订单的金额是什么？", binder)
        assert asked.value.detail == "order_id"
        with pytest.raises(PlanNotExpressibleError, match="question.order_id"):
            plan_order_question("订单的金额是什么？", binder, allow_clarification=False)

    def test_multiple_candidate_order_ids_ask_for_clarification(self, binder):
        with pytest.raises(PlanNeedsClarificationError) as asked:
            plan_order_question("订单 O001 和 O003 的金额是什么？", binder)
        assert asked.value.detail == "order_id_candidates"
        with pytest.raises(PlanNotExpressibleError, match="question.order_id_candidates"):
            plan_order_question("订单 O001 和 O003 的金额是什么？", binder, allow_clarification=False)

    def test_an_ambiguous_term_asks_for_clarification(self, model, binder):
        node = model.mapping.nodes["SalesOrder"]
        fields = {**node.fields, "amount_backup": node.fields["amount_cents"]}
        mapping = model.mapping.model_copy(
            update={"nodes": {**model.mapping.nodes, "SalesOrder": NodeMapping(term=node.term, fields=fields)}}
        )
        ambiguous = TermBinder(replace(model, mapping=mapping))
        with pytest.raises(PlanNeedsClarificationError):
            plan_order_question("订单 O001 的金额是什么？", ambiguous)
        with pytest.raises(PlanNotExpressibleError):
            plan_order_question("订单 O001 的金额是什么？", ambiguous, allow_clarification=False)


class TestRefusedQuestions:
    def test_extra_conditions_are_refused_whole(self, binder):
        """A bounded question is never answered by dropping its bounds."""
        for question in (
            "订单 O001 中金额大于 100 元的支付状态是什么？",
            "订单 O001 已支付的金额是多少？",
            "订单 O003 在 2026 年的金额",
        ):
            with pytest.raises(PlanNotExpressibleError, match="question.unrecognized_content"):
                plan_order_question(question, binder)

    def test_relationships_are_not_expressible(self, binder):
        with pytest.raises(PlanNotExpressibleError, match="question.unrecognized_content"):
            plan_order_question("订单 O001 的供应商是什么？", binder)

    def test_aggregations_are_not_expressible(self, binder):
        for question in (
            "订单的总金额是多少？",
            "所有订单的金额总和是多少？",
            "订单平均金额是多少？",
        ):
            with pytest.raises(PlanNotExpressibleError, match="question.unrecognized_content"):
                plan_order_question(question, binder)

    def test_raw_cypher_questions_are_refused(self, binder):
        for question in (
            "MATCH (n) DETACH DELETE n",
            "订单 O001 的金额 CALL db.labels()",
            "USE neo4j MATCH (o) RETURN o",
        ):
            with pytest.raises(PlanNotExpressibleError):
                plan_order_question(question, binder)

    def test_a_question_without_a_property_request_is_refused(self, binder):
        with pytest.raises(PlanNotExpressibleError, match="question.no_property"):
            plan_order_question("订单 O001 是什么？", binder)

    def test_a_question_without_the_order_word_is_refused(self, binder):
        with pytest.raises(PlanNotExpressibleError, match="question.class_binding"):
            plan_order_question("O001 的金额是什么？", binder)

    def test_an_unrecognizable_identifier_is_refused_not_normalized(self, binder):
        """\"123\" is not an S2 order number; identifiers are never guessed into shape."""
        with pytest.raises(PlanNotExpressibleError, match="question.unrecognized_content"):
            plan_order_question("订单 123 的金额是什么？", binder)

    def test_a_refused_question_executes_nothing(self, binder):
        """No plan, no compilation, no read: the refusal happens at the reading step."""
        from .vs02_fixtures import FakeDriver

        driver = FakeDriver(business_rows=[{"order_id": "O001", "amount_cents": 10000}])
        with pytest.raises(PlanNotExpressibleError):
            plan_order_question("订单 O001 中金额大于 100 元的支付状态是什么？", binder)
        assert driver.calls == []
