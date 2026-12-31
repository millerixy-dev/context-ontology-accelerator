# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only Explorer over the namespace's ACTIVE TTL release (VS-ONTOLOGY-016/017).

A TTL-only stack has no graph service, so the Explorer's list, search, overview
and vertex reads are answered from the same immutable release every other reader
resolves: the namespace's ACTIVE row, its verified manifest and the one TTL file
that manifest declares. One reader serves one request: it resolves and verifies
the release once, answers the page, the total, the overview or the vertex from
that one snapshot, and re-verifies the pointer before it delivers anything, so a
deployment that switched mid-request refuses instead of mixing two releases.

Every refusal raises :class:`ExplorerUnavailable`, which the graph routes map to
a desensitized 503. Writes and every operation the Explorer does not serve keep
the TTL-only backend's own refusal, and the process's graph capability stays off.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from coa_common.constants import VOCAB_URI, is_reserved_ontology_id
from coa_common.label_language import LabelPreference
from coa_model_runtime.active import release_root_from_env
from coa_model_runtime.explorer import ExplorerSnapshot, read_explorer_snapshot
from rdflib import OWL, RDF, RDFS, Literal, URIRef

from coa_ontology import dynamo_store
from coa_ontology.stores.base import ExplorerUnavailable
from coa_ontology.stores.factory import EXPLORER_BACKEND_ENV, TtlOnlyGraphStore, _selected_backend

# The kind ranking, the search's type filter, the outward named-graph URI, the
# IRI rule the routes turn into a 400 and the Graph view's sample bounds are the
# native store's, so a read answers the same whichever backend served it.
from coa_ontology.stores.neptune_db_graph import (  # noqa: E402 - kept beside the note above
    _KIND_TO_SPARQL_TYPES,
    _MAX_SEARCH_PAGE_SIZE,
    _SAMPLE_MAX_DESCENDANTS,
    _SAMPLE_ROOTS,
    _iri,
    _kind_from_type,
    _kind_specificity,
    _local_name,
    _ontology_graph_uri,
)
from coa_ontology.versions import registry

log = logging.getLogger(__name__)

ACTIVE_TTL_EXPLORER = "active_ttl"
# The graph routes a TTL-only backend may serve from a release: entity search,
# one ontology's overview and a vertex lookup. Every other read keeps refusing.
_TTL_ONLY_BACKENDS = frozenset({"ttl_only", "ttl_release_only"})

_SKOS = "http://www.w3.org/2004/02/skos/core#"
_XSD = "http://www.w3.org/2001/XMLSchema#"
_RDFS_LITERAL = str(RDFS.Literal)
_GROUNDED_TO = URIRef(VOCAB_URI + "groundedTo")
_EXACT_MATCH = URIRef(_SKOS + "exactMatch")
_CLOSE_MATCH = URIRef(_SKOS + "closeMatch")
_ALT_LABEL = URIRef(_SKOS + "altLabel")
_IS_MAPPED = URIRef(VOCAB_URI + "isMapped")
# The annotation generations a re-accept retired: shown as history, never as an edge.
_HISTORY_PREDICATES = {
    URIRef(VOCAB_URI + "supersededComment"): "comments",
    URIRef(VOCAB_URI + "supersededDefinition"): "definitions",
    URIRef(VOCAB_URI + "supersededAltLabel"): "altLabels",
    URIRef(VOCAB_URI + "supersededGlossaryTerm"): "glossaryTerms",
    URIRef(VOCAB_URI + "supersededTag"): "tags",
}
_CLASS_TYPES = frozenset({str(OWL.Class), str(RDFS.Class)})
_PROPERTY_TYPES = frozenset(
    {str(OWL.ObjectProperty), str(OWL.DatatypeProperty), str(RDF.Property), str(OWL.AnnotationProperty)}
)
_OBJECT_PROPERTY = str(OWL.ObjectProperty)
_DATATYPE_PROPERTY = str(OWL.DatatypeProperty)
_ANNOTATION_PROPERTY = str(OWL.AnnotationProperty)

_MSG_UNAVAILABLE = "the active TTL release cannot be read"


class ExplorerBackendConfigError(RuntimeError):
    """``COA_EXPLORER_BACKEND`` names an unknown backend or a combination it cannot serve."""


@dataclass
class _Subject:
    """What one subject of the release file states about itself."""

    types: list[str] = field(default_factory=list)
    labels: list[tuple[str, str | None]] = field(default_factory=list)
    label_texts: list[str] = field(default_factory=list)
    comments: list[tuple[str, str | None]] = field(default_factory=list)
    parents: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    ranges: list[str] = field(default_factory=list)
    grounded_to: str | None = None
    exact: str | None = None
    close: str | None = None


@dataclass(frozen=True)
class _Served:
    """The release this request resolved, and the ontology it is attributed to."""

    snapshot: ExplorerSnapshot
    ontology_id: str
    graph_uri: str


def _index(triples: tuple[tuple[Any, Any, Any], ...]) -> dict[str, _Subject]:
    """Fold the verified triples into one entry per IRI subject."""
    facts: dict[str, _Subject] = {}
    for subject, predicate, obj in triples:
        if not isinstance(subject, URIRef):
            continue
        entry = facts.setdefault(str(subject), _Subject())
        if predicate == RDF.type:
            if isinstance(obj, URIRef):
                entry.types.append(str(obj))
        elif predicate == RDFS.label:
            entry.label_texts.append(str(obj))
            if isinstance(obj, Literal):
                entry.labels.append((str(obj), obj.language))
        elif predicate == RDFS.comment:
            if isinstance(obj, Literal):
                entry.comments.append((str(obj), obj.language))
        elif predicate == RDFS.subClassOf:
            _append_iri(entry.parents, obj)
        elif predicate == RDFS.domain:
            _append_iri(entry.domains, obj)
        elif predicate == RDFS.range:
            _append_iri(entry.ranges, obj)
        elif predicate == _GROUNDED_TO and isinstance(obj, URIRef) and entry.grounded_to is None:
            entry.grounded_to = str(obj)
        elif predicate == _EXACT_MATCH and isinstance(obj, URIRef) and entry.exact is None:
            entry.exact = str(obj)
        elif predicate == _CLOSE_MATCH and isinstance(obj, URIRef) and entry.close is None:
            entry.close = str(obj)
    return facts


def _append_iri(values: list[str], obj: Any) -> None:
    """Keep one named IRI, in first-seen order; a blank node carries no taxonomy edge."""
    if isinstance(obj, URIRef) and str(obj) not in values:
        values.append(str(obj))


def _search_local_name(uri: str) -> str:
    """The segment after the last ``#`` or ``/``, as the native search's REPLACE leaves it."""
    index = max(uri.rfind("#"), uri.rfind("/"))
    return uri[index + 1 :] if index >= 0 else uri


class ActiveTtlExplorerReader(TtlOnlyGraphStore):
    """One request's read-only view of the namespace's ACTIVE TTL release."""

    def __init__(self, namespace: str) -> None:
        """Bind one reader to one namespace; nothing is read until a route asks."""
        self._namespace = namespace
        self._served: _Served | None = None
        self._facts: dict[str, _Subject] | None = None
        self._matched: dict[tuple[str, str | None, str | None, str | None], list[str]] = {}

    # ── Explorer reads ─────────────────────────────────────────────────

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
        """One page of the match set, in the native order."""
        self._require_namespace(namespace)
        served = self._resolve()
        preference = _preference(label_preference)
        matched = self._matches(query, kind, ontology_id, exclude_ontology_id)
        start = max(0, offset)
        page = matched[start : start + max(1, min(limit, _MAX_SEARCH_PAGE_SIZE))]
        hits = [self._hit(uri, served, preference) for uri in page]
        self._confirm(served)
        return hits

    def count_entities(
        self,
        query: str,
        namespace: str | None = None,
        kind: str | None = None,
        ontology_id: str | None = None,
        exclude_ontology_id: str | None = None,
    ) -> int:
        """The size of the same match set the page window is cut from."""
        self._require_namespace(namespace)
        served = self._resolve()
        total = len(self._matches(query, kind, ontology_id, exclude_ontology_id))
        self._confirm(served)
        return total

    def get_ontology_overview(
        self,
        ontology_id: str,
        namespace: str | None = None,
        *,
        sample: bool = False,
        label_preference: LabelPreference | None = None,
    ) -> dict | None:
        """Every class and property of the served ontology, as the native overview groups them.

        With ``sample`` the answer is the Graph view's bounded taxonomy seed
        instead: the largest-subtree roots and a capped set of their descendants,
        with no properties and no edge leaving the seed.
        """
        self._require_namespace(namespace)
        served = self._resolve()
        graph_uri = _ontology_graph_uri(ontology_id, self._namespace)
        preference = _preference(label_preference)
        if ontology_id != served.ontology_id:
            # The namespace serves one ontology; another id names a graph that
            # holds nothing, which is what the native reader answers for it.
            overview = _empty_overview(ontology_id, graph_uri)
        elif sample:
            overview = self._sample_overview(ontology_id, graph_uri, preference)
        else:
            overview = self._overview(ontology_id, graph_uri, preference)
        self._confirm(served)
        return overview

    def get_vertex(
        self,
        vertex_uri: str,
        namespace: str | None = None,
        *,
        label_preference: LabelPreference | None = None,
    ) -> dict | None:
        """One vertex of the served release, in the native record's shape.

        Returns ``None`` when the release states nothing about the URI in either
        direction, which is what the routes turn into their 404.

        Raises:
            ValueError: ``vertex_uri`` is not an IRI the native lookup accepts;
                the routes answer 400 for it, as they do for the graph backend.
            ExplorerUnavailable: the release could not be resolved, verified or
                re-confirmed for this request.
        """
        self._require_namespace(namespace)
        _iri(vertex_uri)
        served = self._resolve()
        record = self._vertex(vertex_uri, served, _preference(label_preference))
        self._confirm(served)
        return record

    # ── Resolution ─────────────────────────────────────────────────────

    def _require_namespace(self, namespace: str | None) -> None:
        """Refuse to answer for a namespace this reader was not bound to."""
        if namespace is not None and namespace != self._namespace:
            raise ExplorerUnavailable("the active-TTL Explorer serves the namespace it was built for")

    def _resolve(self) -> _Served:
        """Resolve, verify and attribute the namespace's ACTIVE release once per request."""
        if self._served is not None:
            return self._served
        try:
            snapshot = read_explorer_snapshot(self._namespace, release_root=release_root_from_env())
            row = registry.get_version(self._namespace, snapshot.version)
            if not row or row.get("status") != registry.PUBLISHED:
                raise ValueError(f"version {snapshot.version} is not a published version of this namespace")
            ontology_id = row.get("ontology_id")
            if not isinstance(ontology_id, str) or not ontology_id:
                raise ValueError(f"version {snapshot.version} names no ontology")
            if is_reserved_ontology_id(ontology_id):
                raise ValueError("the served ontology is the namespace's governed metrics")
            if dynamo_store.get_ontology_registry(self._namespace, ontology_id) is None:
                raise ValueError(f"ontology {ontology_id!r} is not registered in this namespace")
        except Exception as e:  # noqa: BLE001 - every failure must refuse; nothing partial is served
            log.warning("explorer read refused for namespace %s: %s", self._namespace, type(e).__name__, exc_info=True)
            raise ExplorerUnavailable(_MSG_UNAVAILABLE) from e
        self._served = _Served(snapshot, ontology_id, _ontology_graph_uri(ontology_id, self._namespace))
        self._facts = _index(snapshot.graphs[0].triples)
        return self._served

    def _confirm(self, served: _Served) -> None:
        """Refuse unless the namespace still serves exactly the release this request read."""
        try:
            served.snapshot.confirm()
        except Exception as e:  # noqa: BLE001 - a moved pointer or a lost registry must refuse
            log.warning(
                "explorer read went stale for namespace %s: %s", self._namespace, type(e).__name__, exc_info=True
            )
            raise ExplorerUnavailable(_MSG_UNAVAILABLE) from e

    # ── Search ─────────────────────────────────────────────────────────

    def _matches(
        self,
        query: str,
        kind: str | None,
        ontology_id: str | None,
        exclude_ontology_id: str | None,
    ) -> list[str]:
        """The ordered distinct entities this search matches, computed once per request."""
        key = (query, kind, ontology_id, exclude_ontology_id)
        cached = self._matched.get(key)
        if cached is not None:
            return cached
        served = self._resolve()
        facts = self._facts or {}
        required = set(_KIND_TO_SPARQL_TYPES.get(kind) or ()) if kind else set()
        needle = query.lower()
        match_all = query.strip() in ("", "*")
        matched: list[str] = []
        if _in_scope(served, ontology_id, exclude_ontology_id):
            for uri, entry in facts.items():
                if required and not required.intersection(entry.types):
                    continue
                if not match_all and not _contains(uri, entry, needle):
                    continue
                matched.append(uri)
        matched.sort(key=lambda uri: (_sort_key(facts[uri], uri), uri))
        self._matched[key] = matched
        return matched

    def _hit(self, uri: str, served: _Served, preference: LabelPreference) -> dict:
        """One entity of the page, named and classified as the native reader does."""
        entry = (self._facts or {})[uri]
        kind = "unknown"
        for type_uri in entry.types:
            candidate = _kind_from_type(type_uri)
            if candidate and _kind_specificity(candidate) > _kind_specificity(kind):
                kind = candidate
        return {
            "uri": uri,
            "label": preference.pick(entry.labels) or None,
            "kind": kind,
            "graph_uris": [served.graph_uri],
        }

    # ── Vertex ─────────────────────────────────────────────────────────

    def _vertex(self, vertex_uri: str, served: _Served, preference: LabelPreference) -> dict | None:
        """Project one URI's triples into the native vertex record.

        The release's own triples are the whole namespace, so a neighbour is
        named and classified from what the file states about it; an IRI the file
        only references keeps the native unknown kind and no label, and is never
        dereferenced.
        """
        outgoing: list[tuple[Any, Any]] = []
        incoming: list[tuple[Any, Any]] = []
        for subject, predicate, obj in served.snapshot.graphs[0].triples:
            if isinstance(subject, URIRef) and str(subject) == vertex_uri:
                outgoing.append((predicate, obj))
            if isinstance(obj, URIRef) and str(obj) == vertex_uri:
                incoming.append((subject, predicate))
        if not outgoing and not incoming:
            return None

        types: list[str] = []
        labels: list[tuple[str, str | None]] = []
        comments: list[tuple[str, str | None]] = []
        alt_labels: list[tuple[str, str | None]] = []
        superseded: dict[str, list[str]] = {}
        is_mapped = False
        edges: list[tuple[str, str, Any]] = []
        for predicate, obj in outgoing:
            if predicate == RDF.type and isinstance(obj, URIRef):
                if str(obj) not in types:
                    types.append(str(obj))
            elif predicate == RDFS.label and isinstance(obj, Literal):
                labels.append((str(obj), obj.language))
            elif predicate == RDFS.comment and isinstance(obj, Literal):
                comments.append((str(obj), obj.language))
            elif predicate == _ALT_LABEL and isinstance(obj, Literal):
                alt_labels.append((str(obj), obj.language))
            elif predicate in _HISTORY_PREDICATES and isinstance(obj, Literal):
                bucket = superseded.setdefault(_HISTORY_PREDICATES[predicate], [])
                if str(obj) not in bucket:
                    bucket.append(str(obj))
            elif predicate == _IS_MAPPED:
                is_mapped = str(obj).lower() == "true"
            else:
                edges.append((str(predicate), "outgoing", obj))
        for subject, predicate in incoming:
            # An anonymous subject (a restriction or an RDF list cell) has no IRI
            # to name, and something typed as this vertex is not a schema edge.
            if not isinstance(subject, URIRef) or predicate == RDF.type:
                continue
            edges.append((str(predicate), "incoming", subject))

        facts = self._facts or {}
        neighbor_uris = {str(term) for _p, _d, term in edges if isinstance(term, URIRef)}
        neighbor_labels = _neighbor_labels(facts, neighbor_uris, preference)
        neighbor_kinds = _neighbor_kinds(facts, neighbor_uris)

        out_edges: list[dict] = []
        seen: set[tuple[str, str, str, str]] = set()
        for predicate, direction, term in edges:
            if isinstance(term, URIRef):
                uri = str(term)
                neighbor_uri, neighbor_label = uri, neighbor_labels.get(uri)
                neighbor_kind = neighbor_kinds.get(uri, "unknown")
            elif isinstance(term, Literal):
                neighbor_uri = neighbor_label = str(term)
                neighbor_kind = "literal"
            else:
                neighbor_uri, neighbor_label, neighbor_kind = str(term), None, "blank-node"
            key = (predicate, direction, neighbor_uri, neighbor_kind)
            if key in seen:
                continue
            seen.add(key)
            out_edges.append(
                {
                    "predicate": predicate,
                    "predicate_label": _local_name(predicate),
                    "direction": direction,
                    "neighbor": {"uri": neighbor_uri, "label": neighbor_label, "kind": neighbor_kind},
                }
            )

        return {
            "uri": vertex_uri,
            "graph_uris": [served.graph_uri],
            "types": types,
            "labels": preference.order(labels),
            "comments": preference.order(comments),
            "alt_labels": preference.order(alt_labels),
            "superseded": superseded,
            "is_mapped": is_mapped,
            "edges": out_edges,
        }

    # ── Overview ───────────────────────────────────────────────────────

    def _class_summaries(self, preference: LabelPreference) -> dict[str, dict]:
        """Every class the release declares, keyed by URI, in the native summary shape."""
        summaries: dict[str, dict] = {}
        for uri, entry in (self._facts or {}).items():
            if not set(entry.types) & _CLASS_TYPES:
                continue
            summaries[uri] = {
                "uri": uri,
                "label": preference.pick(entry.labels) or None,
                "comment": preference.pick(entry.comments) or None,
                "grounded_to": entry.grounded_to or entry.exact or entry.close,
                "match_type": "exact" if entry.exact else ("close" if entry.close else None),
                "sub_class_of": list(entry.parents),
            }
        return summaries

    def _overview(self, ontology_id: str, graph_uri: str, preference: LabelPreference) -> dict:
        """The served ontology's classes and properties, deduplicated and ordered."""
        facts = self._facts or {}
        object_properties: list[dict] = []
        datatype_properties: list[dict] = []
        for uri, entry in facts.items():
            types = set(entry.types)
            if types & _CLASS_TYPES:
                continue
            if types & _PROPERTY_TYPES:
                bucket = _property_bucket(types, entry.ranges)
                if bucket is None:
                    continue
                summary = {
                    "uri": uri,
                    "label": preference.pick(entry.labels) or None,
                    "domain": _first_iri(entry.domains),
                    "range": _first_iri(entry.ranges),
                }
                (datatype_properties if bucket == "datatype" else object_properties).append(summary)
        return {
            "ontology_id": ontology_id,
            "graph_uri": graph_uri,
            "classes": sorted(
                self._class_summaries(preference).values(), key=lambda item: (item["label"] or item["uri"]).lower()
            ),
            "object_properties": sorted(object_properties, key=lambda item: (item["label"] or item["uri"]).lower()),
            "datatype_properties": sorted(datatype_properties, key=lambda item: (item["label"] or item["uri"]).lower()),
        }

    def _sample_overview(self, ontology_id: str, graph_uri: str, preference: LabelPreference) -> dict:
        """The Graph view's bounded taxonomy seed, chosen as the native store chooses it.

        The largest-subtree roots seed the canvas and their descendants are walked
        breadth-first up to the native cap; an edge leaving the seed is dropped so a
        seeded root stays a root, and no property is returned.
        """
        classes = self._class_summaries(preference)
        children_of: dict[str, list[str]] = {uri: [] for uri in classes}
        for uri, entry in classes.items():
            for parent in entry["sub_class_of"]:
                if parent in classes:
                    children_of[parent].append(uri)

        def subtree_size(root: str) -> int:
            seen: set[str] = set()
            stack = [root]
            while stack:
                for child in children_of.get(stack.pop(), ()):
                    if child not in seen:
                        seen.add(child)
                        stack.append(child)
            return len(seen)

        roots = [uri for uri, entry in classes.items() if not any(p in classes for p in entry["sub_class_of"])]
        roots.sort(key=lambda root: (-subtree_size(root), (classes[root]["label"] or root).lower()))
        seed_roots = roots[:_SAMPLE_ROOTS]

        included: dict[str, None] = {root: None for root in seed_roots}
        frontier = list(seed_roots)
        while frontier and len(included) - len(seed_roots) < _SAMPLE_MAX_DESCENDANTS:
            nxt: list[str] = []
            for uri in frontier:
                for child in children_of.get(uri, ()):
                    if child in included:
                        continue
                    included[child] = None
                    nxt.append(child)
                    if len(included) - len(seed_roots) >= _SAMPLE_MAX_DESCENDANTS:
                        break
                if len(included) - len(seed_roots) >= _SAMPLE_MAX_DESCENDANTS:
                    break
            frontier = nxt

        sampled: list[dict] = []
        for uri in included:
            entry = dict(classes[uri])
            entry["sub_class_of"] = [parent for parent in entry["sub_class_of"] if parent in included]
            sampled.append(entry)
        sampled.sort(key=lambda entry: (entry["label"] or entry["uri"]).lower())

        return {
            "ontology_id": ontology_id,
            "graph_uri": graph_uri,
            "classes": sampled,
            "object_properties": [],
            "datatype_properties": [],
        }


def _neighbor_labels(facts: dict[str, _Subject], uris: set[str], preference: LabelPreference) -> dict[str, str]:
    """The best label the release states for each neighbour URI, empties dropped."""
    rows = [(uri, text, language) for uri in uris for text, language in _labels_of(facts, uri)]
    return {uri: label for uri, label in preference.pick_by_resource(rows).items() if label}


def _labels_of(facts: dict[str, _Subject], uri: str) -> list[tuple[str, str | None]]:
    """What the release states as this URI's labels, or nothing when it only references it."""
    entry = facts.get(uri)
    return entry.labels if entry is not None else []


def _neighbor_kinds(facts: dict[str, _Subject], uris: set[str]) -> dict[str, str]:
    """Each neighbour's most specific kind, from the types the release states for it."""
    kinds: dict[str, str] = {}
    for uri in uris:
        entry = facts.get(uri)
        if entry is None:
            continue
        kind = "unknown"
        for type_uri in entry.types:
            candidate = _kind_from_type(type_uri)
            if candidate and _kind_specificity(candidate) > _kind_specificity(kind):
                kind = candidate
        kinds[uri] = kind
    return kinds


def _preference(label_preference: LabelPreference | None) -> LabelPreference:
    """The caller's namespace-language preference, or untagged-first when none."""
    return label_preference if label_preference is not None else LabelPreference.untagged_first()


def _in_scope(served: _Served, ontology_id: str | None, exclude_ontology_id: str | None) -> bool:
    """Whether this search reads the served ontology's graph."""
    if exclude_ontology_id == served.ontology_id:
        return False
    return ontology_id is None or ontology_id == served.ontology_id


def _contains(uri: str, entry: _Subject, needle: str) -> bool:
    """The native substring match: the entity's local name, or any of its labels."""
    if needle in _search_local_name(uri).lower():
        return True
    return any(needle in text.lower() for text in entry.label_texts)


def _sort_key(entry: _Subject, uri: str) -> str:
    """The native sort key: the lowest lowercased label, or the IRI when it has none."""
    texts = [text.lower() for text in entry.label_texts]
    return min(texts) if texts else uri.lower()


def _first_iri(values: list[str]) -> str | None:
    """The first named domain or range, or none."""
    return values[0] if values else None


def _property_bucket(types: set[str], ranges: list[str]) -> str | None:
    """Which overview bucket one property belongs to, or None when it is metadata only."""
    is_object = _OBJECT_PROPERTY in types
    is_datatype = _DATATYPE_PROPERTY in types
    if _ANNOTATION_PROPERTY in types and not is_object and not is_datatype:
        return None
    rng = _first_iri(ranges) or ""
    is_literal_range = rng.startswith(_XSD) or rng == _RDFS_LITERAL
    return "datatype" if is_datatype or (not is_object and is_literal_range) else "object"


def _empty_overview(ontology_id: str, graph_uri: str) -> dict:
    """The overview of a graph the namespace does not serve."""
    return {
        "ontology_id": ontology_id,
        "graph_uri": graph_uri,
        "classes": [],
        "object_properties": [],
        "datatype_properties": [],
    }


def build_reader(namespace: str | None) -> ActiveTtlExplorerReader:
    """The reader for one request; an unknown backend value or a missing namespace refuses."""
    value = os.getenv(EXPLORER_BACKEND_ENV, "").strip().lower()
    if value != ACTIVE_TTL_EXPLORER:
        raise ExplorerBackendConfigError(f"{EXPLORER_BACKEND_ENV}={value!r} is unknown; use {ACTIVE_TTL_EXPLORER!r}")
    if not namespace:
        raise ExplorerBackendConfigError(f"{EXPLORER_BACKEND_ENV}={value!r} needs the request's namespace")
    return ActiveTtlExplorerReader(namespace)


def validate_explorer_backend() -> None:
    """Refuse to start on an unknown Explorer backend or a combination it cannot serve."""
    value = os.getenv(EXPLORER_BACKEND_ENV, "").strip().lower()
    if not value:
        return
    if value != ACTIVE_TTL_EXPLORER:
        raise ExplorerBackendConfigError(f"{EXPLORER_BACKEND_ENV}={value!r} is unknown; use {ACTIVE_TTL_EXPLORER!r}")
    from coa_ontology.versions.backend import DEPLOY_BACKEND_ENV

    deploy_backend = os.getenv(DEPLOY_BACKEND_ENV, "graph").strip().lower()
    if deploy_backend != "ttl":
        raise ExplorerBackendConfigError(f"{EXPLORER_BACKEND_ENV}={value!r} requires {DEPLOY_BACKEND_ENV}=ttl")
    if _selected_backend() not in _TTL_ONLY_BACKENDS:
        raise ExplorerBackendConfigError(
            f"{EXPLORER_BACKEND_ENV}={value!r} requires WORKBENCH_BACKEND to be one of {sorted(_TTL_ONLY_BACKENDS)}"
        )
