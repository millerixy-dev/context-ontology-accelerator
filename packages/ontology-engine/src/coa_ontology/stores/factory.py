# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Backend factory.

Construct a ``(GraphStore, VectorStore)`` pair based on the
``WORKBENCH_BACKEND`` environment variable.

Valid values:
  - ``ttl_release_only`` — TTL publication, with neither graph nor vector storage.
  - ``opensearch_neptune`` (default) — OpenSearch Serverless vector +
    Neptune DB graph.
  - ``na_only``                      — Neptune Analytics for both.
  - ``ttl_only``                     — OpenSearch Serverless vector + no
    graph store: the stack serves versions from TTL release artifacts and
    every graph operation fails loudly (:class:`GraphStoreUnavailable`).

Callers should prefer :func:`build_stores` and accept whatever they get;
if a caller genuinely needs a specific backend it should not go through
this module. Read paths that can degrade without a graph service consult
:func:`graph_store_enabled` instead of probing an absent endpoint.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from typing import NoReturn, cast

from coa_common.label_language import LabelPreference

from coa_ontology.stores.base import GraphStore, GraphStoreUnavailable, VectorStore

log = logging.getLogger(__name__)

DEFAULT_BACKEND = "opensearch_neptune"

# Opt-in read-only Explorer extension (VS-ONTOLOGY-016). Unset means every graph
# route keeps using the pair :func:`build_stores` returns; ``active_ttl`` serves
# the list, search and overview reads of a TTL-only process from the namespace's
# ACTIVE release instead. Nothing else changes: no graph store is constructed
# and :func:`graph_store_enabled` still reports the backend as graph-less.
EXPLORER_BACKEND_ENV = "COA_EXPLORER_BACKEND"

_store_cache: dict[str | None, tuple[GraphStore, VectorStore]] = {}


def _selected_backend() -> str:
    return os.getenv("WORKBENCH_BACKEND", DEFAULT_BACKEND).strip().lower()


def graph_store_enabled() -> bool:
    """Whether this process's backend has a graph store to read or write."""
    return _selected_backend() not in {"ttl_only", "ttl_release_only"}


def explorer_reader(namespace: str | None) -> GraphStore | None:
    """The active-TTL Explorer reader for one request, or ``None`` when the extension is off.

    A reader is bound to one namespace and one request, so it never serves a
    snapshot it did not resolve itself. An unknown ``COA_EXPLORER_BACKEND`` value
    refuses here as well as at startup.
    """
    if not os.getenv(EXPLORER_BACKEND_ENV, "").strip():
        return None
    from coa_ontology.stores.ttl_explorer import build_reader

    return build_reader(namespace)


class UnavailableVectorStore:
    """Refuse workbench operations that require an index in a release-only process."""

    def __getattr__(self, operation: str) -> NoReturn:
        """Report the unavailable capability before trying an index operation."""
        if operation.startswith("_"):
            raise AttributeError(operation)
        raise RuntimeError(f"Vector operation {operation!r} requires a configured workbench vector store")


class TtlOnlyGraphStore:
    """The graph slot of a TTL-only backend: every operation fails loudly.

    The methods match the :class:`GraphStore` protocol so the stub is
    passable wherever a graph store is expected, and any call that would
    have reached a graph service surfaces the absence with its own error
    instead of a connection failure deep inside a caller.
    """

    def _refuse(self) -> NoReturn:
        raise GraphStoreUnavailable(
            f"WORKBENCH_BACKEND={_selected_backend()!r} has no graph store; this operation needs a graph backend"
        )

    def create_ontology(self, data: dict) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_ontology(self, oid: str) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_ontology_by_uri(self, uri: str) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def update_ontology(self, uri: str, updates: dict) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def delete_ontology(self, uri: str) -> bool:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def store_class(
        self,
        ontology_uri: str,
        class_uri: str,
        labels: list[str] | None = None,
        comments: list[str] | None = None,
        super_classes: list[str] | None = None,
        is_mapped: bool = False,
        physical_name: str = "",
        query_backend: str | None = None,
        data_source_id: str | None = None,
    ) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def store_property(
        self,
        ontology_uri: str,
        prop_uri: str,
        label: str = "",
        comment: str = "",
        domains: list[str] | None = None,
        ranges: list[str] | None = None,
        unmapped: bool = False,
        physical_name: str = "",
        mapped_domains: Sequence[str] = (),
        mapped_ranges: Sequence[str] = (),
    ) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def supersede_annotations(
        self, ontology_uri: str, subject_uris: Iterable[str], predicates: Mapping[str, str | None]
    ) -> int:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def load_turtle(self, ontology_uri: str, turtle: str, graph_uri: str | None = None) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_graph_turtle(self, ontology_id: str) -> str | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def count_classes_and_properties(self, ontology_id: str) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_vertex(
        self, vertex_uri: str, namespace: str | None = None, *, label_preference: LabelPreference | None = None
    ) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def search_entities(
        self,
        query: str,
        namespace: str | None = None,
        kind: str | None = None,
        ontology_id: str | None = None,
        exclude_ontology_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        *,
        label_preference: LabelPreference | None = None,
    ) -> list[dict]:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def count_entities(
        self,
        query: str,
        namespace: str | None = None,
        kind: str | None = None,
        ontology_id: str | None = None,
        exclude_ontology_id: str | None = None,
    ) -> int:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_ontology_overview(
        self,
        ontology_id: str,
        namespace: str | None = None,
        *,
        sample: bool = False,
        label_preference: LabelPreference | None = None,
    ) -> dict | None:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def get_namespace_schema(
        self,
        namespace: str,
        *,
        max_results: int = 100,
        include_properties: bool = True,
        label_preference: LabelPreference | None = None,
        class_prefix: str | None = None,
    ) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()

    def health_check(self) -> dict:
        """Refuses: the TTL-only backend has no graph."""
        self._refuse()


def build_stores(namespace: str | None = None) -> tuple[GraphStore, VectorStore]:
    """Construct the configured backend pair. Cached per namespace."""
    if namespace in _store_cache:
        return _store_cache[namespace]

    backend = _selected_backend()
    log.info("workbench backend = %s", backend)

    pair: tuple[GraphStore, VectorStore]
    if backend == "ttl_release_only":
        pair = (TtlOnlyGraphStore(), cast(VectorStore, UnavailableVectorStore()))

    elif backend == "ttl_only":
        from coa_ontology.stores.opensearch_vector import OpenSearchVectorStore

        pair = (TtlOnlyGraphStore(), OpenSearchVectorStore(namespace=namespace))

    elif backend == "na_only":
        from coa_ontology.stores.na_graph import NeptuneAnalyticsGraphStore
        from coa_ontology.stores.na_vector import NeptuneAnalyticsVectorStore

        pair = (
            NeptuneAnalyticsGraphStore(namespace=namespace),
            NeptuneAnalyticsVectorStore(namespace=namespace),
        )

    elif backend == "opensearch_neptune":
        from coa_ontology.stores.neptune_db_graph import NeptuneDBGraphStore
        from coa_ontology.stores.opensearch_vector import OpenSearchVectorStore

        pair = (NeptuneDBGraphStore(namespace=namespace), OpenSearchVectorStore(namespace=namespace))

    else:
        raise ValueError(
            f"Unknown WORKBENCH_BACKEND {backend!r}. "
            "Expected one of: opensearch_neptune, na_only, ttl_only, ttl_release_only."
        )

    _store_cache[namespace] = pair
    return pair
