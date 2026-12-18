# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bind the verified lexicon's business words to full IRIs and physical fields.

This is where a Chinese question meets the model group 2 verified: every word
the question uses is looked up in the release's zh-CN lexicon, carried to its
full ontology IRI, and only then — through the approved LPG mapping — to a
physical label and field. The lexicon never names a physical field itself, and
the binder never guesses: a word that does not resolve through exactly one
class or field is refused, not matched by similarity or field names.

The money contract lives here too. A lexicon property whose ontology range is
``xsd:integer`` is a monetary amount in this strategy, and it may only project
a schema field that is ``type=integer`` with an explicit ``unit=cent``. A
missing unit, a non-integer type or a floating-point range (``xsd:decimal``,
``xsd:double``) blocks the amount projection — the field name says nothing,
and no conversion is ever performed. The query path reads and returns integer
cents (O001 → 10000); presenting that as 100 元 is the Agent's display
convention (cents ÷ 100), never a value change inside this chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .model_reader import EffectiveModel

XSD = "http://www.w3.org/2001/XMLSchema#"
XSD_STRING = XSD + "string"
XSD_INTEGER = XSD + "integer"
XSD_DATE = XSD + "date"

# An ontology datatype range a mapped schema field can express.
_RANGE_TO_TYPE: dict[str, str] = {XSD_STRING: "string", XSD_INTEGER: "integer", XSD_DATE: "date"}

# A lexicon entry may carry exactly these keys. Anything else — above all a
# physical field or column name — mixes the business vocabulary into the
# physical layer, which the lexicon must never do.
_TERM_KEYS = frozenset({"kind", "iri", "graph", "domain", "range"})
_KINDS = frozenset({"class", "property"})


class TermBindingError(Exception):
    """A business word cannot be bound to the current model's terms.

    The reason is internal, for the log; an ambiguous binding carries
    ``ambiguous=True`` so the planner can ask for clarification instead of
    reporting the query inexpressible.
    """

    def __init__(self, reason: str, *, ambiguous: bool = False):
        """Record the internal reason and whether more than one term matched."""
        self.reason = reason
        self.ambiguous = ambiguous
        super().__init__(reason)


@dataclass(frozen=True)
class BoundClass:
    """A class word bound to its full IRI and physical node label."""

    word: str
    iri: str
    graph: str
    label: str


@dataclass(frozen=True)
class BoundField:
    """A property word bound to its full IRI and physical label and field."""

    word: str
    iri: str
    graph: str
    label: str
    field: str
    type: str
    unit: str | None


class TermBinder:
    """Binds lexicon words against one verified effective model."""

    def __init__(self, model: EffectiveModel):
        """Hold the model every binding is checked against."""
        self._model = model

    def terms(self) -> dict[str, Any]:
        """The lexicon's term entries, keyed by business word."""
        terms = self._model.lexicon.get("terms") if isinstance(self._model.lexicon, dict) else None
        return terms if isinstance(terms, dict) else {}

    def bind_class(self, word: str) -> BoundClass:
        """Bind a class word to its IRI and the one label mapped to that IRI.

        Raises:
            TermBindingError: The lexicon is out of scope, the word is unknown,
                the entry is not a class, no node maps the IRI (a deleted or
                withdrawn term), two nodes map it, or the declaration graph
                moved.
        """
        term = self._lexicon_term(word)
        if term.get("kind") != "class":
            raise TermBindingError(f"term.kind:{word}")
        iri, graph = term["iri"], term["graph"]
        matches = [label for label, node in self._model.mapping.nodes.items() if node.term.iri == iri]
        if not matches:
            raise TermBindingError(f"mapping.class_missing:{word}")
        if len(matches) > 1:
            raise TermBindingError(f"mapping.class_ambiguous:{word}", ambiguous=True)
        label = matches[0]
        if self._model.mapping.nodes[label].term.graph != graph:
            raise TermBindingError(f"term.graph_mismatch:{word}")
        if label not in self._model.schema.nodes:
            raise TermBindingError(f"schema.label_missing:{word}")
        return BoundClass(word=word, iri=iri, graph=graph, label=label)

    def bind_key(self, bound_class: BoundClass) -> BoundField:
        """Bind the class's business key to the order-number word.

        The single-key plan filters on the node's business key, so the key must
        be one field, declared as a string property the lexicon names — the
        physical key is only usable because the ontology recognizes it as the
        order number.

        Raises:
            TermBindingError: The node has no single key, the key is not
                mapped, no lexicon property names it, several do, or the
                binding is not a string field.
        """
        node_spec = self._model.schema.nodes[bound_class.label]
        if len(node_spec.key) != 1:
            raise TermBindingError(f"key.shape:{bound_class.label}")
        key_field = node_spec.key[0]
        node = self._model.mapping.nodes[bound_class.label]
        if key_field not in node.fields:
            raise TermBindingError(f"key.mapping_missing:{bound_class.label}")
        key_iri = node.fields[key_field].iri
        words = [
            word
            for word, term in self.terms().items()
            if isinstance(term, dict) and term.get("kind") == "property" and term.get("iri") == key_iri
        ]
        if not words:
            raise TermBindingError(f"key.lexicon_missing:{bound_class.label}")
        if len(words) > 1:
            raise TermBindingError(f"key.lexicon_ambiguous:{bound_class.label}", ambiguous=True)
        bound = self.bind_field(words[0], bound_class=bound_class)
        if bound.field != key_field:
            raise TermBindingError(f"key.field_mismatch:{bound_class.label}")
        if bound.type != "string":
            raise TermBindingError(f"key.type:{bound_class.label}")
        return bound

    def bind_field(self, word: str, *, bound_class: BoundClass) -> BoundField:
        """Bind a property word to its IRI and the one field mapped to it.

        Raises:
            TermBindingError: The lexicon is out of scope, the word is unknown
                or not a property of this class, no field maps the IRI (a
                deleted term), two fields map it, the declaration graph moved,
                the ontology range and the schema type disagree, or an
                integer-ranged (amount) term lacks the integer-cents contract.
        """
        term = self._lexicon_term(word)
        if term.get("kind") != "property":
            raise TermBindingError(f"term.kind:{word}")
        if term.get("domain") != bound_class.iri:
            raise TermBindingError(f"term.domain:{word}")
        node = self._model.mapping.nodes.get(bound_class.label)
        if node is None:
            raise TermBindingError(f"mapping.node_missing:{bound_class.label}")
        matches = [field for field, mapped in node.fields.items() if mapped.iri == term["iri"]]
        if not matches:
            raise TermBindingError(f"mapping.field_missing:{word}")
        if len(matches) > 1:
            raise TermBindingError(f"mapping.field_ambiguous:{word}", ambiguous=True)
        field = matches[0]
        if node.fields[field].graph != term["graph"]:
            raise TermBindingError(f"term.graph_mismatch:{word}")
        spec = self._model.schema.nodes[bound_class.label].fields.get(field)
        if spec is None:
            raise TermBindingError(f"schema.field_missing:{word}")

        ontology_type = _RANGE_TO_TYPE.get(term.get("range", ""))
        if ontology_type is None:
            # e.g. xsd:decimal — a floating-point amount this strategy cannot serve.
            raise TermBindingError(f"term.range_unsupported:{word}")
        if spec.type != ontology_type:
            raise TermBindingError(f"field.type_mismatch:{word}")
        if term.get("range") == XSD_INTEGER and spec.unit != "cent":
            # The amount contract: integer cents, declared — never inferred
            # from a field name, never converted from another unit.
            raise TermBindingError(f"field.unit_missing:{word}")
        return BoundField(
            word=word,
            iri=term["iri"],
            graph=term["graph"],
            label=bound_class.label,
            field=field,
            type=spec.type,
            unit=spec.unit,
        )

    def _lexicon_term(self, word: str) -> dict[str, Any]:
        """The lexicon entry for ``word``, after the scope and shape checks.

        Raises:
            TermBindingError: The lexicon belongs to another domain or
                release, the word is missing, or the entry carries keys
                outside the vocabulary (a physical field above all).
        """
        lexicon = self._model.lexicon
        if (
            not isinstance(lexicon, dict)
            or lexicon.get("domain") != self._model.domain
            or lexicon.get("release") != self._model.release
        ):
            raise TermBindingError("lexicon.scope")
        term = self.terms().get(word)
        if not isinstance(term, dict):
            raise TermBindingError(f"term.missing:{word}")
        extra = set(term) - _TERM_KEYS
        if extra:
            raise TermBindingError(f"term.unexpected_keys:{word}")
        kind, iri, graph = term.get("kind"), term.get("iri"), term.get("graph")
        if kind not in _KINDS or not isinstance(iri, str) or not isinstance(graph, str):
            raise TermBindingError(f"term.shape:{word}")
        return term
