# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local release creation — the explicit full-manifest publish entry (task 4.3).

One entry point composes the exact VS01 ``cmd_publish`` order (design §6):

1. every selected revision is resolved against **this** namespace's domain —
   an unregistered ontology or a missing revision is refused, so a foreign
   domain's revision can never slip in;
2. each ontology may appear at most once (one revision per ontology);
3. the revision's artifact digest is re-verified against the provenance
   recorded at revision creation, so a tampered file never reaches a manifest;
4. the whole manifest passes the native :func:`validate_release_terms`
   (ownership, declaration types, cross-graph references);
5. the manifest must contain at least one discoverable class and every
   business property must have a resolvable ``rdfs:domain`` (cross-graph
   allowed — the declaring graph and the class graph may differ);
6. the manifest is written atomically (artifacts first, manifest last), the
   manifest is re-read, cross-checked against the requested graphs and every
   digest is re-verified (:func:`LocalArtifacts.verify_release`);
7. the release is registered idempotently in the control store.

The release name derives deterministically from the requested graph set, so
re-publishing the same set resolves to the same release (same ``releaseId``
and manifest digest) without creating a second registration. Publishing never
touches the ACTIVE pointer or ``updateSeq`` — only a successful deployment
(4.5) may move them.

A ``revisionId`` has the form ``<ontologyId>:<vN>`` — the same shape the VS01
CLI publish argument uses. The release ID is a server-resolved name; callers
never choose graph IRIs, paths or version numbers, and local IDs are never
mapped onto native induction version numbers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from coa_model_runtime.artifacts import (
    GraphEntry,
    LocalArtifacts,
    ManifestIncompleteError,
    ManifestTamperedError,
    ReleaseExistsError,
)
from coa_model_runtime.control import (
    ControlConflictError,
    LocalControl,
    ReleaseGraphRecord,
    UnknownOntologyError,
    UnknownReleaseError,
    validate_revision_name,
)
from coa_model_runtime.graphs import parse_single_graph
from coa_model_runtime.terms import TermKind, TermValidationError, collect_terms, validate_release_terms
from rdflib import RDFS

from .local_revisions import CONTROL_DB_NAME, ONTOLOGY_FILE, OPERATOR

BUSINESS_PROPERTY_KINDS = frozenset({TermKind.OBJECT_PROPERTY, TermKind.DATATYPE_PROPERTY})

# An updateSeq of 0 and a null active release mean "no deployment ever happened"
# (same initial state the local-model contract page shape models).
INITIAL_SEQ = 0


class ReleaseError(Exception):
    """A caller-safe release failure."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies.

        Kinds: ``"mismatched"`` (bad request shape), ``"duplicate"`` (one
        ontology selected twice), ``"not_found"`` (ontology or revision absent
        from this domain), ``"tampered"`` (artifact or manifest digest
        mismatch), ``"terms"`` (native term validation failed), ``"terms_shape"``
        (no discoverable class / a business property without a resolvable
        domain) and ``"conflict"`` (registration or manifest conflict).
        """
        super().__init__(message)
        self.kind = kind


def release_name_for(domain_key: str, entries: list[GraphEntry]) -> str:
    """Derive the deterministic release name from the requested graph set.

    Same set → same name → the control registration and manifest digest are
    identical on re-publish, which is what makes a replay answer with the
    original ``releaseId`` instead of a second release.
    """
    payload = sorted([entry.ontology_id, entry.revision] for entry in entries)
    canonical = json.dumps([domain_key, payload], separators=(",", ":"))
    return "r-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class LocalReleaseService:
    """Publishes explicit, complete revision sets as local releases."""

    def __init__(
        self,
        control_state_dir: Path | str,
        *,
        operator: str = OPERATOR,
        control_factory: Any | None = None,
    ) -> None:
        """Bind the control state directory and the fixed server operator."""
        self._control_state = Path(control_state_dir)
        self._artifacts = LocalArtifacts(self._control_state)
        self._operator = operator
        self._control_factory = control_factory

    # ------------------------------------------------------------------
    # Helpers

    def _open_control(self) -> Any:
        if self._control_factory is not None:
            return self._control_factory()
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
            raise ReleaseError("not_found", f"Namespace {namespace_uuid!r} is not registered in the control store.")
        return record.domain_key

    @staticmethod
    def _parse_revision_id(value: str) -> tuple[str, str]:
        """Split ``<ontologyId>:<vN>`` at its last colon.

        Business ontology IDs may be URNs such as ``urn:sales:order:live``;
        only the trailing ``vN`` segment is the local revision. Splitting at
        the first colon would treat part of the URN as the revision name.
        """
        ontology_id, separator, revision = value.rpartition(":")
        if not separator or not ontology_id or not revision:
            raise ReleaseError("mismatched", f"Invalid revisionId {value!r}: expected <ontologyId>:<revision>.")
        try:
            validate_revision_name(revision)
        except ValueError as exc:
            raise ReleaseError("mismatched", str(exc)) from exc
        return ontology_id, revision

    def _verify_revision_artifacts(self, domain_key: str, ontology_id: str, revision: str) -> None:
        """The revision must exist and its artifact must match the recorded digest."""
        names = self._artifacts.revision_files(domain_key, ontology_id, revision)
        if ONTOLOGY_FILE not in names or "provenance.json" not in names:
            raise ReleaseError(
                "not_found",
                f"Revision {ontology_id}/{revision} of {domain_key!r} is incomplete or does not exist.",
            )
        turtle = self._artifacts.read_revision_file(domain_key, ontology_id, revision, ONTOLOGY_FILE) or ""
        provenance_raw = self._artifacts.read_revision_file(domain_key, ontology_id, revision, "provenance.json") or ""
        try:
            provenance = json.loads(provenance_raw)
        except json.JSONDecodeError as exc:
            raise ReleaseError(
                "tampered", f"Revision {ontology_id}/{revision} has an unreadable provenance record."
            ) from exc
        actual = hashlib.sha256(turtle.encode("utf-8")).hexdigest()
        if actual != provenance.get("contentDigest"):
            raise ReleaseError(
                "tampered",
                f"Revision {ontology_id}/{revision} no longer matches the digest recorded at creation; "
                "the artifact was modified after the revision was saved.",
            )

    @staticmethod
    def _manifest_matches(manifest: dict[str, Any], entries: list[GraphEntry]) -> bool:
        """The stored manifest must describe exactly the requested graph set."""
        stored = {
            (graph.get("ontologyId"), graph.get("graphIri"), graph.get("revision"))
            for graph in manifest.get("graphs", [])
            if isinstance(graph, dict)
        }
        proposed = {(entry.ontology_id, entry.graph_iri, entry.revision) for entry in entries}
        return stored == proposed

    @staticmethod
    def _check_manifest_discoverability(collected: list[Any]) -> None:
        """Whole-manifest checks the per-graph collector cannot express.

        - at least one discoverable class (``owl:Class``) somewhere in the
          release — an empty model must never publish;
        - every business property (``owl:ObjectProperty`` / ``owl:DatatypeProperty``)
          has at least one ``rdfs:domain`` resolving to a class declared in the
          release — cross-graph allowed, annotations are not business properties.
        """
        kinds: dict[str, set[TermKind]] = {}
        for entry in collected:
            for term, term_kinds in entry.declarations.items():
                kinds.setdefault(term, set()).update(term_kinds)
        classes = {term for term, term_kinds in kinds.items() if TermKind.CLASS in term_kinds}
        if not classes:
            raise ReleaseError(
                "terms_shape",
                "The release manifest contains no discoverable class; a release must declare at least one owl:Class.",
            )
        business_properties = {term for term, term_kinds in kinds.items() if term_kinds & BUSINESS_PROPERTY_KINDS}
        domains: dict[str, set[str]] = {}
        for entry in collected:
            for reference in entry.references:
                if reference.predicate == str(RDFS.domain):
                    domains.setdefault(reference.subject, set()).add(reference.target)
        unowned = []
        for prop in sorted(business_properties):
            targets = domains.get(prop, set())
            if not any(target in classes for target in targets):
                unowned.append(prop)
        if unowned:
            raise ReleaseError(
                "terms_shape",
                f"{len(unowned)} business property/ies have no resolvable rdfs:domain in this release: "
                f"{', '.join(unowned)}; declare owl:Class domains (cross-graph allowed).",
            )

    def _write_and_verify(self, domain_key: str, release: str, entries: list[GraphEntry]) -> str:
        """Write the manifest atomically, re-read it, and re-verify every digest."""
        try:
            self._artifacts.write_release(domain_key, release, entries)
            manifest = self._artifacts.read_release_manifest(domain_key, release)
        except ReleaseExistsError:
            # Same graph set → same name: acceptable only if the stored
            # release is exactly this manifest (replay); anything else conflicts.
            manifest = self._artifacts.read_release_manifest(domain_key, release)
            if manifest is None or not self._manifest_matches(manifest, entries):
                raise ReleaseError(
                    "conflict",
                    f"Release {release!r} of {domain_key!r} already exists with a different manifest.",
                ) from None
        if manifest is None or not self._manifest_matches(manifest, entries):
            raise ReleaseError("conflict", f"Release {release!r} manifest does not match the requested graphs.")
        try:
            self._artifacts.verify_release(domain_key, release)
        except (ManifestIncompleteError, ManifestTamperedError) as exc:
            raise ReleaseError(
                "tampered", f"Release {release!r} artifacts do not match their manifest digests: {exc}"
            ) from exc
        digest = self._artifacts.manifest_sha256(domain_key, release)
        if digest is None:  # pragma: no cover - verify_release just passed
            raise ReleaseError("conflict", f"Release {release!r} was written without a readable manifest.")
        return digest

    # ------------------------------------------------------------------
    # Creation

    def create_release(self, namespace_uuid: str, body: dict[str, Any]) -> dict[str, Any]:
        """Publish one explicit, complete, same-domain revision set."""
        revision_ids = body.get("revisionIds")
        if not isinstance(revision_ids, list) or not revision_ids:
            raise ReleaseError("mismatched", "revisionIds must be a non-empty list of <ontologyId>:<revision>.")
        parsed = [self._parse_revision_id(str(item)) for item in revision_ids]
        domain_key = self._domain_key(namespace_uuid)

        control = self._open_control()
        try:
            registered = {record.ontology_id: record.graph_iri for record in control.ontologies(domain_key)}
            active = control.active(domain_key)
            active_release_id = None if active is None else active.active_release
            update_seq = INITIAL_SEQ if active is None else active.update_seq
            active_graphs: dict[str, str] = {}
            if active_release_id is not None:
                try:
                    active_graphs = {
                        record.ontology_id: record.revision
                        for record in control.release_graphs(domain_key, active_release_id)
                    }
                except UnknownReleaseError:  # pragma: no cover - a pointer always names a registered release
                    active_graphs = {}

            entries: list[GraphEntry] = []
            collected = []
            for ontology_id, revision in parsed:
                if any(entry.ontology_id == ontology_id for entry in entries):
                    raise ReleaseError(
                        "duplicate",
                        f"Ontology {ontology_id!r} is selected more than once; "
                        "a release takes at most one revision per ontology.",
                    )
                graph_iri = registered.get(ontology_id)
                if graph_iri is None:
                    raise ReleaseError(
                        "not_found",
                        f"Ontology {ontology_id!r} is not registered in {domain_key!r}; it cannot join this release.",
                    )
                self._verify_revision_artifacts(domain_key, ontology_id, revision)
                turtle = self._artifacts.read_revision_file(domain_key, ontology_id, revision, ONTOLOGY_FILE) or ""
                entries.append(GraphEntry(ontology_id=ontology_id, graph_iri=graph_iri, revision=revision))
                collected.append(collect_terms(ontology_id, graph_iri, parse_single_graph(turtle)))

            try:
                validate_release_terms(collected)
            except TermValidationError as exc:
                raise ReleaseError("terms", f"The release failed term validation: {exc}") from exc
            self._check_manifest_discoverability(collected)

            release = release_name_for(domain_key, entries)
            digest = self._write_and_verify(domain_key, release, entries)
            try:
                control.register_release(
                    domain_key,
                    release,
                    digest,
                    operator=self._operator,
                    graphs=[
                        ReleaseGraphRecord(
                            domain_key=domain_key,
                            release=release,
                            ontology_id=entry.ontology_id,
                            graph_iri=entry.graph_iri,
                            revision=entry.revision,
                        )
                        for entry in entries
                    ],
                )
            except ControlConflictError as exc:
                raise ReleaseError("conflict", str(exc)) from exc
            except UnknownOntologyError as exc:  # pragma: no cover - registered above
                raise ReleaseError("not_found", str(exc)) from exc

            requested = {entry.ontology_id: entry.revision for entry in entries}
            changes = {
                "added": [
                    {"ontologyId": oid, "revision": rev}
                    for oid, rev in sorted(requested.items())
                    if oid not in active_graphs
                ],
                "replaced": [
                    {"ontologyId": oid, "from": active_graphs[oid], "to": rev}
                    for oid, rev in sorted(requested.items())
                    if oid in active_graphs and active_graphs[oid] != rev
                ],
                "removed": [
                    {"ontologyId": oid, "revision": rev}
                    for oid, rev in sorted(active_graphs.items())
                    if oid not in requested
                ],
            }
            return {
                "releaseId": release,
                "manifestSha256": digest,
                "graphs": [
                    {"ontologyId": entry.ontology_id, "graphIri": entry.graph_iri, "revision": entry.revision}
                    for entry in entries
                ],
                "activeReleaseId": active_release_id,
                "updateSeq": update_seq,
                "changes": changes,
            }
        finally:
            if hasattr(control, "close"):
                control.close()


__all__ = ["BUSINESS_PROPERTY_KINDS", "LocalReleaseService", "ReleaseError", "release_name_for"]
