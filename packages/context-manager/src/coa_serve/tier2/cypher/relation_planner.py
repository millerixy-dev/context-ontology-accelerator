# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Plan complete, configured relationship questions against one model snapshot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .planner import PlanNotExpressibleError
from .relation_binding import BoundRelation, bind_relation
from .terms import BoundClass, BoundField, TermBinder, TermBindingError

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_TYPES = {
    "http://www.w3.org/2001/XMLSchema#string": "string",
    "http://www.w3.org/2001/XMLSchema#integer": "integer",
    "http://www.w3.org/2001/XMLSchema#date": "date",
}


@dataclass(frozen=True)
class RelationPlan:
    """Bound graph path, exact filter and requested output fields."""

    start: BoundClass
    key: BoundField
    value: str
    nodes: tuple[BoundClass, ...]
    edges: tuple[BoundRelation, ...]
    projection: tuple[BoundField, ...]


def _field(model: Any, binder: TermBinder, word: str, node: BoundClass) -> BoundField:
    """Resolve a data property while allowing non-monetary integer fields."""
    term = binder.terms().get(word)
    if not isinstance(term, dict) or set(term) != {"kind", "iri", "graph", "domain", "range"}:
        raise TermBindingError(f"relation.field_shape:{word}")
    if term["kind"] != "property" or term["domain"] != node.iri:
        raise TermBindingError(f"relation.field_domain:{word}")
    mapping = model.mapping.nodes.get(node.label)
    schema = model.schema.nodes.get(node.label)
    if mapping is None or schema is None:
        raise TermBindingError(f"relation.node_missing:{word}")
    matches = [name for name, item in mapping.fields.items() if item.iri == term["iri"]]
    if len(matches) != 1:
        raise TermBindingError(f"relation.field_mapping:{word}", ambiguous=len(matches) > 1)
    name = matches[0]
    spec = schema.fields.get(name)
    expected_type = _TYPES.get(term["range"])
    if mapping.fields[name].graph != term["graph"] or spec is None or spec.type != expected_type:
        raise TermBindingError(f"relation.field_mismatch:{word}")
    return BoundField(word, term["iri"], term["graph"], node.label, name, spec.type, spec.unit)


def plan_relation_question(question: str, model: Any) -> RelationPlan:
    """Match exactly one reviewed question pattern without dropping conditions."""
    patterns = model.lexicon.get("relation_queries") if isinstance(model.lexicon, dict) else None
    if not isinstance(question, str) or not isinstance(patterns, list):
        raise PlanNotExpressibleError("relation.patterns_missing")
    text = question.strip().rstrip("?？").strip()
    matches: list[tuple[dict[str, Any], str]] = []
    for pattern in patterns:
        if not isinstance(pattern, dict):
            raise TermBindingError("relation.pattern_shape")
        prefix, suffix = pattern.get("prefix"), pattern.get("suffix")
        if not isinstance(prefix, str) or not prefix or not isinstance(suffix, str) or not suffix:
            raise TermBindingError("relation.pattern_shape")
        if text.startswith(prefix) and text.endswith(suffix) and len(text) >= len(prefix) + len(suffix):
            value = text[len(prefix) : len(text) - len(suffix)].strip()
            if _IDENTIFIER.fullmatch(value):
                matches.append((pattern, value))
    if len(matches) != 1:
        raise PlanNotExpressibleError("relation.unrecognized_or_ambiguous")
    pattern, value = matches[0]
    if set(pattern) != {"prefix", "suffix", "start", "path", "projection"}:
        raise TermBindingError("relation.pattern_keys")
    path, projection = pattern["path"], pattern["projection"]
    if not isinstance(path, list) or not 1 <= len(path) <= 2 or not isinstance(projection, list) or not projection:
        raise TermBindingError("relation.pattern_path")
    binder = TermBinder(model)
    start = binder.bind_class(pattern["start"])
    key = binder.bind_key(start)
    nodes = [start]
    edges = []
    for step in path:
        if not isinstance(step, dict) or set(step) != {"relation", "target"}:
            raise TermBindingError("relation.pattern_step")
        node = binder.bind_class(step["target"])
        edges.append(bind_relation(model, step["relation"], nodes[-1], node))
        nodes.append(node)
    if len({node.label for node in nodes}) != len(nodes):
        raise TermBindingError("relation.repeated_class")
    fields = []
    for item in projection:
        if not isinstance(item, dict) or set(item) != {"class", "property"}:
            raise TermBindingError("relation.pattern_projection")
        node_matches = [node for node in nodes if node.word == item["class"]]
        if len(node_matches) != 1:
            raise TermBindingError("relation.projection_class")
        fields.append(_field(model, binder, item["property"], node_matches[0]))
    if len({(field.label, field.field) for field in fields}) != len(fields):
        raise TermBindingError("relation.projection_duplicate")
    return RelationPlan(start, key, value, tuple(nodes), tuple(edges), tuple(fields))
