# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bind a relation vocabulary entry to the verified ontology and graph schema."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .online_check import OnlineCheckError
from .relation_declarations import relation_declaration_queries
from .terms import BoundClass, TermBindingError


@dataclass(frozen=True)
class BoundRelation:
    """A named ontology relation with its verified graph edge and direction."""

    word: str
    iri: str
    graph: str
    edge: str
    source: str
    target: str


def bind_relation(model: Any, word: str, source: BoundClass, target: BoundClass) -> BoundRelation:
    """Resolve exactly one mapped relationship for two already bound classes."""
    try:
        relation_declaration_queries(model.lexicon, domain=model.domain, release=model.release)
    except OnlineCheckError as error:
        raise TermBindingError(f"relation.vocabulary:{error.reason}") from error
    terms = model.lexicon["terms"]
    term = terms.get(word)
    if not isinstance(term, dict) or term.get("kind") != "object_property":
        raise TermBindingError(f"relation.missing:{word}")
    if term.get("domain") != source.iri or term.get("range") != target.iri:
        raise TermBindingError(f"relation.domain_range:{word}")
    matches = [edge for edge, mapped in model.mapping.relationships.items() if mapped.iri == term["iri"]]
    if len(matches) != 1:
        raise TermBindingError(f"relation.mapping:{word}", ambiguous=len(matches) > 1)
    edge = matches[0]
    if model.mapping.relationships[edge].graph != term["graph"]:
        raise TermBindingError(f"relation.graph:{word}")
    spec = model.schema.relationships.get(edge)
    if spec is None or spec.source != source.label or spec.target != target.label:
        raise TermBindingError(f"relation.direction:{word}")
    return BoundRelation(word, term["iri"], term["graph"], edge, source.label, target.label)
