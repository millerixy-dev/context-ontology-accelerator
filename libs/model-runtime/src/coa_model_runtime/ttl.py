# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read a server-owned, atomic namespace release without a graph service."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdflib import RDF, RDFS, Literal, URIRef

from .control import validate_public_uuid
from .graphs import OntologyParseError, graph_iri_for, parse_single_graph, project_schema


@dataclass(frozen=True)
class TtlRelease:
    """A request-local projection of exactly the declared named graphs."""

    release: str
    classes: dict[str, dict[str, Any]]
    model: dict[str, Any]
    digest: str


def read_release(path: Path, namespace: str) -> TtlRelease:
    """Verify bytes before parsing. The manifest itself is a trusted deployment input."""
    try:
        validate_public_uuid(namespace)
        if not path.is_absolute():
            raise ValueError
        raw = path.read_bytes()
        doc = json.loads(raw)
        release = doc["release"]
        if doc["namespaceId"] != namespace or not isinstance(release, str) or not release.strip():
            raise ValueError
        graphs = doc["graphs"]
        if not isinstance(graphs, list) or not graphs:
            raise ValueError
        root = path.resolve(strict=True).parent
        seen: set[str] = set()
        terms: dict[str, dict[str, set[str]]] = {}
        for entry in graphs:
            iri = graph_iri_for(doc["domainKey"], entry["ontologyId"])
            file = Path(entry["file"])
            target = (root / file).resolve(strict=True)
            if not target.is_file():
                raise ValueError
            if iri in seen or iri != entry["graphIri"] or file.is_absolute() or not target.is_relative_to(root):
                raise ValueError
            seen.add(iri)
            data = target.read_bytes()
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError
            graph = parse_single_graph(data)
            if not graph:
                raise ValueError
            for subject, predicate, obj in graph:
                if predicate not in (RDF.type, RDFS.label, RDFS.comment, RDFS.domain, RDFS.range, RDFS.subClassOf):
                    continue
                kind = Literal if predicate in (RDFS.label, RDFS.comment) else URIRef
                if isinstance(subject, URIRef) and isinstance(obj, kind):
                    terms.setdefault(str(subject), {}).setdefault(str(predicate), set()).add(str(obj))
        classes = project_schema(terms)
        model = doc["model"]
        if not isinstance(model, dict) or model["classIri"] not in classes:
            raise ValueError
        return TtlRelease(release, classes, model, hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OntologyParseError):
        raise ValueError("TTL release unavailable") from None
