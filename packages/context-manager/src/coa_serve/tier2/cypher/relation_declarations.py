# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-time verification of relation terms from a versioned vocabulary.

This module is an opt-in addition; existing single-order probes remain intact.
The caller supplies the vocabulary from the same verified model snapshot.
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from .online_check import GuardedEndpoint, OnlineCheckError

_IRI = re.compile(r"^https?://[^\s<>\"{}|\\^`]+$")
_PREFIXES = "PREFIX owl: <http://www.w3.org/2002/07/owl#>\nPREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"


def _iri(value: Any) -> str:
    if not isinstance(value, str) or not _IRI.fullmatch(value):
        raise OnlineCheckError("relation_lexicon.invalid_iri")
    parts = urlsplit(value)
    if not parts.hostname or parts.username or parts.password:
        raise OnlineCheckError("relation_lexicon.invalid_iri")
    return value


def relation_declaration_queries(lexicon: dict[str, Any], *, domain: str, release: str) -> list[tuple[str, str]]:
    """Build graph-scoped object-property probes, refusing incomplete terms."""
    if not isinstance(lexicon, dict) or lexicon.get("domain") != domain or lexicon.get("release") != release:
        raise OnlineCheckError("relation_lexicon.scope")
    terms = lexicon.get("terms")
    if not isinstance(terms, dict):
        raise OnlineCheckError("relation_lexicon.terms")
    probes = []
    for word, term in terms.items():
        if not isinstance(word, str) or not isinstance(term, dict):
            raise OnlineCheckError("relation_lexicon.term")
        if term.get("kind") != "object_property":
            continue
        if set(term) != {"kind", "iri", "graph", "domain", "range"}:
            raise OnlineCheckError("relation_lexicon.term")
        iri, graph, source, target = (_iri(term[k]) for k in ("iri", "graph", "domain", "range"))
        query = (
            f"{_PREFIXES}ASK {{ GRAPH <{graph}> {{ <{iri}> a owl:ObjectProperty ; "
            f"rdfs:domain <{source}> ; rdfs:range <{target}> . }} }}"
        )
        probes.append((word, query))
    if not probes:
        raise OnlineCheckError("relation_lexicon.no_relations")
    return sorted(probes)


def probe_relation_declarations(
    endpoint: GuardedEndpoint,
    lexicon: dict[str, Any],
    *,
    domain: str,
    release: str,
    deadline: float | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Verify every declared relation against its named online graph."""
    probes = relation_declaration_queries(lexicon, domain=domain, release=release)
    with httpx.Client(transport=transport, timeout=5.0, follow_redirects=False) as client:
        for word, query in probes:
            if deadline is not None and time.monotonic() >= deadline:
                raise OnlineCheckError("deadline_exceeded")
            remaining = None if deadline is None else max(0.001, deadline - time.monotonic())
            response = client.post(
                endpoint.url,
                auth=(endpoint.username, endpoint.password),
                content=urlencode({"query": query}),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=remaining,
            )
            if response.status_code in (301, 302, 303, 307, 308):
                raise OnlineCheckError("endpoint_redirect")
            if response.status_code != 200:
                raise OnlineCheckError("endpoint_status")
            if response.json().get("boolean") is not True:
                raise OnlineCheckError(f"declaration_missing:{word}")
