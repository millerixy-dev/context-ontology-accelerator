# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resolve the namespace's ACTIVE release into one read-only Explorer snapshot.

Route B (VS-ONTOLOGY-016): the Explorer reads the same ACTIVE row every other
reader resolves, verifies the committed manifest and every declared graph file
before a byte is parsed, and parses one file once no matter how many models
reference it. Every refusal raises :class:`ValueError` so the reader's
fail-closed error mapping applies: an absent pointer, a foreign domain, a moved
digest, an unknown manifest format or a deployment that switched while the
request was reading never degrade into an empty result.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdflib import OWL, RDF, RDFS, URIRef

from .active import confirm_active, read_active
from .graphs import OntologyParseError, graph_iri_for, parse_single_graph

# The one multi-model manifest format this reader knows; a manifest without
# ``formatVersion`` is the single-model release the TTL manifest builder writes.
V2_FORMAT = 2
# A release file is parsed into memory, so both the bytes and the triples it
# yields are bounded before anything is handed to a caller.
MAX_GRAPH_BYTES = 16 * 1024 * 1024
MAX_TRIPLES = 1_000_000

_CLASS_TYPES = (OWL.Class, RDFS.Class)


@dataclass(frozen=True)
class ExplorerGraph:
    """One manifest graph entry, resolved to the triples of its verified file."""

    ontology_id: str
    graph_iri: str
    path: Path
    sha256: str
    triples: tuple[tuple[Any, Any, Any], ...]


@dataclass(frozen=True)
class ExplorerSnapshot:
    """The namespace's ACTIVE release as an immutable, request-local view."""

    namespace: str
    deployment_id: str
    version: int
    digest: str
    release: str
    graphs: tuple[ExplorerGraph, ...]
    release_root: Path

    def confirm(self) -> None:
        """Refuse unless the namespace still serves exactly this deployment."""
        confirm_active(self.namespace, self.deployment_id, self.digest, release_root=self.release_root)


def read_explorer_snapshot(namespace: str, *, release_root: Path) -> ExplorerSnapshot:
    """Resolve the namespace's ACTIVE release and parse its declared graphs once.

    Args:
        namespace: The namespace whose ACTIVE row names the served deployment.
        release_root: The shared release root the ACTIVE artifact ref resolves under.

    Returns:
        The immutable snapshot; :meth:`ExplorerSnapshot.confirm` re-verifies it.

    Raises:
        ValueError: the pointer, the manifest, a declared file or the parse
            refuses. Nothing partial is returned.
    """
    artifact = read_active(namespace, release_root=release_root)
    raw = artifact.path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != artifact.digest:
        raise ValueError(f"namespace {namespace} ACTIVE release moved while it was being read")
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"namespace {namespace} ACTIVE release manifest is not JSON: {type(e).__name__}") from e
    if not isinstance(doc, dict):
        raise ValueError(f"namespace {namespace} ACTIVE release manifest is not an object")
    if doc.get("namespaceId") != namespace or doc.get("domainKey") != namespace:
        raise ValueError(f"namespace {namespace} ACTIVE release manifest names another domain")
    release = doc.get("release")
    if not isinstance(release, str) or not release.strip():
        raise ValueError(f"namespace {namespace} ACTIVE release manifest has no release name")
    entries = doc.get("graphs")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"namespace {namespace} ACTIVE release manifest declares no graphs")

    model = _format_model(doc, entries, artifact.version)
    declared = _declared_entries(namespace, entries)
    root = artifact.path.resolve(strict=True).parent
    by_path: dict[Path, str] = {}
    for _ontology_id, file, _iri, sha256 in declared:
        target = _contained(root, file)
        if by_path.setdefault(target, sha256) != sha256:
            raise ValueError(f"namespace {namespace} ACTIVE release declares {file!r} with conflicting digests")
    if len(by_path) != 1:
        raise ValueError(
            f"namespace {namespace} ACTIVE release serves {len(by_path)} files; "
            "the Explorer cannot attribute them to one ontology"
        )
    ((target, sha256),) = by_path.items()
    triples = _verified_triples(namespace, target, sha256)
    if model is not None and not any((URIRef(model), RDF.type, t) in triples for t in _CLASS_TYPES):
        raise ValueError(f"namespace {namespace} ACTIVE release maps a class its ontology does not declare")

    graphs = tuple(ExplorerGraph(ontology_id, iri, target, sha256, triples) for ontology_id, _f, iri, _s in declared)
    return ExplorerSnapshot(
        namespace=namespace,
        deployment_id=artifact.deployment_id,
        version=artifact.version,
        digest=artifact.digest,
        release=release,
        graphs=graphs,
        release_root=release_root,
    )


def _format_model(doc: dict[str, Any], entries: list[Any], version: int) -> str | None:
    """Validate the manifest format and return the single-model class IRI, if any.

    Raises:
        ValueError: the format is unknown, the declared models and graphs disagree,
            or a multi-model manifest names a release other than this version's.
    """
    if "formatVersion" not in doc:
        if "models" in doc:
            raise ValueError("TTL release manifest declares models without a format version")
        model = doc.get("model")
        if not isinstance(model, dict) or not isinstance(model.get("classIri"), str) or not model["classIri"]:
            raise ValueError("TTL release manifest has no single-model class IRI")
        if len(entries) != 1:
            raise ValueError("single-model TTL release manifest declares more than one graph")
        return model["classIri"]
    format_version = doc["formatVersion"]
    if not isinstance(format_version, int) or isinstance(format_version, bool) or format_version != V2_FORMAT:
        raise ValueError(f"unsupported TTL release format version {format_version!r}")
    # A multi-model manifest names the engine version it was built from, so a
    # release built for another version cannot be served under this pointer.
    if doc.get("release") != f"v{version}":
        raise ValueError(f"v2 TTL release manifest names release {doc.get('release')!r}, not version {version}")
    models = doc.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError("v2 TTL release manifest declares no models")
    codes: list[str] = []
    for model in models:
        code = model.get("code") if isinstance(model, dict) else None
        if not isinstance(code, str) or not code:
            raise ValueError("v2 TTL release manifest declares a model without a code")
        codes.append(code)
    declared = [entry.get("ontologyId") if isinstance(entry, dict) else None for entry in entries]
    if len(set(codes)) != len(codes) or sorted(codes) != sorted(str(d) for d in declared):
        raise ValueError("v2 TTL release manifest models and graphs disagree")
    return None


def _declared_entries(namespace: str, entries: list[Any]) -> list[tuple[str, str, str, str]]:
    """Validate every entry's identity and declared file, before any file is read.

    Returns:
        ``(ontology_id, file, graph_iri, sha256)`` per entry, in manifest order.

    Raises:
        ValueError: an entry is malformed, duplicated, or names a foreign graph.
    """
    declared: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("TTL release manifest declares a graph entry that is not an object")
        ontology_id = _entry_field(entry, "ontologyId")
        file = _entry_field(entry, "file")
        iri = _entry_field(entry, "graphIri")
        sha256 = _entry_field(entry, "sha256")
        if iri != graph_iri_for(namespace, ontology_id):
            raise ValueError(f"TTL release manifest declares graph {iri!r} for ontology {ontology_id!r}")
        if iri in seen:
            raise ValueError(f"TTL release manifest declares graph {iri!r} twice")
        seen.add(iri)
        declared.append((ontology_id, file, iri, sha256))
    return declared


def _entry_field(entry: dict[str, Any], key: str) -> str:
    """One non-empty string field of a graph entry."""
    value = entry.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"TTL release manifest declares a graph entry without {key}")
    return value


def _contained(root: Path, file: str) -> Path:
    """Resolve one artifact-relative file, refusing anything outside the artifact."""
    relative = Path(file)
    if relative.is_absolute():
        raise ValueError(f"release artifact file {file!r} must be artifact-relative")
    try:
        target = (root / relative).resolve(strict=True)
    except OSError as e:
        raise ValueError(f"release artifact file {file!r} is unavailable: {type(e).__name__}") from e
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError(f"release artifact file {file!r} escapes its deployment")
    return target


def _verified_triples(namespace: str, target: Path, sha256: str) -> tuple[tuple[Any, Any, Any], ...]:
    """Verify one declared file's bytes against its digest, then parse exactly those bytes."""
    data = target.read_bytes()
    if len(data) > MAX_GRAPH_BYTES:
        raise ValueError(f"namespace {namespace} release file {target.name!r} exceeds {MAX_GRAPH_BYTES} bytes")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"namespace {namespace} release file {target.name!r} does not match its declared digest")
    try:
        graph = parse_single_graph(data)
    except OntologyParseError as e:
        raise ValueError(f"namespace {namespace} release file {target.name!r} is not well-formed Turtle: {e}") from e
    if not graph:
        raise ValueError(f"namespace {namespace} release file {target.name!r} declares no triples")
    if len(graph) > MAX_TRIPLES:
        raise ValueError(f"namespace {namespace} release file {target.name!r} exceeds {MAX_TRIPLES} triples")
    return tuple(graph)
