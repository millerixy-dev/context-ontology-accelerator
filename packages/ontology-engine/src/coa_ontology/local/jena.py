# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Jena / Fuseki adapter for the VS01 local deployment slots.

Design step 3 ("装载"): the deploy identity loads a release's graphs into an
isolated candidate slot through the Graph Store Protocol, and ``load_turtle``
performs a **PUT full replace** on the named graph — append is forbidden, so a
re-loaded revision cannot leave a stale annotation behind. ``get_graph_turtle``
reads the same graph back through ``GET`` in the same deployment context, using
the one graph-name resolution rule the whole slice shares
(:func:`coa_ontology.local.graphs.graph_iri_for`).

The adapter is injected through its own factory. It does not touch
:mod:`coa_ontology.stores.factory`, so native backend selection and the public
contracts stay exactly as they are.

The caller never supplies a graph name. ``graph_uri`` is accepted only so the
native ``GraphStore`` signature stays compatible, and it is refused unless it
equals the registered name for that ontology.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from rdflib import OWL, RDF, RDFS, URIRef

from .graphs import DEFAULT_GRAPH_BASE, graph_iri_for

log = logging.getLogger(__name__)

TURTLE_CONTENT_TYPE = "text/turtle"
DEFAULT_TIMEOUT = 30.0


class GraphNameMismatchError(Exception):
    """A caller tried to override the server-resolved named-graph IRI."""


class CrossDomainGraphError(Exception):
    """A caller tried to address a graph belonging to another business domain."""


class JenaTransportError(Exception):
    """The slot answered with an error status or could not be reached."""


class SlotSealedError(Exception):
    """The slot's write surface was sealed; a sealed slot accepts no further write."""


@dataclass(frozen=True)
class SlotEndpoint:
    """One Fuseki deployment slot's endpoints and the identity used against it.

    Attributes:
        base_url: slot root, e.g. ``http://127.0.0.1:3031``.
        service: dataset service name, ``coa`` in the VS01 topology.
        username: identity for this endpoint. The deploy identity is used only
            against a candidate slot; the online slot uses the reader identity.
        password: that identity's password. It is never logged.
        timeout: per-request timeout in seconds.
    """

    base_url: str
    service: str = "coa"
    username: str = ""
    password: str = ""
    timeout: float = DEFAULT_TIMEOUT

    def url(self, surface: str) -> str:
        """Return the absolute URL of one GSP / query surface on this slot."""
        return f"{self.base_url.rstrip('/')}/{self.service}/{surface}"


class Transport(Protocol):
    """The HTTP surface the adapter needs, so tests can inject a fake slot."""

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        """PUT *turtle* into *graph_iri*, replacing the graph's whole content."""
        ...

    def get_graph(self, url: str, graph_iri: str) -> str | None:
        """GET *graph_iri* as Turtle, or None when the graph does not exist."""
        ...

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        """Run a SPARQL SELECT and return the bindings as plain string dicts."""
        ...

    def ask(self, url: str, query: str) -> bool:
        """Run a SPARQL ASK and return the boolean answer."""
        ...


class HttpxTransport:
    """The real transport: Graph Store Protocol and SPARQL over httpx."""

    def __init__(self, endpoint: SlotEndpoint) -> None:
        """Bind a transport to one slot endpoint."""
        self._endpoint = endpoint
        self._auth = (endpoint.username, endpoint.password) if endpoint.username else None

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self._endpoint.timeout, auth=self._auth, trust_env=False)

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        """PUT a Turtle document into a named graph, replacing its content."""
        target = f"{url}?graph={quote(graph_iri, safe='')}"
        try:
            with self._client() as client:
                response = client.put(
                    target, content=turtle.encode("utf-8"), headers={"Content-Type": TURTLE_CONTENT_TYPE}
                )
        except httpx.HTTPError as exc:
            raise JenaTransportError(f"PUT {graph_iri} failed: {exc}") from exc
        if response.status_code >= 400:
            raise JenaTransportError(f"PUT {graph_iri} failed with status {response.status_code}")

    def get_graph(self, url: str, graph_iri: str) -> str | None:
        """GET a named graph as Turtle; None when the slot reports it absent."""
        target = f"{url}?graph={quote(graph_iri, safe='')}"
        try:
            with self._client() as client:
                response = client.get(target, headers={"Accept": TURTLE_CONTENT_TYPE})
        except httpx.HTTPError as exc:
            raise JenaTransportError(f"GET {graph_iri} failed: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise JenaTransportError(f"GET {graph_iri} failed with status {response.status_code}")
        return response.text

    def _sparql(self, url: str, query: str, accept: str) -> httpx.Response:
        try:
            with self._client() as client:
                response = client.post(
                    url,
                    content=query.encode("utf-8"),
                    headers={"Content-Type": "application/sparql-query", "Accept": accept},
                )
        except httpx.HTTPError as exc:
            raise JenaTransportError(f"SPARQL request failed: {exc}") from exc
        if response.status_code >= 400:
            raise JenaTransportError(f"SPARQL request failed with status {response.status_code}")
        return response

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        """Run a SELECT and flatten the JSON bindings to string values."""
        payload = self._sparql(url, query, "application/sparql-results+json").json()
        return [
            {name: binding[name]["value"] for name in binding}
            for binding in payload.get("results", {}).get("bindings", [])
        ]

    def ask(self, url: str, query: str) -> bool:
        """Run an ASK and return its boolean result."""
        return bool(self._sparql(url, query, "application/sparql-results+json").json().get("boolean", False))


class JenaGraphAdapter:
    """One domain's view of one Fuseki slot: load, read back, export and inspect.

    The adapter resolves every graph name itself from the registered domain key
    and ontology ID. A caller may not choose or override the name.
    """

    def __init__(
        self,
        endpoint: SlotEndpoint,
        domain_key: str,
        *,
        graph_base: str = DEFAULT_GRAPH_BASE,
        transport: Transport | None = None,
    ) -> None:
        """Bind an adapter to one slot and one business domain.

        Args:
            endpoint: the slot's endpoints and identity.
            domain_key: the registered local domain key this adapter serves.
            graph_base: controlled graph base; the default is the VS01 base.
            transport: HTTP surface to use. Defaults to a real httpx transport.
        """
        self._endpoint = endpoint
        self._domain = domain_key
        self._base = graph_base
        self._transport = transport if transport is not None else HttpxTransport(endpoint)
        self._sealed = False

    # ── write surface ────────────────────────────────────────────────────────

    @property
    def sealed(self) -> bool:
        """Whether this adapter's write surface has been sealed."""
        return self._sealed

    def seal(self) -> None:
        """Close this adapter's write surface.

        Design step 4 seals the candidate before the pointer moves, so nothing
        can write to the slot between verification and the switch. Sealing is
        one-way: a new deployment needs a fresh adapter, which is what keeps a
        slot from being reused while a request may still be reading it.
        """
        self._sealed = True
        log.info("sealed the write surface of %s", self._endpoint.base_url)

    # ── graph name resolution ─────────────────────────────────────────────────

    def graph_iri(self, ontology_id: str) -> str:
        """Return the stable named-graph IRI of one ontology in this domain."""
        return graph_iri_for(self._domain, ontology_id, base=self._base)

    def _resolve(self, ontology_id: str, graph_uri: str | None) -> str:
        """Resolve the graph name, refusing any caller-supplied override."""
        resolved = self.graph_iri(ontology_id)
        if graph_uri is not None and graph_uri != resolved:
            raise GraphNameMismatchError(
                f"Graph name is resolved by the server: expected {resolved!r}, caller supplied {graph_uri!r}"
            )
        return resolved

    def _refuse_cross_domain(self, graph_uri: str | None) -> None:
        """Refuse a graph name that belongs to another domain's prefix."""
        if graph_uri is None:
            return
        own_prefix = f"{self._base.rstrip('/')}/{self._domain}/"
        if not graph_uri.startswith(own_prefix):
            raise CrossDomainGraphError(f"Graph {graph_uri!r} is outside domain {self._domain!r}")

    # ── GraphStore-compatible surface ────────────────────────────────────────

    def load_turtle(self, ontology_uri: str, turtle: str, graph_uri: str | None = None) -> dict:
        """PUT a Turtle document into the ontology's named graph, replacing its content.

        This keeps the native ``GraphStore.load_turtle`` signature so an existing
        caller keeps working, but the write is a full replace rather than the
        native append: design step 3 forbids append, so re-loading a revision
        cannot leave a removed annotation behind.

        Args:
            ontology_uri: the ontology ID inside this domain.
            turtle: the single-graph Turtle document.
            graph_uri: must be None or exactly the server-resolved name.

        Returns:
            ``{"graph_uri", "bytes_loaded", "status"}`` as the native contract promises.

        Raises:
            GraphNameMismatchError: the caller supplied a different graph name.
            CrossDomainGraphError: the caller supplied another domain's graph name.
            SlotSealedError: this adapter's write surface was already sealed.
            JenaTransportError: the slot rejected the write or was unreachable.
        """
        if self._sealed:
            raise SlotSealedError(f"The write surface of {self._endpoint.base_url} is sealed")
        self._refuse_cross_domain(graph_uri)
        target = self._resolve(ontology_uri, graph_uri)
        self._transport.put_graph(self._endpoint.url("data"), target, turtle)
        log.info("load_turtle: PUT %d bytes to %s", len(turtle.encode("utf-8")), target)
        return {"graph_uri": target, "bytes_loaded": len(turtle.encode("utf-8")), "status": "ok"}

    def get_graph_turtle(self, ontology_id: str) -> str | None:
        """GET the ontology's named graph back as Turtle, or None when it is absent.

        The name is resolved by the same rule :meth:`load_turtle` writes to, so
        the operation round-trips cleanly.
        """
        target = self.graph_iri(ontology_id)
        return self._transport.get_graph(self._endpoint.url("get"), target)

    def export_turtle(self, ontology_id: str) -> tuple[str, str] | None:
        """Export one ontology's graph for a local command, with its graph name.

        Returns:
            ``(graph_iri, turtle)``, or None when the graph does not exist.
        """
        turtle = self.get_graph_turtle(ontology_id)
        if turtle is None:
            return None
        return self.graph_iri(ontology_id), turtle

    # ── inspection used by verification ──────────────────────────────────────

    def get_namespace_schema(self, graph_names: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        """Read metadata in one Fuseki transaction, scoped to the active release's named graphs."""
        for name in graph_names:
            self._refuse_cross_domain(name)
        if not graph_names:
            raise JenaTransportError("Active release has no named graphs")
        graphs = " ".join(URIRef(name).n3() for name in graph_names)
        query = f"""
            SELECT DISTINCT ?g ?s ?p ?o WHERE {{
              VALUES ?g {{ {graphs} }}
              GRAPH ?g {{
                {{ ?marker ?edge ?value . }}
                UNION {{
                  VALUES ?p {{ <{RDF.type}> <{RDFS.label}> <{RDFS.comment}>
                              <{RDFS.domain}> <{RDFS.range}> <{RDFS.subClassOf}> }}
                  ?s ?p ?o .
                  FILTER(isIRI(?s))
                  FILTER(IF(?p IN (<{RDFS.label}>, <{RDFS.comment}>), isLiteral(?o), isIRI(?o)))
                }}
              }}
            }}
        """
        rows = self._transport.select(self._endpoint.url("query"), query)
        if {row["g"] for row in rows} != set(graph_names):
            raise JenaTransportError("Active release is missing a named graph")
        terms: dict[str, dict[str, set[str]]] = {}
        for row in rows:
            if "s" in row:
                terms.setdefault(row["s"], {}).setdefault(row["p"], set()).add(row["o"])

        def describe(uri: str, facts: dict[str, set[str]]) -> dict[str, str]:
            item = {"uri": uri, "label": min(facts.get(str(RDFS.label), {uri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]}))}
            for predicate, key in ((RDFS.comment, "description"), (RDFS.range, "range")):
                if values := facts.get(str(predicate)):
                    item[key] = min(values)
            return item

        classes: dict[str, dict[str, Any]] = {}
        for uri, facts in sorted(terms.items()):
            if str(OWL.Class) in facts.get(str(RDF.type), set()):
                item = describe(uri, facts)
                if parents := facts.get(str(RDFS.subClassOf)):
                    item["parentClass"] = min(parents)
                classes[uri] = {**item, "properties": []}
        properties = {str(OWL.ObjectProperty), str(OWL.DatatypeProperty)}
        for uri, facts in sorted(terms.items()):
            if properties.intersection(facts.get(str(RDF.type), set())):
                for domain in facts.get(str(RDFS.domain), set()):
                    if domain in classes:
                        classes[domain]["properties"].append(describe(uri, facts))
        return classes

    def named_graphs(self) -> list[str]:
        """List every named graph currently present on the slot, sorted."""
        query = "SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } } ORDER BY ?g"
        return [row["g"] for row in self._transport.select(self._endpoint.url("query"), query)]

    def default_graph_is_empty(self) -> bool:
        """Return True when the default graph holds no triple.

        Design step 4: the default graph must stay empty, which is why
        ``unionDefaultGraph`` is off on both slots.
        """
        query = "ASK { ?s ?p ?o }"
        return not self._transport.ask(self._endpoint.url("query"), query)


def build_jena_adapter(
    endpoint: SlotEndpoint,
    domain_key: str,
    *,
    graph_base: str = DEFAULT_GRAPH_BASE,
    transport: Transport | None = None,
) -> JenaGraphAdapter:
    """Build one domain's adapter for one slot.

    This is the slice's own factory. It deliberately does not go through
    :func:`coa_ontology.stores.factory.build_stores`, so native backend
    selection and the public contracts are unchanged.
    """
    return JenaGraphAdapter(endpoint, domain_key, graph_base=graph_base, transport=transport)


__all__ = [
    "DEFAULT_TIMEOUT",
    "TURTLE_CONTENT_TYPE",
    "CrossDomainGraphError",
    "GraphNameMismatchError",
    "HttpxTransport",
    "JenaGraphAdapter",
    "JenaTransportError",
    "SlotEndpoint",
    "SlotSealedError",
    "Transport",
    "build_jena_adapter",
]
