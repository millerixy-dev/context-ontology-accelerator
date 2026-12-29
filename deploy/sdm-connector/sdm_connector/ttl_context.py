# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Single-model retrieval for the native Tier 2 SQL writer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coa_model_runtime.ttl import read_release
from coa_serve.clients.base import VectorHit
from coa_serve.tier2.nl_to_sql.sql_generator import SQLGenerator


@dataclass(frozen=True)
class ScopedClass:
    """A single reviewed class is the entire retrieval set for this request."""

    namespace: str
    hit: VectorHit

    async def search(self, query_vector: list[float], *, namespace: str = "", **options: Any) -> list[VectorHit]:
        """Never provide an unscoped or fallback hit."""
        if namespace != self.namespace or options.get("entity_type") != "class" or not options.get("require_mapped"):
            return []
        return [self.hit]

    async def health_check(self) -> dict[str, Any]:
        """This request's immutable projection is already loaded."""
        return {"status": "ok"}


@dataclass(frozen=True)
class TtlWriter:
    """Bind a deployed writer to the current readiness record and both scope proofs."""

    path: Path
    llm: Any

    def bind(
        self, namespace: str, source: str, record: dict[str, Any], allowed: frozenset[str]
    ) -> tuple[SQLGenerator, Callable[[], None]]:
        """Fail before inference for incomplete, stale or ambiguous bindings."""
        snapshot = read_release(self.path, namespace)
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
        if (
            not allowed
            or not allowed <= approved
            or set(mapping) != approved
            or len(set(mapping.values())) != len(mapping)
        ):
            raise ValueError("incomplete TTL mapping")
        columns = []
        for name, datatype, _ in fp["columns"]:
            if name in allowed:
                prop = props[mapping[name]]
                columns.append(
                    f"{name}:{datatype} ({prop['label']} {prop.get('description', '')} {prop.get('range', '')})"
                )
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

        def verify() -> None:
            if read_release(self.path, namespace).digest != snapshot.digest:
                raise ValueError("TTL release changed")

        return SQLGenerator(self.llm, ScopedClass(namespace, hit), dialect="trino"), verify
