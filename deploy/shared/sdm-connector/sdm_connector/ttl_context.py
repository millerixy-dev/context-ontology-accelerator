# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Single-model retrieval for the native Tier 2 SQL writer.

Two serving sources share one binding trust chain: a static manifest file
(:class:`TtlWriter`, the pre-012 shape) and the engine's ACTIVE pointer
(:class:`ActiveTtlWriter`, route B) — the registry row is the only serving
source, so a redeploy, a rollback or a revoke refuses in-flight requests
instead of falling back to a cached file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coa_model_runtime.active import confirm_active, read_active
from coa_model_runtime.ttl import TtlRelease, read_release
from coa_serve.clients.base import SQLWriterClient, VectorHit
from coa_serve.tier2.nl_to_sql.sql_generator import SQLGenerator


@dataclass(frozen=True)
class ScopedClass:
    """A single reviewed class is the entire retrieval set for this request."""

    namespace: str
    hit: VectorHit

    def get_hits(self, namespace: str) -> list[VectorHit]:
        """Never provide an unscoped or fallback hit."""
        return [self.hit] if namespace == self.namespace else []


def _bind_snapshot(
    namespace: str,
    source: str,
    record: dict[str, Any],
    allowed: frozenset[str],
    snapshot: TtlRelease,
    llm: SQLWriterClient,
    confirm: Callable[[], None],
) -> tuple[SQLGenerator, Callable[[], None]]:
    """Fail before inference for incomplete, stale or ambiguous bindings."""
    model = snapshot.model
    fp = record["fingerprint"]
    code = record["code"]
    if (
        record["namespaceId"] != namespace
        or record["sourceId"] != source
        or model["sourceId"] != source
        or model["code"] != code
        or snapshot.release != fp["release"]
        or model["modelVersion"] != fp["modelVersion"]
        or model["discoveryDigest"] != fp["discoveryDigest"]
    ):
        raise ValueError("stale TTL model")
    cls = snapshot.classes[model["classIri"]]
    props = {p["uri"]: p for p in cls["properties"]}
    mapping = model["columns"]
    approved = set(fp["approvedColumns"])
    if not allowed or not allowed <= approved or set(mapping) != approved or len(set(mapping.values())) != len(mapping):
        raise ValueError("incomplete TTL mapping")
    columns = []
    for name, datatype, _ in fp["columns"]:
        if name in allowed:
            prop = props[mapping[name]]
            columns.append(f"{name}:{datatype} ({prop['label']} {prop.get('description', '')} {prop.get('range', '')})")
    if len(columns) != len(allowed):
        raise ValueError("unknown TTL column")
    database = fp["database"]
    hit = VectorHit(
        id=cls["uri"],
        text=f"Table: {code} | Database: {database} (write it as {database}.{code}) | "
        f"Description: {cls['label']} {cls.get('description', '')} | Columns: "
        f"{', '.join(columns)}",
        score=1.0,
        metadata={"entity_type": "class", "data_source_id": source, "uri": cls["uri"]},
    )
    return SQLGenerator(llm, None, direct_source=ScopedClass(namespace, hit), dialect="trino"), confirm


@dataclass(frozen=True)
class TtlWriter:
    """Bind a deployed writer to the current readiness record and both scope proofs."""

    path: Path
    llm: SQLWriterClient

    def bind(
        self, namespace: str, source: str, record: dict[str, Any], allowed: frozenset[str]
    ) -> tuple[SQLGenerator, Callable[[], None]]:
        """Fail before inference for incomplete, stale or ambiguous bindings."""
        snapshot = read_release(self.path, namespace)

        def confirm() -> None:
            if read_release(self.path, namespace).digest != snapshot.digest:
                raise ValueError("TTL release changed")

        return _bind_snapshot(namespace, source, record, allowed, snapshot, self.llm, confirm)


@dataclass(frozen=True)
class ActiveTtlWriter:
    """Bind through the engine's ACTIVE pointer; the registry row is the only source."""

    root: Path
    llm: SQLWriterClient

    def bind(
        self, namespace: str, source: str, record: dict[str, Any], allowed: frozenset[str]
    ) -> tuple[SQLGenerator, Callable[[], None]]:
        """Resolve ACTIVE once per request, then refuse any pointer or digest movement."""
        artifact = read_active(namespace, release_root=self.root)
        snapshot = read_release(artifact.path, namespace)

        def confirm() -> None:
            confirm_active(namespace, artifact.deployment_id, snapshot.digest, release_root=self.root)

        return _bind_snapshot(namespace, source, record, allowed, snapshot, self.llm, confirm)
