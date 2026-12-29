# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Build an immutable local release from an approved SDM candidate and its COA induction artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from coa_model_runtime.graphs import graph_iri_for, parse_single_graph
from coa_model_runtime.ttl import read_release
from rdflib import RDF, Namespace, URIRef

from .binding_manifest import BindingManifest

RR = Namespace("http://www.w3.org/ns/r2rml#")
COA = Namespace("http://coa.amazon.com/vocab/coa#")


def prepare(candidate: dict[str, Any], domain: str, revision: Path, output: Path) -> None:
    """Resolve the single COA table map. Never derive column names from labels."""
    code = candidate["code"]
    graph = parse_single_graph((revision / "r2rml-mappings.ttl").read_bytes())

    def one(subject: Any, predicate: URIRef) -> Any:
        values = list(graph.objects(subject, predicate))
        if len(values) != 1:
            raise ValueError("missing or ambiguous mapping")
        return values[0]

    tables = [
        t
        for t in graph.subjects(RDF.type, RR.TriplesMap)
        if str(one(one(t, RR.logicalTable), RR.tableName)).strip('"') == code
        and str(one(t, COA.datasourceId)) == candidate["sourceId"]
        and f"{one(t, COA.sourceSchema)}.{code}" == candidate["tableId"]
    ]
    if len(tables) != 1:
        raise ValueError("expected exactly one approved table map")
    table = tables[0]
    columns = {}
    for link in graph.objects(table, RR.predicateObjectMap):
        column = str(one(one(link, RR.objectMap), RR.column)).strip('"')
        if column in columns:
            raise ValueError("ambiguous column")
        columns[column] = str(one(link, RR.predicate))
    if set(columns) != set(candidate["approvedColumns"]) or len(set(columns.values())) != len(columns):
        raise ValueError("column mapping differs from approval")
    model = {k: candidate[k] for k in ("code", "sourceId", "modelVersion", "discoveryDigest")}
    model.update(classIri=str(one(one(table, RR.subjectMap), RR["class"])), columns=columns)
    ttl = (revision / "ontology.ttl").resolve(strict=True)
    output = output.absolute()
    entry = dict(
        file=str(ttl.relative_to(output.parent.resolve())),
        ontologyId=code,
        graphIri=graph_iri_for(domain, code),
        sha256=hashlib.sha256(ttl.read_bytes()).hexdigest(),
    )
    doc = dict(
        namespaceId=candidate["namespaceId"],
        domainKey=domain,
        release=candidate["release"],
        model=model,
        graphs=[entry],
    )
    with NamedTemporaryFile(dir=output.parent, mode="w", delete_on_close=False) as temp:
        json.dump(doc, temp)
        temp.close()
        path = Path(temp.name)
        snapshot = read_release(path, candidate["namespaceId"])
        props = snapshot.classes[model["classIri"]]["properties"]
        if not set(columns.values()) <= {p["uri"] for p in props}:
            raise ValueError("mapping references an unknown property")
        output.hardlink_to(path)


def main() -> None:
    """Create a new file. The operator controls activation."""
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("namespace", "source", "code", "domain"):
        cli.add_argument("--" + name, required=True)
    for name in ("bindings", "revision", "output"):
        cli.add_argument("--" + name, type=Path, required=True)
    args = cli.parse_args()
    candidate = BindingManifest(args.bindings).candidate(args.namespace, args.source, args.code)
    if not candidate:
        cli.error("missing reviewed candidate")
    prepare(candidate, args.domain, args.revision, args.output)


if __name__ == "__main__":
    main()
