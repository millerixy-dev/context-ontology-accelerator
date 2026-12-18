# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read the effective model for an explicit Cypher query, from the server side only.

Everything a Cypher answer rests on is resolved here before a statement is
compiled: the business-domain UUID becomes a registered domain key, the server's
own configuration names the one query source for that domain, and the active
graph binding supplies the verification report that pins the release, deployment
sequence, manifest digest, graph generation and read-only proof.

The reader is strictly read-only and strictly verifying. It opens the control
database in read-only mode, re-checks every release artifact against the digest
in the manifest, and compares the schema and mapping digests with the ones the
verification report recorded. A missing, conflicting, deactivated or superseded
input ends the read; it never falls back to a local draft, a same-named older
revision or a previous successful answer.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from coa_model_runtime import (
    GraphRegistry,
    GraphSourceError,
    GraphTarget,
    LocalArtifacts,
    LocalControl,
    MappingError,
    VerificationRecord,
    sha256,
    validate_mapping,
)
from coa_model_runtime import (
    resolve as resolve_binding,
)
from coa_model_runtime.lpg import GraphSchema, OntologyMapping

from .online_check import OnlineCheckError, guard_read_endpoint, probe_declarations

# The release-local artifact names a Cypher compilation reads. They travel with
# the release, so a mapping change is a new release, never an in-place edit.
SCHEMA_ARTIFACT = "lpg-schema.json"
MAPPING_ARTIFACT = "lpg-mapping.json"
LEXICON_ARTIFACT = "query-lexicon.json"


class ModelUnavailableError(Exception):
    """The effective model for this request cannot be read or does not hold together.

    Deliberately carries no detail about which part was missing: the caller
    reports ``MODEL_UNAVAILABLE`` and nothing else.
    """

    def __init__(self, reason: str):
        """Record the internal reason for the log; it is never sent to the caller."""
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class EffectiveModel:
    """One verified, immutable model snapshot for a single request."""

    domain: str
    graph_source: str
    release: str
    deployment_seq: int
    manifest_sha256: str
    generation: str
    report_digest: str
    target: GraphTarget
    schema: GraphSchema
    mapping: OntologyMapping
    lexicon: dict[str, Any]
    read_endpoint: str


class ModelReader:
    """Resolves and verifies the effective model for a business domain."""

    def __init__(
        self,
        *,
        state_dir: Path,
        query_sources: dict[str, str],
        registry: GraphRegistry,
        probe_transport: httpx.BaseTransport | None = None,
    ):
        """Configure the reader.

        Args:
            state_dir: Root of the local model state (control library and releases).
            query_sources: The server's own map of domain key to the single
                permitted query source. A domain absent here is refused rather
                than guessed.
            registry: The operator-approved graph targets, without credentials.
            probe_transport: HTTP transport for the online declaration probe.
                Production leaves it unset and uses the real endpoint; tests
                inject a fake so no probe ever leaves the process.
        """
        self._state_dir = Path(state_dir)
        self._query_sources = dict(query_sources)
        self._registry = registry
        self._probe_transport = probe_transport
        # One verified model per domain, keyed by everything the verification
        # pinned: the pointer may move, so the entry invalidates itself.
        self._cache: dict[tuple[Any, ...], EffectiveModel] = {}

    @property
    def _control_db(self) -> Path:
        """Path of the control library inside the state directory."""
        return self._state_dir / "control.sqlite3"

    def resolve_domain(self, namespace_uuid: str) -> str:
        """Resolve a public business-domain UUID to its registered domain key.

        Raises:
            ModelUnavailableError: The UUID is not registered, or the control
                library cannot be read.
        """
        try:
            with LocalControl(self._control_db, read_only=True) as control:
                record = control.resolve_namespace(namespace_uuid)
        except Exception as error:  # noqa: BLE001 - any read failure is "unavailable"
            raise ModelUnavailableError(f"namespace_lookup:{type(error).__name__}") from error
        if record is None:
            raise ModelUnavailableError("namespace_unregistered")
        return record.domain_key

    def read(
        self,
        namespace_uuid: str,
        *,
        deadline: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> EffectiveModel:
        """Resolve and verify the effective model for one request.

        The verification result is cached under the binding's own pin (release,
        deployment sequence, manifest digest, report digest); a deployment
        switch misses the key, so a hot cache can never serve a moved pointer.
        Every request still re-checks the release bytes, the online declarations
        and the deadline — a cached model is verified data, not a cached answer.

        Args:
            namespace_uuid: The public business-domain UUID.
            deadline: A ``time.monotonic()`` instant the read must finish by.
            transport: HTTP transport for the online probe; tests inject a fake.

        Raises:
            ModelUnavailableError: Any step failed — an unregistered domain, a
                missing or conflicting source, an inactive or superseded
                binding, a release whose artifacts do not match their digests,
                an online declaration the endpoint no longer answers, or a
                deadline that ran out.
        """

        def check_deadline() -> None:
            if deadline is not None and time.monotonic() >= deadline:
                raise ModelUnavailableError("deadline_exceeded")

        domain = self.resolve_domain(namespace_uuid)
        check_deadline()

        # The server names the one source it will query for this domain. An
        # absent entry is a refusal, not a search: two candidate sources would
        # make the answer's provenance a guess.
        source = self._query_sources.get(domain)
        if not source:
            raise ModelUnavailableError("source_not_configured")

        try:
            report = resolve_binding(self._control_db, domain, source)
        except GraphSourceError as error:
            raise ModelUnavailableError(f"binding:{error}") from error
        except Exception as error:  # noqa: BLE001 - a control-library read failure is "unavailable"
            raise ModelUnavailableError(f"binding_read:{type(error).__name__}") from error
        check_deadline()

        artifacts = LocalArtifacts(self._state_dir)
        release = report.mapping.release
        self._verify_release(artifacts, domain, release, report)
        check_deadline()

        cache_key = (
            domain,
            source,
            release,
            report.mapping.deployment_seq,
            report.mapping.manifest_sha256,
            report.digest(),
        )
        model = self._cache.get(cache_key)
        if model is None:
            model = self._assemble(artifacts, domain, source, release, report)
            self._cache = {cache_key: model}
        check_deadline()

        # The online endpoint and its declarations are checked on every request:
        # the cached model says what must still be true where the data lives.
        try:
            guarded = guard_read_endpoint(model.read_endpoint)
            probe_declarations(guarded, model.lexicon, deadline=deadline, transport=transport or self._probe_transport)
        except OnlineCheckError as error:
            raise ModelUnavailableError(f"online:{error.reason}") from error
        return model

    def _assemble(
        self,
        artifacts: LocalArtifacts,
        domain: str,
        source: str,
        release: str,
        report: VerificationRecord,
    ) -> EffectiveModel:
        """Parse and fully verify the release's bytes into one model snapshot."""
        schema_bytes = self._read_release_artifact(artifacts, domain, release, SCHEMA_ARTIFACT)
        mapping_bytes = self._read_release_artifact(artifacts, domain, release, MAPPING_ARTIFACT)
        lexicon_bytes = self._read_release_artifact(artifacts, domain, release, LEXICON_ARTIFACT)

        try:
            schema = GraphSchema.model_validate_json(schema_bytes)
            mapping = OntologyMapping.model_validate_json(mapping_bytes)
            lexicon = json.loads(lexicon_bytes)
        except Exception as error:  # noqa: BLE001 - an unparsable artifact is "unavailable"
            raise ModelUnavailableError(f"artifact_parse:{type(error).__name__}") from error

        # The schema and mapping must be the very bytes the verification report
        # recorded, or the report says nothing about what would be compiled.
        if sha256(schema_bytes) != report.schema_sha256:
            raise ModelUnavailableError("schema_digest_mismatch")
        if sha256(mapping_bytes) != report.mapping_sha256:
            raise ModelUnavailableError("mapping_digest_mismatch")

        try:
            with LocalControl(self._control_db, read_only=True) as control:
                evidence = validate_mapping(control, artifacts, domain, source, schema, mapping)
        except MappingError as error:
            raise ModelUnavailableError(f"mapping:{error}") from error
        except Exception as error:  # noqa: BLE001 - any verification failure is "unavailable"
            raise ModelUnavailableError(f"mapping_verify:{type(error).__name__}") from error

        # The evidence is re-derived now; it must be the same deployment the
        # binding was activated against, or the pointer moved mid-read.
        if (evidence.release, evidence.deployment_seq, evidence.manifest_sha256) != (
            report.mapping.release,
            report.mapping.deployment_seq,
            report.mapping.manifest_sha256,
        ):
            raise ModelUnavailableError("deployment_changed_during_read")

        if not self._lexicon_matches(lexicon, evidence):
            raise ModelUnavailableError("lexicon_scope_mismatch")

        try:
            target = self._registry.resolve(domain, source, report.generation)
        except GraphSourceError as error:
            raise ModelUnavailableError(f"target:{error}") from error

        return EffectiveModel(
            domain=domain,
            graph_source=source,
            release=release,
            deployment_seq=report.mapping.deployment_seq,
            manifest_sha256=report.mapping.manifest_sha256,
            generation=report.generation,
            report_digest=report.digest(),
            target=target,
            schema=schema,
            mapping=mapping,
            lexicon=lexicon,
            read_endpoint=self._read_endpoint(domain),
        )

    def _read_endpoint(self, domain: str) -> str:
        """The current deployment's read endpoint, where the ontology is served."""
        try:
            with LocalControl(self._control_db, read_only=True) as control:
                deployment = control.current_deployment(domain)
        except Exception as error:  # noqa: BLE001
            raise ModelUnavailableError(f"deployment_read:{type(error).__name__}") from error
        endpoint = getattr(deployment, "read_endpoint", None) if deployment else None
        if not endpoint:
            raise ModelUnavailableError("read_endpoint_missing")
        return str(endpoint)

    @staticmethod
    def _verify_release(artifacts: LocalArtifacts, domain: str, release: str, report: VerificationRecord) -> None:
        """Re-check the release's bytes against its manifest and the report's digest."""
        try:
            artifacts.verify_release(domain, release)
        except Exception as error:  # noqa: BLE001 - incomplete or tampered is "unavailable"
            raise ModelUnavailableError(f"release_verify:{type(error).__name__}") from error
        manifest_digest = artifacts.manifest_sha256(domain, release)
        if not manifest_digest or manifest_digest != report.mapping.manifest_sha256:
            raise ModelUnavailableError("manifest_digest_mismatch")
        # A manifest that parses but lists nothing to read would otherwise pass
        # verification and fail later with a confusing parse error.
        manifest = artifacts.read_release_manifest(domain, release)
        if not manifest:
            raise ModelUnavailableError("manifest_missing")
        listed = {entry.get("name") for entry in manifest.get("releaseArtifacts", []) if isinstance(entry, dict)}
        for name in (SCHEMA_ARTIFACT, MAPPING_ARTIFACT, LEXICON_ARTIFACT):
            if name not in listed:
                raise ModelUnavailableError(f"release_missing_artifact:{name}")

    @staticmethod
    def _read_release_artifact(artifacts: LocalArtifacts, domain: str, release: str, name: str) -> bytes:
        """Read one release-local artifact by its manifest path, after verification."""
        manifest = artifacts.read_release_manifest(domain, release)
        if not manifest:
            raise ModelUnavailableError("manifest_missing")
        entry = next(
            (
                item
                for item in manifest.get("releaseArtifacts", [])
                if isinstance(item, dict) and item.get("name") == name
            ),
            None,
        )
        if entry is None or not isinstance(entry.get("path"), str):
            raise ModelUnavailableError(f"release_missing_artifact:{name}")
        path = artifacts._root / domain / entry["path"]  # noqa: SLF001 - the manifest path is verified above
        try:
            return path.read_bytes()
        except OSError as error:
            raise ModelUnavailableError(f"artifact_read:{name}") from error

    @staticmethod
    def _lexicon_matches(lexicon: dict[str, Any], evidence: Any) -> bool:
        """Whether the lexicon belongs to this domain and release.

        The manifest digest is not compared here: the lexicon is written into the
        release before the manifest that lists it exists, so it cannot carry its
        own release's digest. ``verify_release`` has already proved these are the
        bytes the manifest pinned, which is what ties them to the deployment.
        """
        return (
            isinstance(lexicon, dict)
            and lexicon.get("domain") == evidence.domain
            and lexicon.get("release") == evidence.release
        )
