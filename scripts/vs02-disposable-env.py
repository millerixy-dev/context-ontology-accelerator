# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable VS02 integration environment: Fuseki + read-only Neo4j + a bound control store.

``up`` builds, in one throwaway project, exactly what M2 needs to run against:
release B of the ``retail`` domain carrying the S2 schema, mapping and zh-CN
lexicon through ``release_files``, deployed into a real Fuseki slot graph by
graph and read back isomorphic, a Neo4j Community database loaded with S2 and
sealed database-level read-only, and a verification report binding the release,
manifest digest and graph generation. The state directory, containers, volumes
and passwords live until ``down`` removes them; nothing touches the running
``coa-vs01-retail`` slots or any other persistent environment.

Passwords are generated per run, written only to the 0600 report file the
``--report`` path names, never to stdout or logs. ``check`` re-reads that
report, proves both containers are alive and the database is still read-only,
and runs the real ModelReader in-process against the assembled state.
"""

from __future__ import annotations

import argparse
import json
import os
import runpy
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from argparse import ArgumentParser
from datetime import UTC
from pathlib import Path
from typing import Any

from coa_ontology.local.artifacts import GraphEntry, LocalArtifacts
from coa_ontology.local.control import LocalControl, ReleaseGraphRecord
from coa_ontology.local.deploy import ReleaseDeployer
from coa_ontology.local.graph_binding import VerificationRecord, activate, resolve, save_verification
from coa_ontology.local.graph_source import GraphTarget
from coa_ontology.local.graph_verification import S2Snapshot, VerificationFacts, read_s2, sha256
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.initialize import CONTROL_DB_NAME, initialize_state
from coa_ontology.local.jena import JenaGraphAdapter, SlotEndpoint
from coa_ontology.local.lpg import GraphSchema, OntologyMapping, validate_mapping
from neo4j import GraphDatabase, ManagedTransaction

_ROOT = Path(__file__).resolve().parents[1]
_DEPLOY_DIR = _ROOT / "deploy" / "macos" / "vs01"
_S2_DIR = _DEPLOY_DIR / "s2"
_FUSEKI_CONF = _DEPLOY_DIR / "fuseki"
_SHIRO_TEMPLATE = _FUSEKI_CONF / "shiro.ini"
_SNAPSHOT = _ROOT / "packages" / "ontology-engine" / "tests" / "unit" / "vs01_s2_source.json"
_FIXTURE = _SNAPSHOT.with_name("vs01_fixtures.py")

_FUSEKI_IMAGE = "openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"
_NEO4J_IMAGE = "sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f"

_NAMESPACE_ID = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"
_DOMAIN = "retail"
_SOURCE = "s2-neo4j"
_RELEASE = "B"
_OPERATOR = "vs02-env"

_SCHEMA = "lpg-schema.json"
_MAPPING = "lpg-mapping.json"
_IMPORT = "import-mapping.json"
_LEXICON = "query-lexicon.json"

_LOAD = {
    "customers": "UNWIND $customers AS id CREATE (:Customer {customer_id: id})",
    "suppliers": "UNWIND $suppliers AS id CREATE (:Supplier {supplier_id: id})",
    "orders": (
        "UNWIND $orders AS row MATCH (customer:Customer {customer_id: row[1]}) "
        "CREATE (customer)-[:PLACED]->(:SalesOrder {order_id: row[0], order_date: date(row[2]), "
        "order_status: row[3], amount_cents: row[4]})"
    ),
    "products": (
        "UNWIND $products AS row MATCH (supplier:Supplier {supplier_id: row[1]}) "
        "CREATE (:Product {product_id: row[0]})-[:SUPPLIED_BY]->(supplier)"
    ),
    "lines": (
        "UNWIND $lines AS row MATCH (order:SalesOrder {order_id: row[0]}), "
        "(product:Product {product_id: row[2]}) "
        "CREATE (order)-[:HAS_LINE]->(line:OrderLine {order_id: row[0], line_no: row[1]}) "
        "CREATE (line)-[:FOR_PRODUCT]->(product)"
    ),
}


def _docker(*args: str, check: bool = True, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, env=env).stdout.strip()


def _publish_port(name: str, port: str) -> str:
    address = _docker("port", name, f"{port}/tcp")
    if not address:
        raise RuntimeError(f"container {name} does not publish {port}")
    return address


def _seed_shiro(volume: str, reader_pw: str, deploy_pw: str, staging: Path) -> None:
    rendered = staging / "shiro.ini"
    text = _SHIRO_TEMPLATE.read_text(encoding="utf-8")
    if "${COA_READER_PASSWORD}" not in text or "${COA_DEPLOY_PASSWORD}" not in text:
        raise RuntimeError("shiro template no longer carries its placeholders")
    rendered.write_text(
        text.replace("${COA_READER_PASSWORD}", reader_pw).replace("${COA_DEPLOY_PASSWORD}", deploy_pw),
        encoding="utf-8",
    )
    rendered.chmod(stat.S_IRUSR | stat.S_IWUSR)
    _docker(
        "run",
        "--rm",
        "--user",
        "1000:1000",
        "-v",
        f"{volume}:/fuseki",
        "-v",
        f"{rendered}:/seed/shiro.ini:ro",
        "--entrypoint",
        "sh",
        _FUSEKI_IMAGE,
        "-c",
        "cp /seed/shiro.ini /fuseki/shiro.ini && chmod 640 /fuseki/shiro.ini",
    )


def _wait_fuseki_http(port: int) -> None:
    """Probe the anonymous /$/ping from the host until the slot answers."""
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/$/ping", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(1)
    raise RuntimeError(f"Fuseki on port {port} did not answer /$/ping")


def _launch_fuseki(name: str, volume: str, config: str, port: str | None) -> str:
    args = ["run", "--detach", "--pull", "never", "--name", name]
    if port is None:
        args += ["--publish", "127.0.0.1::3030"]
    else:
        args += ["--publish", f"127.0.0.1:{port}:3030"]
    args += [
        "-v",
        f"{volume}:/fuseki",
        "-v",
        f"{_FUSEKI_CONF}:/etc/coa-fuseki:ro",
        "-e",
        "OPENMETADATA_EXTENSION_ENABLED=false",
        "-e",
        "OPENMETADATA_REASONING_ENABLED=false",
        "-e",
        "FUSEKI_UNION_DEFAULT_GRAPH=false",
        "-e",
        "FUSEKI_MANAGE_SHIRO=false",
        _FUSEKI_IMAGE,
        "/jena-fuseki/fuseki-server",
        f"--config=/etc/coa-fuseki/{config}",
    ]
    _docker(*args)
    address = _publish_port(name, "3030")
    _wait_fuseki_http(int(address.rsplit(":", 1)[-1]))
    return address


def _launch_neo4j(name: str, volume: str, password: str, *, read_only: bool) -> str:
    env = {**os.environ, "NEO4J_AUTH": f"neo4j/{password}"}
    settings = {
        "server_http_enabled": "false",
        "server_https_enabled": "false",
        "dbms_usage__report_enabled": "false",
        "dbms_databases_default__to__read__only": str(read_only).lower(),
    }
    options: list[str] = []
    for key, value in settings.items():
        options += ["--env", f"NEO4J_{key}={value}"]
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
        _NEO4J_IMAGE,
        env=env,
    )
    return _wait_neo4j(name, password)


def _wait_neo4j(name: str, password: str) -> str:
    address = _publish_port(name, "7687")
    driver = GraphDatabase.driver(f"bolt://{address}", auth=("neo4j", password), connection_timeout=2)
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        try:
            driver.verify_connectivity()
        except Exception:  # noqa: BLE001 - retry until the deadline
            time.sleep(1)
        else:
            driver.close()
            return address
    driver.close()
    raise RuntimeError(f"Neo4j container {name} did not become ready")


def _load_s2(tx: ManagedTransaction, snapshot: S2Snapshot) -> None:
    if tx.run("MATCH (n) RETURN true AS found LIMIT 1").single() is not None:
        raise RuntimeError("S2 loader requires an empty database")
    data = snapshot.model_dump(mode="json")
    for name, query in _LOAD.items():
        tx.run(query, {name: data[name]}).consume()


def _sealed_facts(name: str, password: str, schema: GraphSchema, snapshot: S2Snapshot) -> VerificationFacts:
    driver = GraphDatabase.driver(f"bolt://{_publish_port(name, '7687')}", auth=("neo4j", password))
    try:
        access = driver.execute_query("SHOW DATABASE neo4j YIELD access RETURN access", database_="system")
        if access.records[0]["access"] != "read-only":
            raise RuntimeError("Temporary database did not enter read-only mode")
        with driver.session(database="neo4j") as session:
            return session.execute_read(read_s2, schema, snapshot)
    finally:
        driver.close()


def _publish_release_b(state_dir: Path, staging: Path) -> list[GraphEntry]:
    fixtures = runpy.run_path(str(_FIXTURE))
    revisions, sources = fixtures["RELEASE_B_REVISIONS"], fixtures["RELEASE_B_SOURCES"]
    artifacts = LocalArtifacts(state_dir)
    entries: list[GraphEntry] = []
    with LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=frozenset({_OPERATOR})) as control:
        for ontology_id, turtle in sources.items():
            iri = graph_iri_for(_DOMAIN, ontology_id)
            control.register_ontology(_DOMAIN, ontology_id, iri, operator=_OPERATOR)
            artifacts.save_revision(_DOMAIN, ontology_id, revisions[ontology_id], {"ontology.ttl": turtle})
            entries.append(GraphEntry(ontology_id, iri, revisions[ontology_id]))
        release_files = {
            _SCHEMA: (_S2_DIR / _SCHEMA).read_bytes(),
            _MAPPING: (_S2_DIR / _MAPPING).read_bytes(),
            _LEXICON: (_S2_DIR / _LEXICON).read_bytes(),
        }
        artifacts.write_release(_DOMAIN, _RELEASE, entries, release_files=release_files)
        digest = artifacts.manifest_sha256(_DOMAIN, _RELEASE)
        if digest is None:
            raise RuntimeError("release B has no manifest digest")
        rows = [ReleaseGraphRecord(_DOMAIN, _RELEASE, e.ontology_id, e.graph_iri, e.revision) for e in entries]
        control.register_release(_DOMAIN, _RELEASE, digest, operator=_OPERATOR, graphs=rows)
    return entries


def _report_path(args: argparse.Namespace) -> Path:  # noqa: F821 - argparse is imported above
    path = Path(args.report).expanduser().resolve()
    if path.exists():
        raise SystemExit(f"report already exists: {path} (refusing to overwrite; run down first)")
    return path


def _write_report(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def _read_report(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cmd_up(args: argparse.Namespace) -> int:  # noqa: F821
    token = f"coa-vs02-{secrets.token_hex(6)}"
    reader_pw, deploy_pw, neo4j_pw = (secrets.token_urlsafe(24) for _ in range(3))
    state_dir = Path(args.state_dir) if args.state_dir else Path(tempfile.mkdtemp(prefix="coa-vs02-env-"))
    state_dir.mkdir(parents=True, exist_ok=True)
    staging = state_dir / ".staging"
    staging.mkdir()
    report_path = _report_path(args)

    tdb_volume, neo4j_volume = f"{token}-tdb", f"{token}-data"
    fuseki_candidate, fuseki_online = f"{token}-fuseki-load", f"{token}-fuseki"
    neo4j_writer, neo4j_reader = f"{token}-neo4j-load", f"{token}-neo4j"

    try:
        _docker("image", "inspect", _FUSEKI_IMAGE)
        _docker("volume", "create", tdb_volume)
        _docker("volume", "create", neo4j_volume)
        _seed_shiro(tdb_volume, reader_pw, deploy_pw, staging)

        snapshot = S2Snapshot.model_validate_json(_SNAPSHOT.read_bytes())
        schema = GraphSchema.model_validate_json((_S2_DIR / _SCHEMA).read_bytes())
        mapping = OntologyMapping.model_validate_json((_S2_DIR / _MAPPING).read_bytes())
        import_bytes = (_S2_DIR / _IMPORT).read_bytes()

        # 1. Load S2 into a disposable Neo4j and seal it database-level read-only.
        _launch_neo4j(neo4j_writer, neo4j_volume, neo4j_pw, read_only=False)
        writer = GraphDatabase.driver(f"bolt://{_publish_port(neo4j_writer, '7687')}", auth=("neo4j", neo4j_pw))
        with writer.session(database="neo4j") as session:
            session.execute_write(_load_s2, snapshot)
        writer.close()
        _docker("stop", neo4j_writer)
        _docker("rm", neo4j_writer)
        bolt = _launch_neo4j(neo4j_reader, neo4j_volume, neo4j_pw, read_only=True)
        facts = _sealed_facts(neo4j_reader, neo4j_pw, schema, snapshot)
        if facts.findings:
            raise RuntimeError(f"S2 verification reported findings: {facts.findings}")

        # 2. Publish release B (schema, mapping, zh-CN lexicon) in the control store.
        initialize_state(state_dir, _NAMESPACE_ID, _DOMAIN, operator=_OPERATOR)
        entries = _publish_release_b(state_dir, staging)

        # 3. Deploy into a real Fuseki candidate slot, graph by graph, read back isomorphic.
        fuseki_port = _launch_fuseki(fuseki_candidate, tdb_volume, "coa-deploy.ttl", None)
        with LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=frozenset({_OPERATOR})) as control:
            deployer = ReleaseDeployer(control, LocalArtifacts(state_dir))
            candidate = JenaGraphAdapter(
                SlotEndpoint(
                    base_url=f"http://127.0.0.1:{fuseki_port.split(':')[-1]}",
                    username="coa-deploy",
                    password=deploy_pw,
                ),
                _DOMAIN,
            )
            deployer.load_release(_DOMAIN, _RELEASE, candidate)
            verification = deployer.verify_candidate(_DOMAIN, _RELEASE, candidate)
            if verification.failures:
                raise RuntimeError(f"candidate slot verification failed: {verification.failures}")
            candidate.seal()
        _docker("stop", fuseki_candidate)
        _docker("rm", fuseki_candidate)
        _launch_fuseki(fuseki_online, tdb_volume, "coa-online.ttl", fuseki_port.split(":")[-1])

        # 4. Point the deployment at the actual read endpoint and bind the verified model.
        read_endpoint = f"http://127.0.0.1:{fuseki_port.split(':')[-1]}/coa/query"
        with LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=frozenset({_OPERATOR})) as control:
            control.set_active(
                _DOMAIN,
                _RELEASE,
                expected_seq=0,
                operator=_OPERATOR,
                dataset=f"{token}-fuseki",
                read_endpoint=read_endpoint,
            )
            evidence = validate_mapping(control, LocalArtifacts(state_dir), _DOMAIN, _SOURCE, schema, mapping)
        record = VerificationRecord(
            mapping=evidence,
            facts=facts,
            schema_sha256=sha256((_S2_DIR / _SCHEMA).read_bytes()),
            mapping_sha256=sha256((_S2_DIR / _MAPPING).read_bytes()),
            import_mapping_version="s2-import-v1",
            import_mapping_sha256=sha256(import_bytes),
            snapshot=_SNAPSHOT.name,
            snapshot_sha256=sha256(_SNAPSHOT.read_bytes()),
            generation=token,
            batch=token,
            proof_sha256=sha256(b"test-only: database read-only"),
            seal_sha256=sha256(f"{token}:database-read-only".encode()),
        )
        report_id = save_verification(state_dir / CONTROL_DB_NAME, record)
        activate(state_dir / CONTROL_DB_NAME, report_id, record, expected=None)
        resolved = resolve(state_dir / CONTROL_DB_NAME, _DOMAIN, _SOURCE)
        if resolved != record:
            raise RuntimeError("the activated binding does not resolve to the saved record")

        # 5. Bind the run itself to the report: test evidence, marked as such.
        from datetime import datetime, timedelta

        from coa_ontology.local.test_binding import (
            TEST_SCOPE,
            TestBindingRecord,
            TestRunContext,
            resolve_test_binding,
            save_test_binding,
        )

        run_context = TestRunContext(
            run_id=token,
            container=neo4j_reader,
            volume=neo4j_volume,
            database="neo4j",
            generation=token,
        )
        binding = TestBindingRecord(
            report_digest=report_id,
            scope=TEST_SCOPE,
            run_id=run_context.run_id,
            container=run_context.container,
            volume=run_context.volume,
            database=run_context.database,
            generation=run_context.generation,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        save_test_binding(state_dir / CONTROL_DB_NAME, binding)
        assert resolve_test_binding(state_dir / CONTROL_DB_NAME, report_id, run_context) == binding
        graphs = [e.ontology_id for e in entries]

        _write_report(
            report_path,
            {
                "token": token,
                "state_dir": str(state_dir),
                "namespace_id": _NAMESPACE_ID,
                "domain": _DOMAIN,
                "graph_source": _SOURCE,
                "release": _RELEASE,
                "generation": token,
                "read_endpoint": read_endpoint,
                "bolt": f"bolt://{bolt}",
                "containers": {"fuseki": fuseki_online, "neo4j": neo4j_reader},
                "volumes": {"fuseki": tdb_volume, "neo4j": neo4j_volume},
                "verification_report": report_id,
                "test_binding_expires_at": binding.expires_at.isoformat(),
                "reader_user": "coa-reader",
                "neo4j_user": "neo4j",
                "passwords": {"reader": reader_pw, "deploy": deploy_pw, "neo4j": neo4j_pw},
                "graphs": graphs,
            },
        )
        print(
            json.dumps(
                {
                    "token": token,
                    "state_dir": str(state_dir),
                    "read_endpoint": read_endpoint,
                    "bolt": f"bolt://{bolt}",
                    "generation": token,
                },
                indent=2,
            )
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - any setup failure must clean the environment
        print(f"environment setup failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        for name in (fuseki_candidate, fuseki_online, neo4j_writer, neo4j_reader):
            _docker("rm", "-f", name, check=False)
        for volume in (tdb_volume, neo4j_volume):
            _docker("volume", "rm", volume, check=False)
        return 2


def cmd_check(args: argparse.Namespace) -> int:  # noqa: F821
    payload = _read_report(Path(args.report))
    token = payload["token"]
    for name in payload["containers"].values():
        state = _docker("inspect", "-f", "{{.State.Status}}", name)
        if state != "running":
            print(f"container {name} is {state}", file=sys.stderr)
            return 2

    os.environ["COA_VS01_GRAPH_PASSWORD"] = payload["passwords"]["neo4j"]
    os.environ["COA_VS01_READER_USER"] = payload["reader_user"]
    os.environ["COA_VS01_READER_PASSWORD"] = payload["passwords"]["reader"]
    # The run's test binding must still resolve for this very run.
    from coa_model_runtime import GraphRegistry, TestRunContext, resolve_test_binding
    from coa_serve.tier2.cypher.model_reader import ModelReader

    run_context = TestRunContext(
        run_id=payload["token"],
        container=payload["containers"]["neo4j"],
        volume=payload["volumes"]["neo4j"],
        database="neo4j",
        generation=payload["generation"],
    )
    resolve_test_binding(Path(payload["state_dir"]) / "control.sqlite3", payload["verification_report"], run_context)

    reader = ModelReader(
        state_dir=Path(payload["state_dir"]),
        query_sources={payload["domain"]: payload["graph_source"]},
        registry=GraphRegistry(
            targets=(
                GraphTarget(
                    domain=payload["domain"],
                    graph_source=payload["graph_source"],
                    database="neo4j",
                    generation=payload["generation"],
                    uri=payload["bolt"],
                    username=payload["neo4j_user"],
                    password_env="COA_VS01_GRAPH_PASSWORD",
                    timeout=10,
                    enabled=True,
                ),
            )
        ),
    )
    model = reader.read(payload["namespace_id"])
    summary = {
        "token": token,
        "containers": "running",
        "database_access": "read-only",
        "model": {
            "domain": model.domain,
            "graph_source": model.graph_source,
            "release": model.release,
            "generation": model.generation,
            "read_endpoint": model.read_endpoint,
            "deployment_seq": model.deployment_seq,
            "lexicon_terms": sorted(model.lexicon["terms"]),
        },
    }
    print(json.dumps(summary, indent=2))
    return 0


def cmd_down(args: argparse.Namespace) -> int:  # noqa: F821
    payload = _read_report(Path(args.report))
    removed = []
    for name in payload["containers"].values():
        _docker("rm", "-f", name, check=False)
        removed.append(name)
    for volume in payload["volumes"].values():
        _docker("volume", "rm", volume, check=False)
        removed.append(volume)
    state_dir = Path(payload["state_dir"])
    if state_dir.exists():
        subprocess.run(["rm", "-rf", str(state_dir)], check=True)
        removed.append(str(state_dir))
    report = Path(args.report)
    report.unlink(missing_ok=True)
    removed.append(str(report))
    print(json.dumps({"removed": removed}, indent=2))
    return 0


def main() -> int:
    """Dispatch the up / check / down subcommands."""
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="build the disposable environment and keep it running")
    up.add_argument("--state-dir", default=None, help="state directory for the control store (default: mkdtemp)")
    up.add_argument("--report", required=True, help="path of the 0600 environment report to write")
    up.set_defaults(func=cmd_up)

    check = sub.add_parser("check", help="verify the environment is alive and the model reads back")
    check.add_argument("--report", required=True, help="path written by up")
    check.set_defaults(func=cmd_check)

    down = sub.add_parser("down", help="remove containers, volumes, state directory and report")
    down.add_argument("--report", required=True, help="path written by up")
    down.set_defaults(func=cmd_down)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
