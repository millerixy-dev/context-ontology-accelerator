# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-time checks against the online read endpoint.

The guard accepts only a loopback HTTP ``/coa/query`` endpoint with no userinfo,
query or fragment, and takes the reader identity from server-side environment
variables — a caller never supplies addresses or credentials. The probe then
asks the endpoint, graph by graph, whether the lexicon's classes and properties
are still declared exactly as the verified release shipped them: a missing
graph, a declaration that moved, or a changed property kind or range ends the
request instead of being answered from a stale model. Redirects are refused,
every request is bounded by the remaining deadline, and no credential or
endpoint is ever reported to the caller.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

READER_USER_ENV = "COA_VS01_READER_USER"
READER_PASSWORD_ENV = "COA_VS01_READER_PASSWORD"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_REQUIRED_PATH = "/coa/query"


class OnlineCheckError(Exception):
    """The online endpoint or its declarations cannot be used for this request.

    Carries a controlled reason for the log; it is never forwarded to a caller.
    """

    def __init__(self, reason: str):
        """Record the controlled reason."""
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class GuardedEndpoint:
    """A validated loopback read endpoint with its reader identity."""

    url: str
    username: str
    password: str


def guard_read_endpoint(url: str, *, environ: dict[str, str] | None = None) -> GuardedEndpoint:
    """Validate the deployment's read endpoint and load the reader identity.

    Raises:
        OnlineCheckError: ``endpoint_not_loopback``, ``endpoint_path``,
            ``endpoint_query``, ``endpoint_fragment``, ``endpoint_userinfo``,
            ``endpoint_scheme`` or ``reader_credentials_missing``.
    """
    env = os.environ if environ is None else environ
    username, password = env.get(READER_USER_ENV, ""), env.get(READER_PASSWORD_ENV, "")
    if not username or not password:
        raise OnlineCheckError("reader_credentials_missing")

    parts = urlsplit(url)
    if parts.scheme != "http":
        raise OnlineCheckError("endpoint_scheme")
    if parts.hostname not in _LOOPBACK_HOSTS:
        raise OnlineCheckError("endpoint_not_loopback")
    if parts.path != _REQUIRED_PATH:
        raise OnlineCheckError("endpoint_path")
    if parts.query:
        raise OnlineCheckError("endpoint_query")
    if parts.fragment:
        raise OnlineCheckError("endpoint_fragment")
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise OnlineCheckError("endpoint_userinfo")
    return GuardedEndpoint(url=url, username=username, password=password)


def declaration_queries(lexicon: dict[str, Any]) -> list[tuple[str, str]]:
    """Build the (label, ASK) probes for the lexicon's online declarations.

    Every term names the graph its declaration must live in — a declaration in
    any other graph does not satisfy the probe. A property carries its domain
    and range, so a changed property kind, domain or range is a refusal.
    """
    probes: list[tuple[str, str]] = []
    for label, term in sorted((lexicon.get("terms") or {}).items()):
        if not isinstance(term, dict):
            continue
        graph, iri, kind = term.get("graph"), term.get("iri"), term.get("kind")
        if not graph or not iri:
            continue
        if kind == "class":
            probes.append((label, _ask(graph, f"<{iri}> a owl:Class")))
        elif kind == "property":
            # A predicate-object list: the subject appears once, `;` separates
            # the kind, domain and range probes for the same IRI.
            checks = ["a owl:DatatypeProperty"]
            if term.get("domain"):
                checks.append(f"rdfs:domain <{term['domain']}>")
            if term.get("range"):
                checks.append(f"rdfs:range <{term['range']}>")
            body = f"<{iri}> " + " ;\n    ".join(checks)
            probes.append((label, _ask(graph, body)))
    return probes


_PREFIXES = "PREFIX owl: <http://www.w3.org/2002/07/owl#>\nPREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"


def _ask(graph: str, body: str) -> str:
    return f"{_PREFIXES}ASK {{ GRAPH <{graph}> {{ {body} }} }}"


def probe_declarations(
    endpoint: GuardedEndpoint,
    lexicon: dict[str, Any],
    *,
    deadline: float | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Ask the online endpoint for every declaration the lexicon relies on.

    Raises:
        OnlineCheckError: ``declaration_missing:<label>`` for a declaration the
            endpoint no longer answers, ``endpoint_redirect``,
            ``endpoint_status``, or ``deadline_exceeded``.
    """
    probes = declaration_queries(lexicon)
    if not probes:
        raise OnlineCheckError("declaration_probes_empty")
    client_kwargs: dict[str, Any] = {"timeout": 5.0, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        for label, query in probes:
            if deadline is not None and time.monotonic() >= deadline:
                raise OnlineCheckError("deadline_exceeded")
            remaining = None if deadline is None else max(0.1, deadline - time.monotonic())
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
            if not response.json().get("boolean", False):
                raise OnlineCheckError(f"declaration_missing:{label}")
