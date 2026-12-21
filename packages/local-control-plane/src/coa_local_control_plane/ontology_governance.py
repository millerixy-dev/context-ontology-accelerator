# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Offline governance for the local ontology import path (task 3.4).

The rules are the native ingest rules reused verbatim, not a local copy:

- reserved ids (the governed-metrics id, also percent-encoded up to three
  times) come from :func:`coa_common.constants.is_reserved_ontology_id` and
  are refused at issue, accept and read time — a route must never take them
  as a business id;
- the server-derived ``coa:`` markers (``isMapped``, ``physicalName``,
  ``mappedDomain``, ``mappedRange``, ``queryBackend``, ``dataSourceId``), the
  governed vocabulary and its ``rdfs:subClassOf`` triples are stripped with
  the native :func:`coa_ontology.catalog.ingest._strip_derived_markers`;
  caller-supplied Turtle may never claim the trust-boundary markers;
- ``coa_import:*`` directives have no local resolution (no R2RML mapping, no
  data sources), so instead of the online strip-and-resolve the local path
  refuses them explicitly;
- parsing runs through :func:`coa_model_runtime.graphs.parse_single_graph`,
  which keeps ``owl:imports`` and absolute IRIs as plain triples and never
  dereferences anything — no network access, ever.

The governed Turtle (never the raw upload bytes) is what gets hashed into
the immutable snapshot and served as revision content.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from coa_common.constants import IMPORT_VOCAB_URI, is_reserved_ontology_id
from coa_model_runtime.graphs import OntologyParseError, parse_single_graph


class GovernanceError(Exception):
    """A caller-safe governance rejection."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies ("reserved_id" | "unsupported_import" | "syntax")."""
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class GovernedContent:
    """The governed Turtle, its digest and what the strip removed."""

    turtle: str
    digest: str
    removed_marker_triples: int


def validate_ontology_id(ontology_id: str | None) -> None:
    """Refuse reserved governed-metrics ids, including encoded variants."""
    if not ontology_id or not ontology_id.strip():
        raise GovernanceError("reserved_id", "An ontology id is required.")
    if is_reserved_ontology_id(ontology_id.strip()):
        raise GovernanceError(
            "reserved_id",
            f"ontology id {ontology_id!r} is reserved for the namespace's governed metrics; use another id",
        )


def govern(payload: str) -> GovernedContent:
    """Parse one Turtle document offline, refuse imports, strip derived markers.

    Returns the governed serialization and its digest; the snapshot written
    from it is verifiable against the digest before a registration completes.
    """
    # 函数级导入：coa_ontology 的模块常量（表名、区域）在导入期读进程环境，
    # 必须晚于受控端点环境的安装（design 第 1 节的启动顺序约束）。
    from coa_ontology.catalog.ingest import _strip_derived_markers

    try:
        graph = parse_single_graph(payload)
    except OntologyParseError as error:
        raise GovernanceError("syntax", str(error)) from error
    imports = [t for t in graph if str(t[1]).startswith(IMPORT_VOCAB_URI)]
    if imports:
        subjects = sorted({str(s) for s, _p, _o in imports})
        raise GovernanceError(
            "unsupported_import",
            "coa_import:* directives cannot be resolved locally (no R2RML mapping or data sources): "
            f"{len(imports)} directive triple(s) on {subjects[:5]}",
        )
    removed = _strip_derived_markers(graph)
    turtle = graph.serialize(format="turtle")
    digest = hashlib.sha256(turtle.encode("utf-8")).hexdigest()
    return GovernedContent(turtle=turtle, digest=digest, removed_marker_triples=removed)


def govern_for_registration(payload: str) -> dict[str, Any]:
    """Govern and shape the snapshot fields for the registration flow."""
    content = govern(payload)
    return {
        "turtle": content.turtle,
        "digest": content.digest,
        "removedMarkerTriples": content.removed_marker_triples,
    }
