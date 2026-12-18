# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The request-time online checks: the read-endpoint guard and the declaration probe.

The guard accepts only a loopback ``/coa/query`` endpoint with server-side
credentials; anything a caller could smuggle — another host, a query string, a
userinfo, a redirect — is refused before any request leaves the process. The
probe asks the online graphs whether the lexicon's classes and properties are
still declared as the verified release shipped them; a missing graph, a moved
declaration or a changed range ends the request even on a hot cache, and the
deadline bounds the whole read.
"""

from __future__ import annotations

import time

import pytest
from coa_model_runtime import LocalControl
from coa_serve.tier2.cypher.model_reader import ModelUnavailableError
from coa_serve.tier2.cypher.online_check import (
    OnlineCheckError,
    declaration_queries,
    guard_read_endpoint,
    probe_declarations,
)

from .vs02_fixtures import (
    DOMAIN,
    NAMESPACE_ID,
    READ_ENDPOINT,
    RELEASE,
    bind,
    build_state,
    lexicon_bytes,
    probe_transport,
    reader,
)

pytestmark = pytest.mark.unit

_CREDENTIALS = {"COA_VS01_READER_USER": "coa-reader", "COA_VS01_READER_PASSWORD": "unit-test-reader"}
_ORDER = "https://example.org/sales#Order"


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch):
    for key, value in _CREDENTIALS.items():
        monkeypatch.setenv(key, value)


class TestEndpointGuard:
    def test_a_loopback_query_endpoint_with_credentials_is_accepted(self):
        guarded = guard_read_endpoint(READ_ENDPOINT, environ=_CREDENTIALS)
        assert (guarded.url, guarded.username, guarded.password) == (
            READ_ENDPOINT,
            "coa-reader",
            "unit-test-reader",
        )

    @pytest.mark.parametrize(
        ("url", "reason"),
        [
            ("http://10.0.0.5:3030/coa/query", "endpoint_not_loopback"),
            ("http://127.0.0.1:3030/coa/query;x=1", "endpoint_path"),
            ("http://127.0.0.1:3030/coa/sparql", "endpoint_path"),
            ("http://127.0.0.1:3030/coa/query?graph=sales", "endpoint_query"),
            ("http://127.0.0.1:3030/coa/query#frag", "endpoint_fragment"),
            ("http://coa-reader:pw@127.0.0.1:3030/coa/query", "endpoint_userinfo"),
            ("https://127.0.0.1:3030/coa/query", "endpoint_scheme"),
        ],
    )
    def test_every_smuggled_surface_is_refused(self, url, reason):
        with pytest.raises(OnlineCheckError) as caught:
            guard_read_endpoint(url, environ=_CREDENTIALS)
        assert caught.value.reason == reason

    @pytest.mark.parametrize("missing", ["COA_VS01_READER_USER", "COA_VS01_READER_PASSWORD"])
    def test_missing_server_side_credentials_refuse_before_any_request(self, missing):
        env = {key: value for key, value in _CREDENTIALS.items() if key != missing}
        with pytest.raises(OnlineCheckError) as caught:
            guard_read_endpoint(READ_ENDPOINT, environ=env)
        assert caught.value.reason == "reader_credentials_missing"


class TestDeclarationQueries:
    def test_each_term_produces_one_graph_scoped_ask(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER, "graph": "https://coa.local/retail/sales"}}}
        ((label, query),) = declaration_queries(lexicon)
        assert label == "订单"
        assert "ASK" in query and "GRAPH <https://coa.local/retail/sales>" in query
        assert f"<{_ORDER}> a owl:Class" in query

    def test_a_property_probes_kind_domain_and_range(self):
        lexicon = {
            "terms": {
                "金额": {
                    "kind": "property",
                    "iri": "https://example.org/sales#amount",
                    "graph": "https://coa.local/retail/sales",
                    "domain": _ORDER,
                    "range": "http://www.w3.org/2001/XMLSchema#integer",
                }
            }
        }
        ((_, query),) = declaration_queries(lexicon)
        assert f"<{_ORDER}-missing" not in query and "owl:DatatypeProperty" in query
        assert f"rdfs:domain <{_ORDER}>" in query
        assert "rdfs:range <http://www.w3.org/2001/XMLSchema#integer>" in query

    def test_terms_without_a_graph_are_never_probed(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER}}}
        assert declaration_queries(lexicon) == []


class TestProbe:
    def _endpoint(self):
        return guard_read_endpoint(READ_ENDPOINT, environ=_CREDENTIALS)

    def test_all_declarations_answered_ends_the_probe(self):
        probe_declarations(self._endpoint(), __import__("json").loads(lexicon_bytes()), transport=probe_transport())

    def test_a_missing_graph_is_a_refusal(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER, "graph": "https://coa.local/retail/sales"}}}
        with pytest.raises(OnlineCheckError) as caught:
            probe_declarations(self._endpoint(), lexicon, transport=probe_transport(fail_iris=(_ORDER,)))
        assert caught.value.reason == "declaration_missing:订单"

    def test_a_changed_property_range_is_a_refusal(self):
        amount = "https://example.org/sales#amount"
        lexicon = {
            "terms": {
                "金额": {
                    "kind": "property",
                    "iri": amount,
                    "graph": "g",
                    "domain": _ORDER,
                    "range": "http://www.w3.org/2001/XMLSchema#integer",
                }
            }
        }
        with pytest.raises(OnlineCheckError) as caught:
            probe_declarations(self._endpoint(), lexicon, transport=probe_transport(fail_iris=(amount,)))
        assert caught.value.reason == "declaration_missing:金额"

    def test_a_redirect_is_refused_without_following_it(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER, "graph": "https://coa.local/retail/sales"}}}
        with pytest.raises(OnlineCheckError) as caught:
            probe_declarations(self._endpoint(), lexicon, transport=probe_transport(redirect=True))
        assert caught.value.reason == "endpoint_redirect"

    def test_a_non_200_endpoint_is_refused(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER, "graph": "g"}}}
        with pytest.raises(OnlineCheckError) as caught:
            probe_declarations(self._endpoint(), lexicon, transport=probe_transport(status=503))
        assert caught.value.reason == "endpoint_status"

    def test_an_expired_deadline_never_probes(self):
        lexicon = {"terms": {"订单": {"kind": "class", "iri": _ORDER, "graph": "g"}}}
        with pytest.raises(OnlineCheckError) as caught:
            probe_declarations(self._endpoint(), lexicon, deadline=time.monotonic() - 1, transport=probe_transport())
        assert caught.value.reason == "deadline_exceeded"


class TestReaderIntegration:
    @pytest.fixture
    def bound(self, tmp_path):
        state = build_state(tmp_path)
        bind(state)
        return state

    def test_a_read_fails_when_the_online_declaration_disappeared(self, bound):
        instance = reader(bound, transport=probe_transport())
        assert instance.read(NAMESPACE_ID).release == RELEASE
        gone = reader(bound, transport=probe_transport(fail_iris=("https://example.org/sales#amount",)))
        with pytest.raises(ModelUnavailableError) as caught:
            gone.read(NAMESPACE_ID)
        assert caught.value.reason == "online:declaration_missing:金额"

    def test_a_hot_cache_still_probes_the_online_declarations(self, bound):
        instance = reader(bound, transport=probe_transport())
        assert instance.read(NAMESPACE_ID).release == RELEASE
        # Same reader, same cache: the second request re-probes and refuses —
        # the first probe whose query mentions the vanished IRI is the refusal.
        instance._probe_transport = probe_transport(fail_iris=(_ORDER,))
        with pytest.raises(ModelUnavailableError) as caught:
            instance.read(NAMESPACE_ID)
        assert caught.value.reason.startswith("online:declaration_missing:")

    def test_a_deployment_switch_invalidates_the_cached_model(self, bound):
        instance = reader(bound)
        assert instance.read(NAMESPACE_ID).release == RELEASE
        with LocalControl(bound["database"], admin_operators=frozenset({"vs02-test"})) as control:
            seq = control.active(DOMAIN).update_seq
            control.set_active(DOMAIN, RELEASE, expected_seq=seq, operator="vs02-test", read_endpoint=READ_ENDPOINT)
        with pytest.raises(ModelUnavailableError):
            instance.read(NAMESPACE_ID)

    def test_a_past_deadline_refuses_before_probing(self, bound):
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID, deadline=time.monotonic() - 1)
        assert caught.value.reason == "deadline_exceeded"

    def test_missing_credentials_refuse_without_a_network_call(self, bound, monkeypatch):
        monkeypatch.delenv("COA_VS01_READER_USER", raising=False)
        monkeypatch.delenv("COA_VS01_READER_PASSWORD", raising=False)
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID)
        assert caught.value.reason == "online:reader_credentials_missing"
