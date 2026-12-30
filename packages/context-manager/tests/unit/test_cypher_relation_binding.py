# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Relationship binding uses the released ontology mapping and graph schema."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from coa_model_runtime.lpg import GraphSchema, OntologyMapping
from coa_serve.tier2.cypher.relation_binding import bind_relation
from coa_serve.tier2.cypher.terms import BoundClass, TermBindingError

from .test_cypher_relation_declarations import TERM, lexicon

ROOT = Path(__file__).resolve().parents[4] / "deploy/macos/vs01/s2"
SOURCE = BoundClass(word="客户", iri=TERM["domain"], graph=TERM["graph"], label="Customer")
TARGET = BoundClass(word="订单", iri=TERM["range"], graph="https://coa.local/retail/sales", label="SalesOrder")


def model():
    vocabulary = lexicon(dict(TERM, graph="https://coa.local/retail/customer"))
    return SimpleNamespace(
        domain="retail",
        release="B",
        lexicon=vocabulary,
        schema=GraphSchema.model_validate_json((ROOT / "lpg-schema.json").read_bytes()),
        mapping=OntologyMapping.model_validate_json((ROOT / "lpg-mapping.json").read_bytes()),
    )


def test_relation_resolves_edge_and_direction_from_schema():
    result = bind_relation(model(), "下单", SOURCE, TARGET)
    assert (result.edge, result.source, result.target) == ("PLACED", "Customer", "SalesOrder")


def test_swapped_domain_and_range_are_refused():
    with pytest.raises(TermBindingError, match="domain_range"):
        bind_relation(model(), "下单", TARGET, SOURCE)


def test_graph_and_unknown_relationship_are_refused():
    instance = model()
    instance.lexicon["terms"]["下单"]["graph"] = "https://example.org/wrong"
    with pytest.raises(TermBindingError, match="relation.graph"):
        bind_relation(instance, "下单", SOURCE, TARGET)
    with pytest.raises(TermBindingError, match="relation.missing"):
        bind_relation(model(), "不存在", SOURCE, TARGET)


def test_wrong_direction_in_schema_is_refused():
    instance = model()
    altered = instance.schema.model_dump()
    altered["relationships"]["PLACED"]["source"] = "SalesOrder"
    instance.schema = GraphSchema.model_validate(altered)
    with pytest.raises(TermBindingError, match="direction"):
        bind_relation(instance, "下单", SOURCE, TARGET)
