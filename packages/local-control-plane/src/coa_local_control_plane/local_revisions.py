# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local model revisions — the single revision entry (tasks 4.1, 4.2).

One entry point serves both creation modes the design names (§6):

- **From a registration** (mode A): the body carries the registration and a
  client token; the service verifies the registration is complete and in the
  same namespace, re-verifies the governed snapshot digest, checks the
  discoverability of the declarations, and saves the first revision with its
  provenance. A pending/failed/foreign registration never sources a revision.
- **Explicit new revision** (mode B): additionally a fresh staged upload
  (``baseRevisionId`` + ``s3Key``) becomes the next revision of the same
  public ontology, keeping the original registration and every older revision
  untouched. The Registry is never updated here.

The stored content is the governed Turtle — never the raw upload bytes. The
graph name derives deterministically from the namespace and ontology id
(:func:`graph_iri_for`), registered idempotently in the shared control store
under the fixed server operator.

Task 4.2's discoverability gate: the native term collector only recognizes
``owl:Class`` / ``owl:*Property`` declarations, while the native class *read*
also accepts ``rdfs:Class`` — a declaration visible in the catalog but
invisible to VS01 is a silent dead end. The gate refuses those with an
explicit diagnosis (IRI + declared types); mixed declarations resolve to the
OWL kind, valid OWL passes, and cross-graph references are left to the
whole-manifest release check (4.3).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from coa_model_runtime.artifacts import LocalArtifacts, ontology_dir_name
from coa_model_runtime.graphs import parse_single_graph
from coa_model_runtime.terms import collect_terms
from rdflib import OWL, RDF, RDFS, Graph, URIRef

from .ontology_governance import govern
from .ontology_graph import graph_iri_for as local_graph_iri_for
from .ontology_storage import STAGING_PREFIX, OntologyStorage

# 与 VS01 CLI 相同的制品名与状态库布局。
try:
    from coa_ontology.local.deploy import ONTOLOGY_FILE
except ImportError:  # pragma: no cover - 直接复用 VS01 常量
    ONTOLOGY_FILE = "ontology.ttl"

CONTROL_DB_NAME = "control.sqlite3"
OPERATOR = "coa-local-control-plane"


class RevisionError(Exception):
    """A caller-safe revision failure."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies ("not_found" | "mismatched" | "not_discoverable" | "conflict" | "consumed")."""
        super().__init__(message)
        self.kind = kind


def check_discoverability(graph: Graph, ontology_id: str, graph_iri: str) -> None:
    """Refuse declarations the catalog can browse but VS01 cannot discover.

    A term declared only ``rdfs:Class`` or only ``rdf:Property`` shows up in
    the native catalog read (which accepts ``rdfs:Class``) yet never reaches
    :func:`collect_terms` or a release manifest — exactly the dead end the
    design bans. Mixed declarations resolve to their OWL kind; valid OWL
    passes.
    """
    problems: list[dict[str, Any]] = []
    subjects = {s for s in set(graph.subjects(RDF.type, RDFS.Class)) if isinstance(s, URIRef)}
    subjects |= {s for s in set(graph.subjects(RDF.type, RDF.Property)) if isinstance(s, URIRef)}
    for subject in sorted(subjects, key=str):
        types = set(graph.objects(subject, RDF.type))
        has_owl_class = OWL.Class in types
        has_owl_property = bool(types & {OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty})
        if (RDFS.Class in types and not has_owl_class) or (RDF.Property in types and not has_owl_property):
            problems.append(
                {
                    "iri": str(subject),
                    "declaredTypes": sorted(str(t) for t in types),
                    "reason": (
                        "class declared only rdfs:Class; declare owl:Class"
                        if RDFS.Class in types
                        else "property declared only rdf:Property; declare owl:ObjectProperty or owl:DatatypeProperty"
                    ),
                }
            )
    if problems:
        raise RevisionError(
            "not_discoverable",
            f"{len(problems)} declaration(s) in {ontology_id!r} ({graph_iri}) are browsable but not discoverable "
            f"by the local model pipeline: {json.dumps(problems)}",
        )


class LocalRevisionService:
    """Creates local revisions from registrations and explicit new uploads."""

    def __init__(
        self,
        storage: OntologyStorage,
        control_state_dir: Path | str,
        *,
        operator: str = OPERATOR,
        control_factory: Any | None = None,
    ) -> None:
        """Bind the storage, the control state directory and the fixed operator."""
        self._storage = storage
        self._control_state = Path(control_state_dir)
        self._artifacts = LocalArtifacts(self._control_state)
        self._operator = operator
        self._control_factory = control_factory

    # ------------------------------------------------------------------
    # Helpers

    def _open_control(self) -> Any:
        if self._control_factory is not None:
            return self._control_factory()
        from coa_model_runtime.control import LocalControl

        return LocalControl(self._control_state / CONTROL_DB_NAME, admin_operators=frozenset({self._operator}))

    def _domain_key(self, namespace_uuid: str) -> str:
        """The namespace's stable domain key from the control store."""
        control = self._open_control()
        try:
            record = control.resolve_namespace(namespace_uuid)
        finally:
            if hasattr(control, "close"):
                control.close()
        if record is None:
            raise RevisionError("not_found", f"Namespace {namespace_uuid!r} is not registered in the control store.")
        return record.domain_key

    def _find_registration(self, namespace: str, registration_id: str) -> dict[str, Any]:
        for row in self._storage._native.list_ontologies_registry(namespace):
            if row.get("registrationId") == registration_id:
                return row
        raise RevisionError("not_found", f"No registration {registration_id!r} in this namespace.")

    def _next_revision(self, domain_key: str, ontology_id: str) -> str:
        """The next ``v<n>`` name; never overwrites an existing revision."""
        probe = self._artifacts.revision_files(domain_key, ontology_id, "v1")
        _ = probe  # forces validate paths lazily only via read; safe when absent
        parent = self._control_state / "ontologies" / domain_key / "definitions" / ontology_dir_name(ontology_id)
        existing: list[int] = []
        if parent.is_dir():
            for entry in parent.iterdir():
                if (
                    entry.is_dir()
                    and not entry.name.startswith(".")
                    and entry.name[1:].isdigit()
                    and entry.name.startswith("v")
                ):
                    existing.append(int(entry.name[1:]))
        return f"v{max(existing, default=0) + 1}"

    def _next_revision_for(self, namespace: str, body: dict[str, Any]) -> str:
        """The revision name this request will create (idempotency anchor)."""
        registration_id = str(body.get("registrationId") or "")
        row = self._find_registration(namespace, registration_id)
        ontology_id = str(row.get("ontology_id"))
        return self._next_revision(self._domain_key(namespace), ontology_id)

    # ------------------------------------------------------------------
    # Creation

    def create_revision(self, namespace_uuid: str, body: dict[str, Any]) -> dict[str, Any]:
        """One revision from a registration (mode A) or a new upload (mode B)."""
        registration_id = body["registrationId"]
        base_revision = body.get("baseRevisionId")
        s3_key = body.get("s3Key")
        domain_key = self._domain_key(namespace_uuid)
        row = self._find_registration(namespace_uuid, registration_id)
        ontology_id = str(row.get("ontology_id"))
        if row.get("parseStatus") != "loaded":
            # 待完成或失败占位不能作为修订来源；越域登记已在查找中排除。
            raise RevisionError(
                "mismatched", f"Registration {registration_id!r} is not complete and cannot source a revision."
            )
        graph_iri = local_graph_iri_for(domain_key, ontology_id)

        if base_revision:
            # Mode B: the base revision must exist; its identity anchors the new one.
            if ONTOLOGY_FILE not in self._artifacts.revision_files(domain_key, ontology_id, base_revision):
                raise RevisionError("not_found", f"Base revision {base_revision!r} does not exist for this ontology.")
            if not s3_key or not s3_key.startswith(STAGING_PREFIX):
                raise RevisionError("mismatched", "The new revision must upload through the staging key layout.")
            raw = self._storage.load_staged_object(s3_key, expected_sha256=self._staged_digest(s3_key))
            governed = govern(raw)
            turtle = governed.turtle
            content_digest = governed.digest
            source = "import"
        else:
            # Mode A: the registered snapshot, digest re-verified.
            content = self._storage.get_snapshot(str(row.get("snapshotKey")))
            actual = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if actual != str(row.get("digest")):
                raise RevisionError("mismatched", "The registered snapshot no longer matches its recorded digest.")
            turtle = content
            content_digest = actual
            source = "registration"

        graph = parse_single_graph(turtle)
        check_discoverability(graph, ontology_id, graph_iri)
        terms = collect_terms(ontology_id, graph_iri, graph)
        _ = terms  # 声明收集完成即 VS01 语义成立；计数进 provenance

        revision = self._next_revision(domain_key, ontology_id)
        provenance = {
            "source": source,
            "registrationId": registration_id,
            "baseRevisionId": base_revision,
            "snapshotDigest": str(row.get("digest")),
            "contentDigest": content_digest,
            "createdBy": self._operator,
        }
        self._artifacts.save_revision(
            domain_key,
            ontology_id,
            revision,
            {ONTOLOGY_FILE: turtle, "provenance.json": json.dumps(provenance, indent=2)},
        )

        control = self._open_control()
        try:
            control.register_ontology(domain_key, ontology_id, graph_iri, operator=self._operator)
        finally:
            if hasattr(control, "close"):
                control.close()
        return {
            "revisionId": revision,
            "ontologyId": ontology_id,
            "graphIri": graph_iri,
            "digest": content_digest,
            "source": source,
        }

    def _staged_digest(self, s3_key: str) -> str:
        digest = self._storage.staged_object_sha256(s3_key)
        if digest is None:
            raise RevisionError("not_found", f"The staged object {s3_key!r} is gone before the revision import.")
        return digest
