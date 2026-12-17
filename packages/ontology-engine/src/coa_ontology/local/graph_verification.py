# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS01 S2 handoff validation and bounded comparison of graph facts."""

import hashlib
import json
from collections import Counter
from datetime import date
from typing import Annotated, Any

from pydantic import StrictInt, StrictStr, StringConstraints

from .graph_source import GraphTarget
from .lpg import GraphSchema, Version, _Contract

Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Key = tuple[str | int, ...]

_NODES = """
MATCH (n)
RETURN elementId(n) AS id, labels(n) AS labels,
       n{.customer_id, .order_id, .line_no, .product_id, .supplier_id,
         .order_status, .amount_cents, .order_date} AS fields
LIMIT $limit
"""
_EDGES = """
MATCH (a)-[r]->(b)
RETURN elementId(a) AS source, type(r) AS relation, elementId(b) AS target
LIMIT $limit
"""


class SnapshotError(ValueError):
    """The import handoff or reference snapshot cannot be verified."""


class ImportHandoff(_Contract):
    """Importer handoff metadata. Endpoint and credentials come from the registry."""

    domain: Version
    graph_source: Version
    database: Version
    generation: Version
    batch: Version
    snapshot: Version
    import_mapping_version: Version
    schema_version: Version
    snapshot_sha256: Sha256
    import_mapping_sha256: Sha256
    schema_sha256: Sha256
    seal_ref: Version


class S2Snapshot(_Contract):
    """The relational S2 source tables from one immutable source snapshot."""

    customers: tuple[StrictStr, ...]
    orders: tuple[tuple[StrictStr, StrictStr, date, StrictStr, StrictInt], ...]
    lines: tuple[tuple[StrictStr, StrictInt, StrictStr], ...]
    products: tuple[tuple[StrictStr, StrictStr], ...]
    suppliers: tuple[StrictStr, ...]


def sha256(data: bytes) -> str:
    """Hash supplied artifact bytes."""
    return hashlib.sha256(data).hexdigest()


def check_handoff(
    handoff: ImportHandoff, target: GraphTarget, snapshot: bytes, schema: bytes, import_mapping: bytes
) -> None:
    """Reject a mismatched target or an artifact from another batch."""
    for key in ("domain", "graph_source", "database", "generation"):
        if getattr(handoff, key) != getattr(target, key):
            raise SnapshotError(f"handoff.target: {key}")
    for key, data in (("snapshot", snapshot), ("schema", schema), ("import_mapping", import_mapping)):
        if getattr(handoff, f"{key}_sha256") != sha256(data):
            raise SnapshotError(f"handoff.digest: {key}")


def _value(value: Any) -> Any:
    if type(value) in (str, int, date):
        return value.isoformat() if type(value) is date else value
    if type(value).__module__.startswith("neo4j.time") and type(value).__name__ == "Date":
        return value.iso_format()
    return value


def _expected(snapshot: S2Snapshot) -> tuple[list[tuple], list[tuple]]:
    nodes = [
        *(("Customer", (code,), ()) for code in snapshot.customers),
        *(
            (
                ("SalesOrder", (order,), (status, cents, day.isoformat()))
                for order, _, day, status, cents in snapshot.orders
            )
        ),
        *((("OrderLine", (order, number), ()) for order, number, _ in snapshot.lines)),
        *((("Product", (code,), ()) for code, _ in snapshot.products)),
        *(("Supplier", (code,), ()) for code in snapshot.suppliers),
    ]
    edges = [
        *(("PLACED", ("Customer", (customer,)), ("SalesOrder", (order,))) for order, customer, *_ in snapshot.orders),
        *(
            ("HAS_LINE", ("SalesOrder", (order,)), ("OrderLine", (order, number)))
            for order, number, _ in snapshot.lines
        ),
        *(
            ("FOR_PRODUCT", ("OrderLine", (order, number)), ("Product", (code,)))
            for order, number, code in snapshot.lines
        ),
        *(("SUPPLIED_BY", ("Product", (code,)), ("Supplier", (supplier,))) for code, supplier in snapshot.products),
    ]
    return nodes, edges


def _check_type(value: Any, kind: str) -> bool:
    if kind == "date":
        return type(value) is date or (
            type(value).__module__.startswith("neo4j.time") and type(value).__name__ == "Date"
        )
    return type(value) is (str if kind == "string" else int)


def _redacted_key(label: str, key: Key) -> str:
    return f"{label}:{sha256(repr(key).encode())[:16]}"


class VerificationFacts(_Contract):
    """Aggregate findings and digest without graph instances or credentials."""

    nodes: int
    edges: int
    findings: tuple[str, ...]
    facts_sha256: Sha256


def compare_s2(
    schema: GraphSchema, snapshot: S2Snapshot, rows: list[dict[str, Any]], relations: list[dict[str, Any]]
) -> VerificationFacts:
    """Compare complete keyed node and edge multisets, preserving duplicate detection."""
    nodes: list[tuple] = []
    edges: list[tuple] = []
    findings: list[str] = []
    identities: dict[str, tuple[str, Key]] = {}
    seen_keys = set()
    for row in rows:
        labels = row["labels"]
        label = labels[0] if len(labels) == 1 else ""
        if label not in schema.nodes:
            findings.append("node.label")
            continue
        spec = schema.nodes[label]
        fields = row["fields"]
        key: Key = tuple(fields.get(field) for field in spec.key)
        context = _redacted_key(label, key)
        valid = True
        for name, field in spec.fields.items():
            value = fields.get(name)
            if value is None and not field.required:
                continue
            if not _check_type(value, field.type) or (field.minimum is not None and value < field.minimum):
                findings.append(f"node.field:{context}:{name}")
                valid = False
        if not valid:
            continue
        identity = (label, key)
        if identity in seen_keys:
            findings.append(f"node.duplicate:{context}")
        seen_keys.add(identity)
        identities[row["id"]] = identity
        facts = ()
        if label == "SalesOrder":
            facts = tuple(_value(fields[name]) for name in ("order_status", "amount_cents", "order_date"))
        nodes.append((label, key, facts))

    for row in relations:
        name = row["relation"]
        start = identities.get(row["source"])
        end = identities.get(row["target"])
        relationship = schema.relationships.get(name)
        if start is None or end is None or relationship is None:
            findings.append("edge.unknown_endpoint_or_type")
            continue
        if (start[0], end[0]) != (relationship.source, relationship.target):
            findings.append(f"edge.direction:{name}:{_redacted_key(*start)}")
        edges.append((name, start, end))

    expected_nodes, expected_edges = _expected(snapshot)
    for name, relationship in schema.relationships.items():
        index, label = (2, relationship.target) if relationship.exactly_one == "incoming" else (1, relationship.source)
        degree = Counter(edge[index] for edge in edges if edge[0] == name)
        for identity in seen_keys:
            if identity[0] == label and degree[identity] != 1:
                findings.append(f"edge.cardinality:{name}:{_redacted_key(*identity)}")
    for name, expected, actual in (("node", expected_nodes, nodes), ("edge", expected_edges, edges)):
        missing = Counter(expected) - Counter(actual)
        extra = Counter(actual) - Counter(expected)
        for category, difference in (("missing", missing), ("unexpected", extra)):
            for item in sorted(difference, key=repr):
                key = (item[1], item[2]) if name == "edge" else item[1]
                findings.append(f"{name}.{category}:{item[0]}:{sha256(repr(key).encode())[:16]}")
    data = json.dumps([sorted(nodes, key=repr), sorted(edges, key=repr)], separators=(",", ":"))
    return VerificationFacts(
        nodes=len(rows), edges=len(relations), findings=tuple(sorted(findings)), facts_sha256=sha256(data.encode())
    )


def read_s2(tx: Any, schema: GraphSchema, snapshot: S2Snapshot) -> VerificationFacts:
    """Read with fixed projections and reject results that exceed snapshot bounds."""
    nodes, edges = _expected(snapshot)
    rows = tx.run(_NODES, limit=len(nodes) + 1).data()
    relations = tx.run(_EDGES, limit=len(edges) + 1).data()
    if len(rows) > len(nodes) or len(relations) > len(edges):
        raise SnapshotError("graph.limit_exceeded")
    return compare_s2(schema, snapshot, rows, relations)
