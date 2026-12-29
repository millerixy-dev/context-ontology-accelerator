# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The builder the ontology engine injects for TTL releases (VS-ONTOLOGY-012).

The engine resolves ``COA_TTL_MANIFEST_BUILDER`` to
:func:`build_engine_release` without importing this package. The boundary
adapts the two file-name conventions — the engine snapshot exports
``mappings.r2rml`` while the manifest builder reads ``r2rml-mappings.ttl`` —
and resolves the namespace's reviewed candidate from ``SDM_BINDING_MANIFEST``.
One namespace serves one model in this slice, so anything other than exactly
one candidate is a configuration error, not something to pick from. The
release recorded in ``release.json`` stays the candidate's reviewed SDM
release; the engine's ontology version never overwrites it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .binding_manifest import BindingManifest
from .ttl_manifest import prepare

BINDING_MANIFEST_ENV = "SDM_BINDING_MANIFEST"


class TtlReleaseBuilderError(RuntimeError):
    """The builder cannot resolve the namespace's reviewed candidate."""


def build_engine_release(
    namespace: str, version: int, deployment_id: str, staged_dir: Path, artifact_dir: Path
) -> None:
    """Copy the staged snapshot under the manifest builder's names, then build the release.

    Raises:
        TtlReleaseBuilderError: ``SDM_BINDING_MANIFEST`` is unset, or the
            namespace does not carry exactly one reviewed candidate.
    """
    path = os.getenv(BINDING_MANIFEST_ENV, "").strip()
    if not path:
        raise TtlReleaseBuilderError(f"{BINDING_MANIFEST_ENV} is not set; a TTL release needs the reviewed bindings")
    candidates: dict[str, dict[str, Any]] = BindingManifest(path).candidates_for(namespace)
    if not candidates:
        raise TtlReleaseBuilderError(
            f"namespace {namespace} has no reviewed SDM candidate in {path}; only a verified binding may deploy"
        )
    if len(candidates) > 1:
        raise TtlReleaseBuilderError(
            f"namespace {namespace} has {len(candidates)} reviewed candidates "
            f"({', '.join(sorted(candidates))}); this release serves one model"
        )
    candidate = next(iter(candidates.values()))

    shutil.copy2(staged_dir / "ontology.ttl", artifact_dir / "ontology.ttl")
    shutil.copy2(staged_dir / "mappings.r2rml", artifact_dir / "r2rml-mappings.ttl")
    prepare(candidate, domain=namespace, revision=artifact_dir, output=artifact_dir / "release.json")
