# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Object-property declaration checks are opt-in and fail closed."""

from urllib.parse import parse_qs

import httpx
import pytest
from coa_serve.tier2.cypher.online_check import GuardedEndpoint, OnlineCheckError
from coa_serve.tier2.cypher.relation_declarations import probe_relation_declarations, relation_declaration_queries

TERM = {
    "kind": "object_property",
    "iri": "https://example.org/sales#placed",
    "graph": "https://example.org/customer",
    "domain": "https://example.org/sales#Customer",
    "range": "https://example.org/sales#Order",
}
ENDPOINT = GuardedEndpoint("http://127.0.0.1:3030/coa/query", "reader", "test")


def lexicon(term=None):
    return {"domain": "retail", "release": "B", "terms": {"下单": dict(TERM if term is None else term)}}


def test_query_includes_graph_kind_and_both_endpoints():
    ((word, query),) = relation_declaration_queries(lexicon(), domain="retail", release="B")
    assert word == "下单"
    assert f"GRAPH <{TERM['graph']}>" in query
    assert f"<{TERM['iri']}> a owl:ObjectProperty" in query
    assert f"rdfs:domain <{TERM['domain']}>" in query
    assert f"rdfs:range <{TERM['range']}>" in query


@pytest.mark.parametrize("missing", ["iri", "graph", "domain", "range"])
def test_missing_fields_refused(missing):
    term = dict(TERM)
    term.pop(missing)
    with pytest.raises(OnlineCheckError):
        relation_declaration_queries(lexicon(term), domain="retail", release="B")


def test_invalid_scope_and_unsafe_iri_refused():
    with pytest.raises(OnlineCheckError):
        relation_declaration_queries(lexicon(), domain="other", release="B")
    term = dict(TERM, iri="https://example.org/x> } UNION { ?s ?p ?o")
    with pytest.raises(OnlineCheckError):
        relation_declaration_queries(lexicon(term), domain="retail", release="B")


@pytest.mark.parametrize("bad", [None, "graph", "domain", "range"])
def test_probe_accepts_only_matching_online_declaration(bad):
    def reply(request):
        query = parse_qs(request.content.decode())["query"][0]
        expected = dict(TERM)
        if bad:
            expected[bad] += "-changed"
        matched = (
            f"GRAPH <{expected['graph']}>" in query
            and f"<{expected['iri']}> a owl:ObjectProperty" in query
            and f"rdfs:domain <{expected['domain']}>" in query
            and f"rdfs:range <{expected['range']}>" in query
        )
        return httpx.Response(200, json={"boolean": matched})

    transport = httpx.MockTransport(reply)
    if bad:
        with pytest.raises(OnlineCheckError, match="declaration_missing"):
            probe_relation_declarations(ENDPOINT, lexicon(), domain="retail", release="B", transport=transport)
    else:
        probe_relation_declarations(ENDPOINT, lexicon(), domain="retail", release="B", transport=transport)
