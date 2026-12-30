# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Load the repository S2 fixture in a disposable Neo4j Community database."""

import json
import os
import runpy
import secrets
import subprocess
import time
from argparse import ArgumentParser
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from coa_ontology.local.artifacts import GraphEntry, LocalArtifacts
from coa_ontology.local.control import LocalControl, ReleaseGraphRecord
from coa_ontology.local.graph_binding import VerificationRecord, activate, resolve, save_verification
from coa_ontology.local.graph_source import GraphTarget
from coa_ontology.local.graph_verification import (
    ImportHandoff,
    S2Snapshot,
    VerificationFacts,
    check_handoff,
    read_s2,
    sha256,
)
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.initialize import CONTROL_DB_NAME, initialize_state
from coa_ontology.local.lpg import (
    GraphSchema,
    ImportMapping,
    OntologyMapping,
    validate_import_mapping,
    validate_mapping,
    validate_schema,
)
from neo4j import Driver, GraphDatabase, ManagedTransaction
from neo4j.exceptions import DriverError, Neo4jError

_ROOT = Path(__file__).resolve().parents[1]
_CONFIG = _ROOT / "deploy/macos/vs01/s2"
_SNAPSHOT = _ROOT / "packages/ontology-engine/tests/unit/vs01_s2_source.json"
_IMAGE = "sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f"
_FIXTURE = _SNAPSHOT.with_name("vs01_fixtures.py")
_NAMESPACE_ID = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"

_LOAD = """
UNWIND $customers AS id CREATE (:Customer {customer_id: id})
"""
_ORDERS = """
UNWIND $orders AS row
MATCH (customer:Customer {customer_id: row[1]})
CREATE (customer)-[:PLACED]->(:SalesOrder {
  order_id: row[0], order_date: date(row[2]), order_status: row[3], amount_cents: row[4]
})
"""
_PRODUCTS = """
UNWIND $products AS row
MATCH (supplier:Supplier {supplier_id: row[1]})
CREATE (:Product {product_id: row[0]})-[:SUPPLIED_BY]->(supplier)
"""
_LINES = """
UNWIND $lines AS row
MATCH (order:SalesOrder {order_id: row[0]}), (product:Product {product_id: row[2]})
CREATE (order)-[:HAS_LINE]->(line:OrderLine {order_id: row[0], line_no: row[1]})
CREATE (line)-[:FOR_PRODUCT]->(product)
"""


def _load(tx: ManagedTransaction, snapshot: S2Snapshot) -> None:
    if tx.run("MATCH (n) RETURN true AS found LIMIT 1").single() is not None:
        raise ValueError("S2 loader requires an empty database")
    data = snapshot.model_dump(mode="json")
    statements = (
        (_LOAD, "customers"),
        ("UNWIND $suppliers AS id CREATE (:Supplier {supplier_id: id})", "suppliers"),
        (_ORDERS, "orders"),
        (_PRODUCTS, "products"),
        (_LINES, "lines"),
    )
    for query, name in statements:
        tx.run(query, {name: data[name]}).consume()


def _docker(*args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    return subprocess.run(["docker", *args], env=env, check=check, capture_output=True, text=True).stdout.strip()


def _connect(name: str, password: str) -> Driver:
    address = _docker("port", name, "7687/tcp")
    driver = GraphDatabase.driver(f"bolt://{address}", auth=("neo4j", password), connection_timeout=2)
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        try:
            driver.verify_connectivity()
        except (DriverError, Neo4jError):
            time.sleep(1)
        else:
            return driver
    driver.close()
    raise RuntimeError("Temporary Neo4j did not become ready")


def _launch(name: str, volume: str, password: str, *, read_only: bool) -> None:
    env = {**os.environ, "NEO4J_AUTH": f"neo4j/{password}"}
    settings = {
        "server_http_enabled": "false",
        "server_https_enabled": "false",
        "dbms_usage__report_enabled": "false",
        "dbms_databases_default__to__read__only": str(read_only).lower(),
    }
    options = tuple(chain.from_iterable(("--env", f"NEO4J_{key}={value}") for key, value in settings.items()))
    _docker(
        "run",
        "--detach",
        "--pull",
        "never",
        "--name",
        name,
        "--publish",
        "127.0.0.1::7687",
        "--volume",
        f"{volume}:/data",
        "--env",
        "NEO4J_AUTH",
        *options,
        _IMAGE,
        env=env,
    )


def _read_sealed(name: str, password: str, schema: GraphSchema, snapshot: S2Snapshot) -> VerificationFacts:
    with _connect(name, password) as driver:
        access = driver.execute_query("SHOW DATABASE neo4j YIELD access RETURN access", database_="system")
        if access.records[0]["access"] != "read-only":
            raise RuntimeError("Temporary database did not enter read-only mode")
        with driver.session(database="neo4j") as session:
            return session.execute_read(read_s2, schema, snapshot)


def _fixture_deployment(state: Path, domain: str) -> None:
    fixtures = runpy.run_path(str(_FIXTURE))
    operator = "s2-fixture"
    initialize_state(state, _NAMESPACE_ID, domain, operator=operator)
    artifacts = LocalArtifacts(state)
    entries = []
    with LocalControl(state / CONTROL_DB_NAME, admin_operators=frozenset({operator})) as control:
        for ontology, turtle in fixtures["RELEASE_B_SOURCES"].items():
            revision = fixtures["RELEASE_B_REVISIONS"][ontology]
            iri = graph_iri_for(domain, ontology)
            control.register_ontology(domain, ontology, iri, operator=operator)
            artifacts.save_revision(domain, ontology, revision, {"ontology.ttl": turtle})
            entries.append(GraphEntry(ontology, iri, revision))
        artifacts.write_release(domain, "B", entries)
        digest = artifacts.manifest_sha256(domain, "B")
        if digest is None:
            raise RuntimeError("Fixture deployment has no release manifest")
        rows = [ReleaseGraphRecord(domain, "B", e.ontology_id, e.graph_iri, e.revision) for e in entries]
        control.register_release(domain, "B", digest, operator=operator, graphs=rows)
        control.set_active(domain, "B", expected_seq=0, operator=operator)


def _check_binding(
    resource: str,
    reader: str,
    password: str,
    handoff: ImportHandoff,
    facts: VerificationFacts,
) -> dict[str, Any]:
    source_data = _SNAPSHOT.read_bytes()
    schema_data = (_CONFIG / "lpg-schema.json").read_bytes()
    mapping_data = (_CONFIG / "lpg-mapping.json").read_bytes()
    import_data = (_CONFIG / "import-mapping.json").read_bytes()
    target = GraphTarget(
        domain=handoff.domain,
        graph_source=handoff.graph_source,
        database=handoff.database,
        generation=handoff.generation,
        uri=f"bolt://{_docker('port', reader, '7687/tcp')}",
        username="neo4j",
        password_env="COA_VS01_FIXTURE_UNUSED",
    )
    check_handoff(handoff, target, source_data, schema_data, import_data)
    schema = GraphSchema.model_validate_json(schema_data)
    snapshot = S2Snapshot.model_validate_json(source_data)
    with TemporaryDirectory(prefix="coa-vs01-binding-") as directory:
        state = Path(directory)
        database = state / CONTROL_DB_NAME
        _fixture_deployment(state, handoff.domain)
        with LocalControl(database, read_only=True) as control:
            evidence = validate_mapping(
                control,
                LocalArtifacts(state),
                handoff.domain,
                handoff.graph_source,
                schema,
                OntologyMapping.model_validate_json(mapping_data),
            )
        record = VerificationRecord(
            mapping=evidence,
            facts=facts,
            schema_sha256=handoff.schema_sha256,
            mapping_sha256=sha256(mapping_data),
            import_mapping_version=handoff.import_mapping_version,
            import_mapping_sha256=handoff.import_mapping_sha256,
            snapshot=handoff.snapshot,
            snapshot_sha256=handoff.snapshot_sha256,
            generation=handoff.generation,
            batch=handoff.batch,
            proof_sha256=sha256(b"test-only: database read-only"),
            seal_sha256=sha256(handoff.seal_ref.encode()),
        )
        report = save_verification(database, record)
        confirmed = _read_sealed(reader, password, schema, snapshot)
        activate(database, report, record.model_copy(update={"facts": confirmed}), expected=None)
        _docker("stop", reader)
        _docker("rm", reader)
        _launch(reader, resource, password, read_only=True)
        reloaded = _read_sealed(reader, password, schema, snapshot)
        resolved = resolve(database, handoff.domain, handoff.graph_source)
        if resolved != record or reloaded != confirmed:
            raise RuntimeError("Fixture binding or graph changed after recreation")
        return {
            "scope": "disposable-test-state",
            "report": report,
            "active_release": resolved.mapping.release,
            "deployment_seq": resolved.mapping.deployment_seq,
            "facts_sha256": reloaded.facts_sha256,
            "reopened_after_recreation": True,
        }


def _run(*, check_binding: bool = False) -> dict[str, Any]:
    source_data = _SNAPSHOT.read_bytes()
    schema_data = (_CONFIG / "lpg-schema.json").read_bytes()
    mapping_data = (_CONFIG / "import-mapping.json").read_bytes()
    snapshot = S2Snapshot.model_validate_json(source_data)
    schema = GraphSchema.model_validate_json(schema_data)
    mapping = ImportMapping.model_validate_json(mapping_data)
    validate_schema(schema)
    validate_import_mapping(schema, mapping)

    resource = f"coa-vs01-s2-{secrets.token_hex(6)}"
    writer, reader = f"{resource}-load", f"{resource}-read"
    password = secrets.token_urlsafe(24)
    _docker("image", "inspect", _IMAGE)
    _docker("volume", "create", resource)
    try:
        _launch(writer, resource, password, read_only=False)
        with _connect(writer, password) as driver, driver.session(database="neo4j") as session:
            session.execute_write(_load, snapshot)
        _docker("stop", writer)
        _docker("rm", writer)
        _launch(reader, resource, password, read_only=True)
        facts = _read_sealed(reader, password, schema, snapshot)
        handoff = ImportHandoff(
            domain="retail",
            graph_source="s2-neo4j",
            database="neo4j",
            generation=resource,
            batch=resource,
            snapshot=_SNAPSHOT.name,
            snapshot_sha256=sha256(source_data),
            import_mapping_version=mapping.version,
            import_mapping_sha256=sha256(mapping_data),
            schema_version=schema.version,
            schema_sha256=sha256(schema_data),
            seal_ref=f"{resource}:database-read-only",
        )
        result = {
            "database_access": "read-only",
            "account_scope": "synthetic-fixture-admin",
            "activation_eligible": False,
            "handoff": handoff.model_dump(mode="json"),
            "verification": facts.model_dump(mode="json"),
        }
        if check_binding and not facts.findings:
            result["test_binding"] = _check_binding(resource, reader, password, handoff, facts)
        return result
    finally:
        _docker("rm", "-f", writer, reader, check=False)
        _docker("volume", "rm", resource)


def main() -> int:
    """Run the S2 fixture load and post-restart comparison, printing a JSON report."""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-binding", action="store_true", help="exercise activation in a disposable state directory"
    )
    args = parser.parse_args()
    try:
        result = _run(check_binding=args.check_binding)
    except (OSError, RuntimeError, subprocess.CalledProcessError, DriverError, Neo4jError, ValueError) as exc:
        parser.exit(2, f"S2 integration failed ({type(exc).__name__}). Check the local image and Docker daemon.\n")
    print(json.dumps(result, indent=2))
    return 2 if result["verification"]["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
