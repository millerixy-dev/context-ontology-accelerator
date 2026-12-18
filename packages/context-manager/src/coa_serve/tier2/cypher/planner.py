# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The single-key semantic plan: one order, one question, no dropped conditions.

A rule-based reader consumes a zh-CN question about a single order. It
recognizes the order word, exactly one order number in the S2 key format
(``O`` plus digits) and the requested property words from the verified
lexicon — and it must consume the *whole* question: after the structural
words are removed, any residual content means the question asks for something
this strategy does not support (an extra condition, a relationship, an
aggregation), and the answer is a refusal, never a query with conditions
quietly dropped.

A missing order number, several candidate numbers or one word that binds to
several visible terms is a request for clarification when the caller allows
it, and inexpressible otherwise — in both cases no graph query runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .terms import BoundClass, BoundField, TermBinder, TermBindingError


class PlanNotExpressibleError(Exception):
    """The question cannot be answered by this strategy; nothing is executed.

    The reason is internal, for the log and the audit record.
    """

    def __init__(self, reason: str):
        """Record the internal reason."""
        self.reason = reason
        super().__init__(reason)


class PlanNeedsClarificationError(Exception):
    """The question is one small step from a plan: ask, do not guess.

    Raised for a missing order number, several candidate numbers or an
    ambiguous term — only when the caller allows clarification. A refusal to
    clarify turns the same situations into :class:`PlanNotExpressibleError`;
    either way no graph query runs.
    """

    def __init__(self, detail: str):
        """Record what the clarification should ask about."""
        self.detail = detail
        super().__init__(detail)


# The S2 business key format: "O" followed by digits. Anything else that looks
# like an identifier stays in the question as residual content — identifiers
# are never guessed or normalized into this shape.
_ORDER_ID = re.compile(r"[Oo]\d{3,}")

_PUNCTUATION = "？！?。，,、；;：:…·（）()「」【】《》\u3000"

# Structural words a question may carry without changing what it asks:
# request verbs, connectors between projected properties and question tails.
# Longest first, so "想知道" is consumed before "知道".
_STRUCTURAL = tuple(
    sorted(
        {
            "我想知道",
            "想知道",
            "告诉我",
            "请问",
            "查一下",
            "看一下",
            "帮我查",
            "帮我看",
            "帮忙",
            "查询",
            "看看",
            "一下",
            "帮我",
            "麻烦",
            "我想",
            "知道",
            "以及",
            "还是",
            "或者",
            "什么",
            "多少",
            "和",
            "与",
            "及",
            "或",
            "呢",
            "吧",
            "吗",
            "啊",
            "的",
            "是",
            "有",
            "请",
        },
        key=len,
        reverse=True,
    )
)


@dataclass(frozen=True)
class SemanticPlan:
    """One bound question: a class, its business key, one value, projections.

    The only condition is the equality on ``order_id`` — asking for the
    payment status never implies a payment filter, and no condition from the
    question is ever dropped. The amount, when projected, is integer cents;
    presenting 10000 as 100 元 is the Agent's display convention, not a value
    this plan carries.
    """

    order_class: BoundClass
    key: BoundField
    order_id: str
    projection: tuple[BoundField, ...]


def plan_order_question(
    question: str,
    binder: TermBinder,
    *,
    allow_clarification: bool = True,
) -> SemanticPlan:
    """Read one zh-CN question into a single-key semantic plan.

    Args:
        question: The analyst's question, in the controlled vocabulary.
        binder: The term binder over the request's verified model.
        allow_clarification: Whether an incomplete or ambiguous question may
            be answered with a clarification request instead of a refusal.

    Raises:
        PlanNeedsClarificationError: A missing order number, several candidate
            numbers or an ambiguous term, with clarification allowed.
        PlanNotExpressibleError: Unsupported content — an extra condition, a
            relationship, an aggregation, no requested property, no class
            word, or the incomplete/ambiguous cases without clarification.
        TermBindingError: The model itself cannot support the question's
            terms (out-of-scope lexicon, deleted or moved terms, a missing
            money unit).

    """
    if not isinstance(question, str):
        raise PlanNotExpressibleError("question.not_text")

    text = "".join(character for character in question if character not in _PUNCTUATION)
    order_ids = _ORDER_ID.findall(text)
    for match in _ORDER_ID.finditer(text):
        text = text.replace(match.group(0), " ")

    terms = binder.terms()
    found: list[str] = []
    for word in sorted(terms, key=len, reverse=True):
        if word in text:
            text = text.replace(word, " ")
            found.append(word)

    for token in _STRUCTURAL:
        text = text.replace(token, "")
    if text.replace(" ", ""):
        # Something in the question is not part of the controlled question
        # shape. The question is refused whole — never answered with the
        # recognized half of it.
        raise PlanNotExpressibleError("question.unrecognized_content")

    class_words = [word for word in found if isinstance(terms.get(word), dict) and terms[word].get("kind") == "class"]
    property_words = [
        word for word in found if isinstance(terms.get(word), dict) and terms[word].get("kind") == "property"
    ]
    if len(class_words) != 1:
        raise PlanNotExpressibleError("question.class_binding")
    if not property_words:
        raise PlanNotExpressibleError("question.no_property")

    distinct_ids = list(dict.fromkeys(order_ids))
    if len(distinct_ids) != 1:
        detail = "order_id" if not distinct_ids else "order_id_candidates"
        if allow_clarification:
            raise PlanNeedsClarificationError(detail)
        raise PlanNotExpressibleError(f"question.{detail}")

    try:
        bound_class = binder.bind_class(class_words[0])
        key = binder.bind_key(bound_class)
        projection = tuple(binder.bind_field(word, bound_class=bound_class) for word in sorted(property_words))
    except TermBindingError as error:
        if error.ambiguous:
            if allow_clarification:
                raise PlanNeedsClarificationError(error.reason) from error
            raise PlanNotExpressibleError(f"term.ambiguous:{error.reason}") from error
        raise
    return SemanticPlan(order_class=bound_class, key=key, order_id=distinct_ids[0], projection=projection)
