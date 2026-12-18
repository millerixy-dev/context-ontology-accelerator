# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Binding the verified zh-CN lexicon to the sales-v2 terms and S2 fields.

Group 4.1 and 4.3: every business word resolves through the release's lexicon
to a full ontology IRI, and only then through the approved mapping to a
physical label and field. A deleted term, an out-of-scope lexicon, an entry
that names a physical field, a moved declaration or an ambiguous binding stops
the binding. The amount additionally requires an integer field with an
explicit ``unit=cent`` — no name inference, no conversion, no floats.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from coa_model_runtime.lpg import FieldSpec, NodeMapping, NodeSpec
from coa_serve.tier2.cypher.model_reader import ModelUnavailableError
from coa_serve.tier2.cypher.terms import TermBinder, TermBindingError
from pydantic import ValidationError

from .vs02_fixtures import (
    DOMAIN,
    NAMESPACE_ID,
    RELEASE,
    bind,
    build_state,
    reader,
)

pytestmark = pytest.mark.unit

EX = "https://example.org/sales#"
SALES_GRAPH = "https://coa.local/retail/sales"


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


def binder_for(model) -> TermBinder:
    return TermBinder(model)


class TestFullIriBinding:
    def test_the_four_business_words_bind_to_sales_v2(self, model):
        binder = binder_for(model)
        bound_class = binder.bind_class("订单")
        assert (bound_class.iri, bound_class.graph, bound_class.label) == (EX + "Order", SALES_GRAPH, "SalesOrder")

        key = binder.bind_key(bound_class)
        assert (key.iri, key.field, key.type) == (EX + "orderId", "order_id", "string")

        amount = binder.bind_field("金额", bound_class=bound_class)
        assert (amount.iri, amount.field) == (EX + "amount", "amount_cents")
        assert (amount.type, amount.unit) == ("integer", "cent")

        status = binder.bind_field("支付状态", bound_class=bound_class)
        assert (status.iri, status.field, status.type, status.unit) == (EX + "status", "order_status", "string", None)

    def test_a_word_without_a_lexicon_term_is_refused(self, model):
        binder = binder_for(model)
        with pytest.raises(TermBindingError, match=r"term.missing:"):
            binder.bind_class("产品")

    def test_a_term_deleted_from_the_mapping_is_refused(self, model):
        """The word exists, but release B's mapping no longer maps its IRI."""
        node = model.mapping.nodes["SalesOrder"]
        fields = {name: term for name, term in node.fields.items() if name != "amount_cents"}
        mapping = model.mapping.model_copy(
            update={"nodes": {**model.mapping.nodes, "SalesOrder": NodeMapping(term=node.term, fields=fields)}}
        )
        binder = binder_for(replace(model, mapping=mapping))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError, match=r"mapping.field_missing:金额"):
            binder.bind_field("金额", bound_class=bound_class)

    def test_a_lexicon_from_another_domain_or_release_is_refused(self, model):
        for scope in ({"domain": "wholesale"}, {"release": "C"}):
            binder = binder_for(replace(model, lexicon={**model.lexicon, **scope}))
            with pytest.raises(TermBindingError, match="lexicon.scope"):
                binder.bind_class("订单")

    def test_a_lexicon_entry_cannot_specify_physical_fields(self, model):
        terms = {**model.lexicon["terms"], "金额": {**model.lexicon["terms"]["金额"], "field": "amount_cents"}}
        binder = binder_for(replace(model, lexicon={**model.lexicon, "terms": terms}))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError, match=r"term.unexpected_keys:金额"):
            binder.bind_field("金额", bound_class=bound_class)

    def test_a_moved_declaration_graph_is_refused(self, model):
        """A term whose declaration lives in another graph is withdrawn, not substituted."""
        terms = {
            **model.lexicon["terms"],
            "金额": {**model.lexicon["terms"]["金额"], "graph": "https://coa.local/retail/customer"},
        }
        binder = binder_for(replace(model, lexicon={**model.lexicon, "terms": terms}))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError, match=r"term.graph_mismatch:金额"):
            binder.bind_field("金额", bound_class=bound_class)

    def test_two_fields_for_one_term_are_ambiguous(self, model):
        node = model.mapping.nodes["SalesOrder"]
        fields = {**node.fields, "amount_backup": node.fields["amount_cents"]}
        mapping = model.mapping.model_copy(
            update={"nodes": {**model.mapping.nodes, "SalesOrder": NodeMapping(term=node.term, fields=fields)}}
        )
        binder = binder_for(replace(model, mapping=mapping))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError) as caught:
            binder.bind_field("金额", bound_class=bound_class)
        assert caught.value.ambiguous

    def test_two_labels_for_one_class_term_are_ambiguous(self, model):
        sales = model.mapping.nodes["SalesOrder"]
        mapping = model.mapping.model_copy(
            update={"nodes": {**model.mapping.nodes, "Order2": NodeMapping(term=sales.term, fields=dict(sales.fields))}}
        )
        binder = binder_for(replace(model, mapping=mapping))
        with pytest.raises(TermBindingError) as caught:
            binder.bind_class("订单")
        assert caught.value.ambiguous

    def test_a_label_without_a_schema_node_is_refused(self, model):
        """The mapping names a label the schema does not carry: stop, do not improvise."""
        schema = model.schema.model_copy(
            update={"nodes": {name: spec for name, spec in model.schema.nodes.items() if name != "SalesOrder"}}
        )
        binder = binder_for(replace(model, schema=schema))
        with pytest.raises(TermBindingError, match=r"schema.label_missing:订单"):
            binder.bind_class("订单")

    def test_a_tampered_release_stops_the_model_before_any_binding(self, tmp_path, monkeypatch):
        """Broken release bytes end the read: there is no model left to bind from."""
        state = build_state(tmp_path)
        bind(state)
        lexicon_path = state["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / "query-lexicon.json"
        lexicon_path.write_bytes(lexicon_path.read_bytes() + b" ")
        with pytest.raises(ModelUnavailableError):
            reader(state).read(NAMESPACE_ID)


class TestAmountUnitContract:
    def test_an_amount_without_an_explicit_unit_cannot_be_projected(self, model):
        schema = _schema_with_amount(model, FieldSpec(type="integer"))
        binder = binder_for(replace(model, schema=schema))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError, match=r"field.unit_missing:金额"):
            binder.bind_field("金额", bound_class=bound_class)
        # The status keeps binding: the unit defect blocks amounts, not the model.
        assert binder.bind_field("支付状态", bound_class=bound_class).field == "order_status"

    def test_a_non_integer_amount_field_is_refused(self, model):
        schema = _schema_with_amount(model, FieldSpec(type="string"))
        binder = binder_for(replace(model, schema=schema))
        bound_class = binder.bind_class("订单")
        with pytest.raises(TermBindingError, match=r"field.type_mismatch:金额"):
            binder.bind_field("金额", bound_class=bound_class)

    def test_a_floating_point_amount_range_is_refused(self, model):
        for floating in ("decimal", "double"):
            range_iri = f"http://www.w3.org/2001/XMLSchema#{floating}"
            terms = {**model.lexicon["terms"], "金额": {**model.lexicon["terms"]["金额"], "range": range_iri}}
            binder = binder_for(replace(model, lexicon={**model.lexicon, "terms": terms}))
            bound_class = binder.bind_class("订单")
            with pytest.raises(TermBindingError, match=r"term.range_unsupported:金额"):
                binder.bind_field("金额", bound_class=bound_class)

    def test_a_wrong_unit_is_refused_by_the_field_contract_itself(self):
        with pytest.raises(ValidationError):
            FieldSpec(type="integer", unit="yuan")

    def test_the_amount_is_integer_cents_with_a_display_convention(self, model):
        """O001 reads 10000 integer cents; presenting 100 元 is display-only (÷100)."""
        binder = binder_for(model)
        bound_class = binder.bind_class("订单")
        amount = binder.bind_field("金额", bound_class=bound_class)
        assert (amount.type, amount.unit) == ("integer", "cent")
        assert 10000 // 100 == 100  # the Agent's display convention, never a query-side conversion


def _schema_with_amount(model, spec: FieldSpec):
    """The model's schema with the amount field's spec replaced."""
    node = model.schema.nodes["SalesOrder"]
    fields = {**node.fields, "amount_cents": spec}
    schema = model.schema.model_copy(
        update={"nodes": {**model.schema.nodes, "SalesOrder": NodeSpec(key=node.key, fields=fields)}}
    )
    return schema


class TestKeyBinding:
    def test_the_key_is_the_lexicons_order_number_word(self, model):
        binder = binder_for(model)
        key = binder.bind_key(binder.bind_class("订单"))
        assert (key.word, key.field, key.iri) == ("订单号", "order_id", EX + "orderId")

    def test_a_multi_field_key_is_refused(self, model):
        node = model.schema.nodes["SalesOrder"]
        multi_key = NodeSpec(key=("order_id", "region"), fields=node.fields)
        schema = model.schema.model_copy(update={"nodes": {**model.schema.nodes, "SalesOrder": multi_key}})
        binder = binder_for(replace(model, schema=schema))
        with pytest.raises(TermBindingError, match=r"key.shape:SalesOrder"):
            binder.bind_key(binder.bind_class("订单"))

    def test_a_key_the_lexicon_does_not_name_is_refused(self, model):
        """The physical key must be the ontology's order number — not any indexed string."""
        terms = {word: term for word, term in model.lexicon["terms"].items() if word != "订单号"}
        binder = binder_for(replace(model, lexicon={**model.lexicon, "terms": terms}))
        with pytest.raises(TermBindingError, match=r"key.lexicon_missing:SalesOrder"):
            binder.bind_key(binder.bind_class("订单"))
