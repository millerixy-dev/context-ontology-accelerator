# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Deployment backends: the storage-specific half of deploying one version.

The native entry (:func:`coa_ontology.versions.deploy.start_deployment`) owns
authorization, version state, delete boundaries, the same-ontology rule, the
deploy lock, task creation, heartbeats, terminal states and audit. Everything
that differs per storage lives behind :class:`DeploymentBackend`, selected once
at process assembly and shared by the precheck and the background worker:

* ``graph`` (default) keeps the live-graph publication as is.
* ``ttl`` publishes immutable TTL artifacts from the already-published version
  files plus the reviewed SDM bindings, has both readers confirm the candidate,
  then lands ACTIVE, the DEPLOY row and the lock release in one transaction.

The TTL manifest builder is injected through ``COA_TTL_MANIFEST_BUILDER``
(``"module:attr"``): the engine never imports the SDM deployment package; the
process assembly provides the callable. Unknown backend values, or a TTL
configuration missing any required part, fail at startup.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from coa_ontology import dynamo_store
from coa_ontology.versions import registry, storage

DEPLOY_BACKEND_ENV = "ONTOLOGY_DEPLOY_BACKEND"
MANIFEST_BUILDER_ENV = "COA_TTL_MANIFEST_BUILDER"
RELEASE_ROOT_ENV = "COA_TTL_RELEASE_ROOT"
READER_VERIFY_URLS_ENV = "COA_TTL_READER_VERIFY_URLS"
VERIFY_TIMEOUT_ENV = "COA_TTL_VERIFY_TIMEOUT_SECONDS"
DEFAULT_VERIFY_TIMEOUT_SECONDS = 10.0


class DeployBackendConfigError(Exception):
    """The deployment backend configuration is missing or invalid; refuse to start."""


@dataclass
class DeployContext:
    """Everything one deployment's backend needs, built by the native entry.

    ``active`` is the ACTIVE row read under the lock; its ``deployment_id`` is the
    expected previous pointer the conditional commit verifies again atomically.
    ``partial`` reports whether a failed execution may have half-changed what is
    served, so the worker records the failure honestly.
    """

    namespace: str
    deployment_id: str
    version: int
    deployed_by: str
    target: Any  # ``deploy._Target``; loaded version snapshot
    active: dict[str, Any]
    acknowledged_breaking_metrics: set[str] = field(default_factory=set)
    progress: dict[str, str] = field(default_factory=dict)
    partial: bool = False


class DeploymentBackend(Protocol):
    """The two storage-specific operations of one version deployment."""

    name: str

    def validate(self, ctx: DeployContext) -> None:
        """Refuse deployments this storage cannot serve, under the lock, before task creation."""
        ...

    def execute(self, ctx: DeployContext) -> None:
        """Run the storage steps in the worker and land the deployment's own success state."""
        ...


def artifact_dir_for(release_root: Path, namespace: str, deployment_id: str) -> Path:
    """The immutable per-deployment directory one TTL release lives in."""
    return release_root / namespace / deployment_id


def artifact_ref_for(namespace: str, deployment_id: str) -> str:
    """The ACTIVE row's artifact reference: release-root-relative and deployment-scoped."""
    return f"{namespace}/{deployment_id}/release.json"


class TtlBackend:
    """Route B: immutable release artifacts, reader confirmation, one conditional commit."""

    name = "ttl"

    def __init__(
        self,
        *,
        release_root: Path,
        builder: Callable[..., None],
        reader_urls: list[str],
        verify_timeout: float,
    ) -> None:
        """Hold the release root, the injected manifest builder and the readers to confirm."""
        self._release_root = release_root
        self._builder = builder
        self._reader_urls = reader_urls
        self._verify_timeout = verify_timeout

    def validate(self, ctx: DeployContext) -> None:
        """Accept only namespaces whose classes are provably free of graph bindings.

        Trusted evidence, readable without any graph service: no imported or
        uploaded ontology is registered in the namespace (only induced and
        foundational ones are), and the served lineage is not a graph one — an
        ACTIVE row a graph deployment wrote (its own deployment id, no artifact
        ref) means unmigrated graphs that must not be treated as empty. Governed
        metrics are not checked: they live in the graphs such a namespace cannot
        have (imported from coa_ontology.versions.deploy to avoid an import cycle).
        """
        from coa_ontology.versions.deploy import DeployConflictError

        for row in dynamo_store.list_ontologies_registry(ctx.namespace):
            if row.get("ontology_type") == "user_created":
                raise DeployConflictError(
                    f"namespace {ctx.namespace} has a {row.get('ontology_type')} ontology; "
                    "TTL deployment accepts only domains with no graph-backed imports"
                )
        active = ctx.active
        deployment_id = active.get("deployment_id")
        if (
            active.get("version") is not None
            and deployment_id not in (None, "bootstrap")
            and "artifact_ref" not in active
        ):
            raise DeployConflictError(
                f"namespace {ctx.namespace} still serves version {active['version']} from graphs; "
                "its graphs must be migrated before TTL deployment"
            )

    def execute(self, ctx: DeployContext) -> None:
        """Stage the version files, build the release, confirm both readers, commit once.

        Before the commit nothing serves anything differently, so a failure here
        is never partial. The commit is the same one-transaction conditional
        write the graph path fences with, extended to the ACTIVE artifact ref.
        """
        from coa_ontology.versions.deploy import _run_step  # noqa: PLC0415

        namespace, deployment_id = ctx.namespace, ctx.deployment_id
        artifact_dir = artifact_dir_for(self._release_root, namespace, deployment_id)
        with tempfile.TemporaryDirectory(prefix=f"ttl-stage-{namespace}-v{ctx.version}-") as tmp:
            staged = Path(tmp)

            def export() -> None:
                for name in ("ontology.ttl", "mappings.r2rml"):
                    text = storage.require_version_file(namespace, ctx.version, name)
                    (staged / name).write_text(text, encoding="utf-8")

            _run_step(namespace, deployment_id, ctx.progress, "export", export)

            def manifest() -> None:
                artifact_dir.mkdir(parents=True, exist_ok=True)
                self._builder(
                    namespace=namespace,
                    version=ctx.version,
                    deployment_id=deployment_id,
                    staged_dir=staged,
                    artifact_dir=artifact_dir,
                )

            _run_step(namespace, deployment_id, ctx.progress, "manifest", manifest)

            def readers() -> None:
                digest = _release_digest(artifact_dir / "release.json")
                for url in self._reader_urls:
                    _verify_reader(url, namespace, deployment_id, digest, self._verify_timeout)

            _run_step(namespace, deployment_id, ctx.progress, "readers", readers)

            # The commit is terminal: it releases the lock in the same transaction, so it
            # runs directly — no step wrapper, whose post-step checkpoint would fail on
            # the released lock and record a committed deployment as failed. The commit
            # handles its own ambiguous-response retries by reading back ACTIVE.
            registry.commit_ttl_deployment(
                namespace,
                deployment_id,
                version=ctx.version,
                artifact_ref=artifact_ref_for(namespace, deployment_id),
                digest=_release_digest(artifact_dir / "release.json"),
                deployed_by=ctx.deployed_by,
                expected_previous_deployment_id=_previous_deployment_id(ctx.active),
                progress={**ctx.progress, "commit": "done"},
            )
            ctx.progress["commit"] = "done"


def _previous_deployment_id(active: dict[str, Any]) -> str | None:
    """The ACTIVE pointer the conditional commit expects, or None when nothing is served.

    ``None`` covers a fresh namespace and a delete reset (a NULL-typed
    deployment_id); ``bootstrap`` is a real pointer value the transaction can
    condition on, so a first TTL deployment over it stays race-safe.
    """
    deployment_id = active.get("deployment_id")
    return deployment_id if deployment_id else None


def _release_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_reader(url: str, namespace: str, deployment_id: str, digest: str, timeout: float) -> None:
    """One reader must confirm it can serve exactly this deployment's manifest.

    The reader is told only the trusted deployment identity; it resolves the
    candidate from the shared release root itself, so no arbitrary file path
    crosses the boundary.
    """
    body = json.dumps({"namespaceId": namespace, "deploymentId": deployment_id}).encode()
    request = urllib.request.Request(
        url.rstrip("/") + "/ops/deploy-verify",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            doc = json.load(response)
    except Exception as e:  # noqa: BLE001 (every reader failure must fail the step by name)
        raise ValueError(f"reader {url} did not confirm deployment {deployment_id}: {type(e).__name__}: {e}") from e
    if not doc.get("ok") or doc.get("digest") != digest:
        raise ValueError(f"reader {url} did not confirm deployment {deployment_id}: {json.dumps(doc)[:200]}")


def _resolve_builder(spec: str) -> Callable[..., None]:
    """Resolve a ``"module:attr"`` builder spec; the assembly owns the dependency."""
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise DeployBackendConfigError(f"{MANIFEST_BUILDER_ENV} must be 'module:attr', got {spec!r}")
    try:
        module = importlib.import_module(module_name)
        builder = getattr(module, attr)
    except (ImportError, AttributeError) as e:
        raise DeployBackendConfigError(f"{MANIFEST_BUILDER_ENV}={spec!r} is not importable: {e}") from e
    if not callable(builder):
        raise DeployBackendConfigError(f"{MANIFEST_BUILDER_ENV}={spec!r} is not callable")
    return builder


def _build_backend() -> DeploymentBackend:
    value = os.getenv(DEPLOY_BACKEND_ENV, "graph").strip().lower()
    if value == "graph":
        from coa_ontology.versions.deploy import GraphBackend  # noqa: PLC0415

        return GraphBackend()
    if value != "ttl":
        raise DeployBackendConfigError(f"{DEPLOY_BACKEND_ENV}={value!r} is unknown; use 'graph' or 'ttl'")
    root = os.getenv(RELEASE_ROOT_ENV, "").strip()
    if not root:
        raise DeployBackendConfigError(f"{DEPLOY_BACKEND_ENV}=ttl requires {RELEASE_ROOT_ENV}")
    builder_spec = os.getenv(MANIFEST_BUILDER_ENV, "").strip()
    if not builder_spec:
        raise DeployBackendConfigError(f"{DEPLOY_BACKEND_ENV}=ttl requires {MANIFEST_BUILDER_ENV}")
    urls = [u.strip() for u in os.getenv(READER_VERIFY_URLS_ENV, "").split(",") if u.strip()]
    if not urls:
        raise DeployBackendConfigError(f"{DEPLOY_BACKEND_ENV}=ttl requires {READER_VERIFY_URLS_ENV}")
    timeout = float(os.getenv(VERIFY_TIMEOUT_ENV, str(DEFAULT_VERIFY_TIMEOUT_SECONDS)))
    return TtlBackend(
        release_root=Path(root).resolve(),
        builder=_resolve_builder(builder_spec),
        reader_urls=urls,
        verify_timeout=timeout,
    )


_backend: DeploymentBackend | None = None


def select_deploy_backend() -> DeploymentBackend:
    """The process's deployment backend, built once; call at startup to fail fast."""
    global _backend
    if _backend is None:
        _backend = _build_backend()
    return _backend


def reset_deploy_backend() -> None:
    """Drop the cached selection (tests configure the environment before re-selecting)."""
    global _backend
    _backend = None
