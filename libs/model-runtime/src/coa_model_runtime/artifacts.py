# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local immutable ontology revisions and atomic release manifests (VS01).

Filesystem counterpart of :mod:`coa_ontology.versions.storage`: revision
directories under ``<state>/ontologies/<domain>/definitions/`` are immutable,
and a release directory under ``releases/`` becomes visible only through an
atomic rename of a fully written staging directory whose manifest was
written last. The manifest records, per graph, the ontology ID, graph IRI,
revision and every artifact's relative path, byte length and SHA-256; the
same bookkeeping applies to release-local artifacts such as LPG schema and
mapping files. ``verify_release`` re-checks every digest before a release may
be used, so a tampered or truncated artifact never passes for deployed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from coa_common import validate_namespace_name

from .control import validate_release_name

_REVISION_RE = re.compile(r"^v[0-9]+$")
MANIFEST_NAME = "manifest.json"


class ArtifactExistsError(Exception):
    """A revision directory already exists; revisions are immutable."""


class ReleaseExistsError(Exception):
    """A release directory already exists; releases are never overwritten."""


class ManifestIncompleteError(Exception):
    """The release directory exists but its manifest is absent or unreadable."""


class ManifestTamperedError(Exception):
    """An artifact does not match the manifest (path, length or digest)."""


@dataclass(frozen=True)
class GraphEntry:
    """One named graph in a release: which ontology revision it is drawn from."""

    ontology_id: str
    graph_iri: str
    revision: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _checked_file_name(name: str) -> str:
    if not name or "/" in name or name in {".", ".."} or "\\" in name:
        raise ValueError(f"Invalid artifact file name {name!r}: must be a single path segment")
    return name


def _validate_revision(value: str) -> None:
    if not _REVISION_RE.fullmatch(value):
        raise ValueError(f"Invalid revision name {value!r}: must match ^v[0-9]+$")


def ontology_dir_name(ontology_id: str) -> str:
    """The stable, path-safe directory segment for a business ontology ID.

    Uploaded ontology IDs may be URNs (``urn:sales:order``); percent-encoding
    keeps them as one directory segment without changing the layout of simple
    IDs already on disk.
    """
    if not ontology_id or ontology_id in {".", ".."} or "/" in ontology_id or "\\" in ontology_id:
        raise ValueError(f"Invalid ontologyId segment {ontology_id!r}")
    return quote(ontology_id, safe="")


class LocalArtifacts:
    """Artifact store rooted at ``<state>/ontologies``; one instance per domain root parent."""

    def __init__(self, state_dir: Path | str) -> None:
        """Open the store for a state directory (created if absent)."""
        self._state = Path(state_dir)
        self._root = self._state / "ontologies"
        self._root.mkdir(parents=True, exist_ok=True)

    # ── revisions ─────────────────────────────────────────────────────────────

    def _revision_dir(self, domain_key: str, ontology_id: str, revision: str) -> Path:
        return self._root / domain_key / "definitions" / ontology_dir_name(ontology_id) / revision

    def save_revision(self, domain_key: str, ontology_id: str, revision: str, files: dict[str, bytes | str]) -> None:
        """Atomically create one immutable revision directory; never overwrite an existing one.

        Files are written into a staging directory first and the directory is
        renamed into place only once every file is on disk, so an interrupted
        save leaves at most hidden staging garbage and never a partial revision.
        """
        validate_namespace_name(domain_key)
        ontology_dir_name(ontology_id)
        _validate_revision(revision)
        if not files:
            raise ValueError("A revision must contain at least one artifact file")
        payload = {
            _checked_file_name(name): data if isinstance(data, bytes) else data.encode("utf-8")
            for name, data in files.items()
        }
        target = self._revision_dir(domain_key, ontology_id, revision)
        if target.is_dir():
            raise ArtifactExistsError(f"Revision {ontology_id}/{revision} of {domain_key!r} already exists")
        staging = target.parent / f".{revision}.staging-{uuid.uuid4().hex}"
        staging.mkdir(parents=True)
        try:
            for name in sorted(payload):
                (staging / name).write_bytes(payload[name])
            if target.exists():
                raise ArtifactExistsError(f"Revision {ontology_id}/{revision} of {domain_key!r} already exists")
            os.rename(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def revision_files(self, domain_key: str, ontology_id: str, revision: str) -> list[str]:
        """List the artifact file names of one revision in sorted order."""
        target = self._revision_dir(domain_key, ontology_id, revision)
        if not target.is_dir():
            return []
        return sorted(p.name for p in target.iterdir() if p.is_file() and not p.name.startswith("."))

    def read_revision_file(self, domain_key: str, ontology_id: str, revision: str, name: str) -> str | None:
        """Return one revision file's text, or None when the revision or file is absent."""
        path = self._revision_dir(domain_key, ontology_id, revision) / _checked_file_name(name)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    # ── releases ──────────────────────────────────────────────────────────────

    def _release_dir(self, domain_key: str, release: str) -> Path:
        return self._root / domain_key / "releases" / release

    def write_release(
        self,
        domain_key: str,
        release: str,
        graphs: list[GraphEntry],
        release_files: dict[str, bytes | str] | None = None,
    ) -> Path:
        """Atomically publish a release: all artifacts first, the manifest last, then one rename.

        Every graph entry must reference an existing revision; the manifest
        records each artifact's relative path, byte length and SHA-256. Release-
        local files (LPG schema/mapping, constraints) are written into the
        release directory and get the same bookkeeping. The directory only
        becomes visible under ``releases/<release>`` after the rename, so an
        interrupted publish never leaves a usable-but-incomplete release.
        """
        validate_namespace_name(domain_key)
        validate_release_name(release)
        if not graphs:
            raise ValueError("A release manifest must list at least one graph")
        extra = {
            _checked_file_name(name): data if isinstance(data, bytes) else data.encode("utf-8")
            for name, data in (release_files or {}).items()
        }
        final = self._release_dir(domain_key, release)
        if final.exists():
            raise ReleaseExistsError(f"Release {release!r} of {domain_key!r} already exists")

        manifest: dict[str, Any] = {"domain": domain_key, "release": release, "graphs": [], "releaseArtifacts": []}
        for entry in graphs:
            ontology_dir_name(entry.ontology_id)
            _validate_revision(entry.revision)
            names = self.revision_files(domain_key, entry.ontology_id, entry.revision)
            if not names:
                raise ManifestIncompleteError(
                    f"Graph {entry.ontology_id!r} references revision {entry.revision!r} which has no artifacts"
                )
            artifacts = [
                {
                    "name": name,
                    "path": f"definitions/{ontology_dir_name(entry.ontology_id)}/{entry.revision}/{name}",
                    "bytes": (self._revision_dir(domain_key, entry.ontology_id, entry.revision) / name).stat().st_size,
                    "sha256": _sha256(
                        (self._revision_dir(domain_key, entry.ontology_id, entry.revision) / name).read_bytes()
                    ),
                }
                for name in names
            ]
            manifest["graphs"] = [
                *manifest["graphs"],
                {
                    "ontologyId": entry.ontology_id,
                    "graphIri": entry.graph_iri,
                    "revision": entry.revision,
                    "artifacts": artifacts,
                },
            ]
        release_artifacts = [
            {
                "name": name,
                "path": f"releases/{release}/{name}",
                "bytes": len(extra[name]),
                "sha256": _sha256(extra[name]),
            }
            for name in sorted(extra)
        ]
        manifest["releaseArtifacts"] = release_artifacts

        staging = final.parent / f".staging-{release}-{uuid.uuid4().hex}"
        staging.mkdir(parents=True)
        try:
            for name in sorted(extra):
                (staging / name).write_bytes(extra[name])
            (staging / MANIFEST_NAME).write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
            )
            if final.exists():
                raise ReleaseExistsError(f"Release {release!r} of {domain_key!r} already exists")
            os.rename(staging, final)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return final

    def read_release_manifest(self, domain_key: str, release: str) -> dict[str, Any] | None:
        """Return the parsed manifest, None when the release was never published.

        Raises ``ManifestIncompleteError`` when the release directory exists
        without a readable manifest — a residual directory is never treated
        as an effective release.
        """
        final = self._release_dir(domain_key, release)
        if not final.is_dir():
            return None
        manifest_path = final / MANIFEST_NAME
        if not manifest_path.is_file():
            raise ManifestIncompleteError(f"Release {release!r} of {domain_key!r} has no manifest")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ManifestIncompleteError(f"Release {release!r} of {domain_key!r} has an unreadable manifest") from e
        if not isinstance(manifest, dict) or manifest.get("domain") != domain_key or manifest.get("release") != release:
            raise ManifestIncompleteError(f"Release {release!r} of {domain_key!r} has a mismatched manifest")
        return manifest

    def manifest_sha256(self, domain_key: str, release: str) -> str | None:
        """Return the SHA-256 of the manifest file itself, or None when the release is absent."""
        manifest_path = self._release_dir(domain_key, release) / MANIFEST_NAME
        if not manifest_path.is_file():
            return None
        return _sha256(manifest_path.read_bytes())

    def verify_release(self, domain_key: str, release: str) -> None:
        """Re-check every manifest entry against the bytes on disk.

        Raises ``ManifestIncompleteError`` for an absent or unreadable
        release/manifest and ``ManifestTamperedError`` when any artifact is
        missing, has a different byte length or a different digest, or when a
        manifest path escapes the domain directory.
        """
        manifest = self.read_release_manifest(domain_key, release)
        if manifest is None:
            raise ManifestIncompleteError(f"Release {release!r} of {domain_key!r} was never published")
        domain_root = self._root / domain_key
        entries: list[dict[str, Any]] = []
        for graph in manifest.get("graphs", []):
            graph_artifacts = graph.get("artifacts") if isinstance(graph, dict) else None
            if not isinstance(graph_artifacts, list):
                raise ManifestIncompleteError(f"Release {release!r}: graph entry without artifacts")
            entries.extend(a for a in graph_artifacts if isinstance(a, dict))
        release_artifacts = manifest.get("releaseArtifacts", [])
        if not isinstance(release_artifacts, list):
            raise ManifestIncompleteError(f"Release {release!r}: releaseArtifacts is not a list")
        entries.extend(a for a in release_artifacts if isinstance(a, dict))
        if not entries:
            raise ManifestIncompleteError(f"Release {release!r}: manifest lists no artifacts")
        for entry in entries:
            rel_path = entry.get("path")
            if not isinstance(rel_path, str) or rel_path.startswith("/") or ".." in Path(rel_path).parts:
                raise ManifestTamperedError(
                    f"Release {release!r}: manifest path {rel_path!r} escapes the domain directory"
                )
            artifact = domain_root / rel_path
            if not artifact.is_file():
                raise ManifestTamperedError(f"Release {release!r}: artifact {rel_path!r} is missing")
            data = artifact.read_bytes()
            if entry.get("bytes") != len(data) or entry.get("sha256") != _sha256(data):
                raise ManifestTamperedError(f"Release {release!r}: artifact {rel_path!r} does not match its digest")
