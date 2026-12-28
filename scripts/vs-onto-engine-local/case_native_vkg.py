# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Native deployments A -> B -> A must reload real Ontop and translate queries.

Uses existing immutable v1/v2 snapshots in the dedicated demonstration namespace.
No manual /reload is used; only the Engine's real ontology.deployed events.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

import case_e2e as e2e
from rdflib import Graph, Namespace

RR = Namespace("http://www.w3.org/ns/r2rml#")


def translation(version: str) -> dict:
    """Compile a mapped class query and assert actual source-table SQL."""
    key = f"ontologies/{e2e.NS_A}/latest/mappings.r2rml"
    mapping = e2e.s3_client().get_object(Bucket=e2e.S3_BUCKET, Key=key)["Body"].read()
    graph = Graph().parse(data=mapping, format="turtle")
    for triples_map, logical_table in graph.subject_objects(RR.logicalTable):
        table = next(graph.objects(logical_table, RR.tableName), None)
        subject_map = next(graph.objects(triples_map, RR.subjectMap), None)
        cls = next(graph.objects(subject_map, RR["class"]), None) if subject_map else None
        if table and cls:
            sparql = f"SELECT ?s WHERE {{ ?s a <{cls}> }} LIMIT 3"
            response = e2e._session.post(
                e2e.VKG_URL + "/sparql/translate",
                json={"namespace": e2e.NS_A, "sparql": sparql, "targetDialect": "postgres"},
                timeout=60,
            )
            response.raise_for_status()
            body = response.json()
            assert body.get("ontologyVersion") == version, body
            sql = body.get("sql", "")
            assert sql and str(table).split(".")[-1].strip('"').lower() in sql.lower(), body
            assert body.get("sourceTableRefs"), body
            return {"sparql": sparql, **body}
    raise AssertionError("No class/table mapping found in deployed artifact")


def main() -> None:
    """Drive real deployments and save reproducible translation evidence."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--b-version", type=int, required=True, help="Published version with valid Ontop mappings")
    args = parser.parse_args()
    token = e2e.login("onto-steward")
    records = []
    for number in (1, args.b_version, 1):
        expected = f"v{number}"
        deployment_id, record = e2e.deploy_version(token, str(number))
        assert str(e2e.dig(record, "status")).upper() == "DEPLOYED", record
        assert e2e.dig(record, "partial") is False, record
        assert e2e.vkg_reload_and_version() == expected
        translated = translation(expected)
        item = {
            "at": datetime.now(UTC).isoformat(),
            "namespace": e2e.NS_A,
            "deploymentId": deployment_id,
            "ontologyVersion": expected,
            "pass": True,
            "translation": translated,
        }
        records.append(item)
        print(json.dumps(item), flush=True)
    # Wrong namespace must never use this instance's mappings.
    response = e2e._session.post(
        e2e.VKG_URL + "/sparql/translate",
        json={"namespace": "other", "sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"},
        timeout=10,
    )
    assert response.status_code == 409
    path = e2e.STATE_DIR / "evidence" / "native-vkg.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    print(f"3 native deployments/translations passed; cross-namespace rejected; evidence: {path}")


if __name__ == "__main__":
    main()
