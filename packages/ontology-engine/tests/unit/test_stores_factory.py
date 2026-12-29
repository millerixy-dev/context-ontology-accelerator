# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The backend factory: the ttl_only graph slot refuses graph work loudly and reports its capability."""

from __future__ import annotations

import pytest
from coa_ontology.stores import factory
from coa_ontology.stores.base import GraphStore, GraphStoreUnavailable
from coa_ontology.stores.opensearch_vector import OpenSearchVectorStore

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_cache():
    factory._store_cache.clear()
    yield
    factory._store_cache.clear()


def test_ttl_only_serves_an_open_graph_stub(monkeypatch):
    monkeypatch.setenv("WORKBENCH_BACKEND", "ttl_only")
    graph, vector = factory.build_stores("ns-1")
    assert isinstance(graph, factory.TtlOnlyGraphStore)
    assert isinstance(vector, OpenSearchVectorStore)
    assert not factory.graph_store_enabled()
    with pytest.raises(GraphStoreUnavailable, match="ttl_only"):
        graph.health_check()
    cached = factory.build_stores("ns-1")
    assert cached[0] is graph and cached[1] is vector  # the pair is cached per namespace


def test_the_stub_matches_the_graph_store_protocol():
    assert isinstance(factory.TtlOnlyGraphStore(), GraphStore)


def test_graph_backends_report_the_capability(monkeypatch):
    monkeypatch.delenv("WORKBENCH_BACKEND", raising=False)
    assert factory.graph_store_enabled()
    monkeypatch.setenv("WORKBENCH_BACKEND", "opensearch_neptune")
    assert factory.graph_store_enabled()
    monkeypatch.setenv("WORKBENCH_BACKEND", "TTL_ONLY")
    assert not factory.graph_store_enabled()  # the value is read case-insensitively


def test_an_unknown_backend_names_the_valid_values(monkeypatch):
    monkeypatch.setenv("WORKBENCH_BACKEND", "s3")
    with pytest.raises(ValueError, match="ttl_only"):
        factory.build_stores("ns-2")
