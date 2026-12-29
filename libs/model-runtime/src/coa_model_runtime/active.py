# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resolve the engine's ACTIVE pointer to the served TTL release.

Route B (VS-ONTOLOGY-012): the registry row the engine commits transactionally
is the only source of the active version. Both readers — MCP discovery and SQL
Serve — resolve the same row here, read the immutable per-deployment artifact
under the shared release root and verify its digest against the row before
anything is parsed or served. Every refusal raises :class:`ValueError` so the
readers' existing fail-closed error mapping applies: a lost registry, a revoked
namespace or a moved pointer refuses the request instead of falling back to a
cached file or a graph service.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3

from .control import validate_public_uuid

TABLE_ENV = "DYNAMODB_TABLE"
DEFAULT_TABLE = "ontology-engine"
REGION_ENV = "DYNAMODB_REGION"
REGION_FALLBACK_ENV = "NA_REGION"
RELEASE_ROOT_ENV = "COA_TTL_RELEASE_ROOT"

# The engine's ids are ``YYYYmmddTHHMMSSZ-hex8``; any path-safe id letters keep
# older or future formats readable while refusing separators and traversal.
_DEPLOYMENT_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_ACTIVE_SK = "ACTIVE"


@dataclass(frozen=True)
class ActiveArtifact:
    """The ACTIVE row resolved to one immutable release artifact."""

    namespace: str
    deployment_id: str
    version: int
    path: Path
    digest: str


def release_root_from_env() -> Path:
    """The shared release root configured for this reader; callers check presence first."""
    raw = os.getenv(RELEASE_ROOT_ENV, "").strip()
    if not raw:
        raise ValueError(f"{RELEASE_ROOT_ENV} is not set; ACTIVE release resolution needs the shared release root")
    root = Path(raw)
    if not root.is_absolute():
        raise ValueError(f"{RELEASE_ROOT_ENV} must be an absolute path, got {raw!r}")
    return root


def read_active(namespace: str, *, release_root: Path) -> ActiveArtifact:
    """Resolve the namespace's ACTIVE row to its verified release artifact.

    The row's ``artifact_ref`` must name exactly this namespace and deployment
    under the shared root, and the file's digest must equal the row's — a
    committed pointer whose bytes moved refuses instead of serving.
    """
    validate_public_uuid(namespace)
    row = _active_row(namespace)
    deployment_id = row.get("deployment_id")
    if not isinstance(deployment_id, str) or not _DEPLOYMENT_ID.fullmatch(deployment_id):
        raise ValueError(f"namespace {namespace} has an unusable ACTIVE deployment id {deployment_id!r}")
    ref = row.get("artifact_ref")
    if ref != f"{namespace}/{deployment_id}/release.json":
        raise ValueError(f"namespace {namespace} has an unusable ACTIVE artifact ref {ref!r}")
    path = _contained(release_root, str(ref))
    data = path.read_bytes()
    digest = row.get("digest")
    if not isinstance(digest, str) or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"namespace {namespace} ACTIVE release does not match its committed digest")
    version = row.get("version")
    if isinstance(version, Decimal):  # DynamoDB numbers deserialize as Decimal
        version = int(version)
    if not isinstance(version, int) or isinstance(version, bool):
        raise ValueError(f"namespace {namespace} has an unusable ACTIVE version {version!r}")
    return ActiveArtifact(namespace, deployment_id, version, path, digest)


def confirm_active(namespace: str, deployment_id: str, digest: str, *, release_root: Path) -> None:
    """Re-verify that the namespace still serves exactly this deployment.

    One registry read answers every serving question for an in-flight request:
    a redeploy, a rollback or a revoke moved the pointer; a corrupted artifact
    no longer matches the row's digest; a lost registry cannot answer at all.
    All three refuse.
    """
    validate_public_uuid(namespace)
    row = _active_row(namespace)
    if row.get("deployment_id") != deployment_id:
        raise ValueError(
            f"namespace {namespace} now serves deployment {row.get('deployment_id')!r}; "
            f"the {deployment_id!r} request is stale"
        )
    if not isinstance(digest, str) or row.get("digest") != digest:
        raise ValueError(f"namespace {namespace} no longer serves the release digest of deployment {deployment_id!r}")
    _verify_row_artifact(row, release_root)


def verify_deployment(namespace: str, deployment_id: str, *, release_root: Path) -> str:
    """The reader-confirm half of a deployment: read exactly the named candidate.

    The caller is told only the trusted deployment identity and resolves the
    candidate from the shared root itself; no arbitrary file path crosses the
    boundary. Returns the manifest's digest for the engine to compare; the
    candidate is never consulted for business routing.
    """
    validate_public_uuid(namespace)
    if not isinstance(deployment_id, str) or not _DEPLOYMENT_ID.fullmatch(deployment_id):
        raise ValueError(f"unusable deployment id {deployment_id!r}")
    path = _contained(release_root, f"{namespace}/{deployment_id}/release.json")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _contained(release_root: Path, ref: str) -> Path:
    """Resolve one release-root-relative ref, refusing anything outside the root."""
    root = release_root.resolve()
    path = (root / ref).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"release artifact {ref!r} is unavailable under {str(root)!r}")
    return path


def _verify_row_artifact(row: dict[str, Any], release_root: Path) -> None:
    ref = row.get("artifact_ref")
    if not isinstance(ref, str):
        raise ValueError("the ACTIVE row has no artifact ref")
    path = _contained(release_root, ref)
    digest = row.get("digest")
    if not isinstance(digest, str) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"release artifact {ref!r} no longer matches the ACTIVE digest")


def _active_row(namespace: str) -> dict[str, Any]:
    """One consistent read of the engine's ACTIVE row; transport failures refuse."""
    table_name = os.getenv(TABLE_ENV, DEFAULT_TABLE)
    region = os.getenv(REGION_ENV, os.getenv(REGION_FALLBACK_ENV, "us-east-1"))
    try:
        table = boto3.resource("dynamodb", region_name=region).Table(table_name)
        item = table.get_item(
            Key={"PK": f"NAMESPACE#{namespace}", "SK": _ACTIVE_SK},
            ConsistentRead=True,
        ).get("Item")
    except Exception as e:  # noqa: BLE001 - any registry failure must refuse, never serve stale
        raise ValueError(f"ACTIVE row for namespace {namespace} is unreadable: {type(e).__name__}: {e}") from e
    if not item:
        raise ValueError(f"namespace {namespace} has no ACTIVE deployment")
    return item
