# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""task 2.4 — native vector store ops on self-hosted OpenSearch (security off).

Drives the UNMODIFIED OpenSearchVectorStore (per-namespace index, canonical
Faiss/HNSW mapping, server-side filtered k-NN) against the local
OpenSearch 2.19 container (DISABLE_SECURITY: the AWSV4SignerAuth headers the
client sends are simply ignored). Embeddings come from the local
invoke_model-compatible embed server via BedrockEmbeddingClient +
AWS_ENDPOINT_URL_BEDROCK.

  V1 per-namespace index creation with the canonical mapping
  V2 store_embeddings_batch acknowledged (deployer's item shape)
  V3 search_nearest with server-side filters returns the right types
  V4 delete_embeddings_for_entities removes exactly the scoped rows
  V5 delete_index drops the namespace index; other namespaces isolated

Run:  scripts/vs-onto-engine-local.sh vector-cases
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from coa_ontology.bedrock_embeddings import BedrockEmbeddingClient
from coa_ontology.stores.opensearch_vector import OSS_ENDPOINT, OpenSearchVectorStore

EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"


class Case:
    def __init__(self, cases: list[dict], name: str) -> None:
        self.name = name
        self.cases = cases

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        self.cases.append({"case": f"{self.name}/{label}", "ok": ok, "detail": detail})
        print(f"  {'ok  ' if ok else 'FAIL'} {self.name}/{label}" + (f" ({detail})" if detail else ""))


def case_24(cases: list[dict]) -> None:
    c = Case(cases, "2.4")
    print(f"  endpoint={OSS_ENDPOINT}")
    ns = str(uuid.uuid4())
    ontology_id = "urn:demo:onto"
    embedder = BedrockEmbeddingClient()
    store = OpenSearchVectorStore(namespace=ns)

    # V1 index creation (canonical mapping read-back happens inside)
    store._ensure_index(ns)
    c.check("V1-ensure-index", True, "canonical Faiss/HNSW mapping created and verified")

    # V2 write embeddings in the deployer's item shape
    items = []
    for i in range(4):
        text = f"Class C{i}: customer order entity {i}"
        items.append(
            {
                "entity_uri": f"urn:coa:{ns}:class/C{i}",
                "entity_type": "class",
                "embedding_type": "search_document",
                "model_id": embedder.model_id,
                "ontology_id": ontology_id,
                "text": text,
                "vector": embedder.embed_texts([text])[0],
            }
        )
    for i in range(2):
        text = f"Metric M{i}: revenue total {i}"
        items.append(
            {
                "entity_uri": f"urn:coa:{ns}:metric/M{i}",
                "entity_type": "metric",
                "embedding_type": "search_document",
                "model_id": embedder.model_id,
                "ontology_id": ontology_id,
                "text": text,
                "vector": embedder.embed_texts([text])[0],
            }
        )
    ack = store.store_embeddings_batch(items)
    c.check("V2-bulk-acknowledged", len(ack) == len(items), f"{len(ack)} docs acknowledged")

    # V3 filtered k-NN via search_nearest (native semantics: same embedding_type
    # as the stored docs — the query filters on embedding_type too)
    time.sleep(1)  # refresh
    qv = embedder.embed_texts(["customer order entity"])[0]
    hits_class = store.search_nearest(
        qv, "search_document", embedder.model_id, entity_type="class", ontology_id=ontology_id, top_k=10, namespace=ns
    )
    hits_metric = store.search_nearest(
        qv, "search_document", embedder.model_id, entity_type="metric", ontology_id=ontology_id, top_k=10, namespace=ns
    )
    c.check(
        "V3-filtered-knn",
        len(hits_class) == 4
        and all("class/C" in h.entity_uri for h in hits_class)
        and len(hits_metric) == 2
        and all("metric/M" in h.entity_uri for h in hits_metric),
        f"class-hits={len(hits_class)} metric-hits={len(hits_metric)}",
    )

    # V4 scoped delete: drop one class entity, verify count and the survivor set
    deleted = store.delete_embeddings_for_entities([f"urn:coa:{ns}:class/C0"], ontology_id, namespace=ns)
    deadline = time.monotonic() + 30
    remaining = []
    while time.monotonic() < deadline:
        remaining = store.list_embeddings_for_ontology(ontology_id, namespace=ns)
        if len(remaining) == 5:
            break
        time.sleep(1)
    c.check(
        "V4-scoped-delete",
        deleted == 1 and len(remaining) == 5 and all("C0" not in r["entity_uri"] for r in remaining),
        f"deleted={deleted} remaining={len(remaining)}",
    )

    # V5 namespace isolation + index teardown
    other_ns = str(uuid.uuid4())
    other = OpenSearchVectorStore(namespace=other_ns)
    other._ensure_index(other_ns)
    c.check(
        "V5-namespace-isolated",
        other.list_embeddings_for_ontology(ontology_id, namespace=other_ns) == [],
        f"other ns empty; store ns={ns}",
    )
    c.check("V5-delete-index", store.delete_index(ns) is True, "namespace index dropped")


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    cases: list[dict] = []
    t0 = time.perf_counter()
    case_24(cases)
    elapsed = time.perf_counter() - t0
    out = EVIDENCE_DIR / "vector-cases.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for row in cases:
            f.write(json.dumps({"ts": datetime.now(UTC).isoformat(), "endpoint": OSS_ENDPOINT, **row}) + "\n")
    ok = sum(1 for r in cases if r["ok"])
    print(f"\n{ok}/{len(cases)} cases passed in {elapsed:.1f}s -> {out}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    main()
