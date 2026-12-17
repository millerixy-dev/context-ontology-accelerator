# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS01 graph comparisons, driver gates and binding lifecycle without a remote account."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from coa_ontology.local import cli, graph_commands, graph_source
from coa_ontology.local.graph_binding import VerificationRecord, activate, resolve, save_verification
from coa_ontology.local.graph_source import GraphRegistry, GraphSourceError, GraphTarget, ReadOnlyProof
from coa_ontology.local.graph_verification import (
    ImportHandoff,
    S2Snapshot,
    SnapshotError,
    check_handoff,
    compare_s2,
    read_s2,
    sha256,
)
from coa_ontology.local.initialize import CONTROL_DB_NAME
from coa_ontology.local.lpg import GraphSchema, MappingEvidence

from .test_local_deploy import DOMAIN, OPERATOR
from .test_local_deploy import state as state
from .test_local_lpg import S2
from .test_local_lpg import active as active


@pytest.fixture
def target():
    return GraphTarget(
        domain=DOMAIN,
        graph_source="s2-neo4j",
        database="neo4j",
        generation="g1",
        uri="bolt://127.0.0.1:7687",
        username="vs01_reader",
        password_env="COA_VS01_GRAPH_PASSWORD",
        enabled=True,
    )


@pytest.fixture
def proof(target):
    return ReadOnlyProof(
        target=target,
        roles=frozenset({"PUBLIC", "vs01_reader"}),
        evidence_ref="deployment-evidence",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        authorization="independent-read-only-account",
    )


@pytest.fixture
def snapshot():
    return S2Snapshot.model_validate_json(Path(__file__).with_name("vs01_s2_source.json").read_bytes())


@pytest.fixture
def schema():
    return GraphSchema.model_validate_json((S2 / "lpg-schema.json").read_bytes())


@pytest.fixture
def graph_rows(snapshot):
    rows, edges = [], []

    def node(label, key, **fields):
        rows.append({"id": key, "labels": [label], "fields": fields})

    def edge(name, source, target):
        edges.append({"relation": name, "source": source, "target": target})

    for key in snapshot.customers:
        node("Customer", key, customer_id=key)
    for key in snapshot.suppliers:
        node("Supplier", key, supplier_id=key)
    for key, supplier in snapshot.products:
        node("Product", key, product_id=key)
        edge("SUPPLIED_BY", key, supplier)
    for key, customer, day, status, cents in snapshot.orders:
        node("SalesOrder", key, order_id=key, order_date=day, order_status=status, amount_cents=cents)
        edge("PLACED", customer, key)
    for order, number, product in snapshot.lines:
        key = f"{order}/{number}"
        node("OrderLine", key, order_id=order, line_no=number)
        edge("HAS_LINE", order, key)
        edge("FOR_PRODUCT", key, product)
    return rows, edges


def test_comparison_is_stable_when_graph_is_rebuilt(schema, snapshot, graph_rows):
    nodes, edges = graph_rows
    first = compare_s2(schema, snapshot, nodes, edges)
    assert (first.nodes, first.edges, first.findings) == (19, 20, ())
    assert first == compare_s2(schema, snapshot, nodes[::-1], edges[::-1])


@pytest.mark.parametrize(
    "case", ["duplicate", "wrong_product", "reverse", "amount", "float", "date", "missing", "orphan"]
)
def test_rejects_bad_facts_even_at_equal_counts(schema, snapshot, graph_rows, case):
    nodes, edges = graph_rows
    order = next(n["fields"] for n in nodes if n["id"] == "O001")
    if case == "duplicate":
        nodes[-1]["fields"] = nodes[-2]["fields"]
    elif case == "wrong_product":
        next(e for e in edges if e["relation"] == "FOR_PRODUCT")["target"] = "B"
    elif case == "reverse":
        edges[0]["source"], edges[0]["target"] = edges[0]["target"], edges[0]["source"]
    elif case == "amount":
        order["amount_cents"] = 10001
    elif case == "float":
        order["amount_cents"] = 100.0
    elif case == "date":
        order["order_date"] = "2026-01-02"
    elif case == "missing":
        del order["amount_cents"]
    else:
        edges[0]["target"] = "missing"
    result = compare_s2(schema, snapshot, nodes, edges)
    assert result.findings
    assert (result.nodes, result.edges) == (19, 20)
    assert "O001" not in result.model_dump_json()


def test_probe_rejects_missing_or_stale_proof_before_loading_driver(target, proof, monkeypatch):
    loader = Mock()
    credential = Mock()
    monkeypatch.setattr(graph_source, "import_module", loader)
    with pytest.raises(GraphSourceError, match="disabled"):
        graph_source.load_registry(None)
    with pytest.raises(GraphSourceError, match="unregistered"):
        GraphRegistry(targets=(target,)).resolve("other", target.graph_source, target.generation)
    for invalid in (
        proof.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
        proof.model_copy(update={"roles": frozenset({"PUBLIC", "admin"})}),
        proof.model_copy(update={"target": target.model_copy(update={"database": "different"})}),
    ):
        with pytest.raises(GraphSourceError, match="read_only_proof"):
            graph_source.read_graph(target, invalid, credential, Mock())
    loader.assert_not_called()
    credential.assert_not_called()


@pytest.mark.parametrize("failure", ["", "auth", "timeout", "identity"])
def test_probe_uses_only_registered_database_and_read_session(target, proof, monkeypatch, failure):
    class DriverError(Exception):
        pass

    driver = MagicMock()
    session = driver.__enter__.return_value.session.return_value.__enter__.return_value
    tx = Mock()
    tx.run.return_value.single.side_effect = [
        {"user": "wrong" if failure == "identity" else target.username, "roles": sorted(proof.roles)},
        {"name": target.database},
    ]
    session.execute_read.side_effect = lambda fn: fn(tx)
    constructor = Mock(return_value=driver)
    if failure in {"auth", "timeout"}:
        constructor.side_effect = DriverError("sensitive credential detail")
    dependency = SimpleNamespace(
        GraphDatabase=SimpleNamespace(driver=constructor),
        READ_ACCESS="READ",
        exceptions=SimpleNamespace(Neo4jError=DriverError, DriverError=DriverError),
        unit_of_work=lambda **_: lambda fn: fn,
    )
    monkeypatch.setattr(graph_source, "import_module", lambda _: dependency)
    operation = Mock(return_value="checked")
    if failure:
        with pytest.raises(GraphSourceError) as exc:
            graph_source.read_graph(target, proof, lambda _: "fixture", operation)
        assert "sensitive credential detail" not in str(exc.value)
        operation.assert_not_called()
    else:
        assert graph_source.read_graph(target, proof, lambda _: "fixture", operation) == "checked"
        driver.__enter__.return_value.session.assert_called_once_with(
            database=target.database, default_access_mode="READ"
        )


def test_handoff_checks_scope_and_digests(target):
    digest = sha256(b"sample")
    handoff = ImportHandoff(
        domain=target.domain,
        graph_source=target.graph_source,
        database=target.database,
        generation=target.generation,
        batch="b1",
        snapshot="s1",
        import_mapping_version="m1",
        schema_version="v1",
        snapshot_sha256=digest,
        import_mapping_sha256=digest,
        schema_sha256=digest,
        seal_ref="sealed",
    )
    check_handoff(handoff, target, b"sample", b"sample", b"sample")
    with pytest.raises(SnapshotError, match="handoff.digest: snapshot"):
        check_handoff(handoff, target, b"other batch", b"sample", b"sample")
    with pytest.raises(SnapshotError, match="handoff.target: database"):
        check_handoff(handoff.model_copy(update={"database": "other"}), target, b"sample", b"sample", b"sample")
    raw = json.loads(handoff.model_dump_json())
    del raw["seal_ref"]
    with pytest.raises(ValueError, match="seal_ref"):
        ImportHandoff.model_validate(raw)


def test_bounded_read_refuses_truncated_graph(schema, snapshot, graph_rows):
    nodes, edges = graph_rows
    tx = Mock()
    tx.run.return_value.data.side_effect = [nodes + nodes[:1], edges]
    with pytest.raises(SnapshotError, match="limit_exceeded"):
        read_s2(tx, schema, snapshot)


def test_bindings_are_atomic_and_guarded_by_the_deployment(active, schema, snapshot, graph_rows):
    root, _, control = active
    database = root / CONTROL_DB_NAME
    record = VerificationRecord(
        mapping=MappingEvidence(
            domain=DOMAIN,
            graph_source="s2-neo4j",
            release="B",
            deployment_seq=1,
            manifest_sha256=control.release_digest(DOMAIN, "B"),
            schema_version="v1",
            mapping_version="m1",
            terms=(),
        ),
        facts=compare_s2(schema, snapshot, *graph_rows),
        schema_sha256="a",
        mapping_sha256="b",
        import_mapping_version="i1",
        import_mapping_sha256="c",
        snapshot="snapshot",
        snapshot_sha256="d",
        generation="g1",
        batch="b1",
        proof_sha256="e",
        seal_sha256="f",
    )
    report = save_verification(database, record)
    assert save_verification(database, record) == report
    with pytest.raises(GraphSourceError, match="inactive"):
        resolve(database, DOMAIN, "s2-neo4j")
    activate(database, report, record, None)
    assert resolve(database, DOMAIN, "s2-neo4j") == record
    with pytest.raises(GraphSourceError, match="inactive"):
        resolve(database, "other", "s2-neo4j")
    with pytest.raises(GraphSourceError, match="concurrent"):
        activate(database, report, record, None)
    with pytest.raises(GraphSourceError, match="changed"):
        activate(database, report, record.model_copy(update={"batch": "changed"}), report)
    assert resolve(database, DOMAIN, "s2-neo4j") == record
    control.set_active(DOMAIN, "A", expected_seq=1, operator=OPERATOR)
    with pytest.raises(GraphSourceError, match="deployment_changed"):
        resolve(database, DOMAIN, "s2-neo4j")


def test_cli_checks_handoff_then_activates_and_refuses_revoked_source(
    active, target, proof, snapshot, graph_rows, capsys, monkeypatch
):
    root, _, _ = active
    registry = root / "registry.json"
    registry.write_text(GraphRegistry(targets=(target,)).model_dump_json())
    proof_file = root / "proof.json"
    proof_file.write_text(proof.model_dump_json())
    snapshot_file = root / "snapshot.json"
    snapshot_file.write_text(snapshot.model_dump_json())
    schema_file = S2 / "lpg-schema.json"
    import_file = S2 / "import-mapping.json"
    handoff = root / "handoff.json"
    handoff.write_text(
        ImportHandoff(
            domain=target.domain,
            graph_source=target.graph_source,
            database=target.database,
            generation=target.generation,
            batch="b1",
            snapshot="s1",
            import_mapping_version="s2-import-v1",
            schema_version="s2-v1",
            snapshot_sha256=sha256(snapshot_file.read_bytes()),
            import_mapping_sha256=sha256(import_file.read_bytes()),
            schema_sha256=sha256(schema_file.read_bytes()),
            seal_ref="operator-seal",
        ).model_dump_json()
    )
    nodes, edges = graph_rows

    def read(_, __, ___, action):
        tx = Mock()
        tx.run.return_value.data.side_effect = [nodes, edges]
        return action(tx)

    reader = Mock(side_effect=read)
    monkeypatch.setattr(graph_commands, "read_graph", reader)
    prefix = ["--state", str(root)]
    scope = [
        "--domain",
        target.domain,
        "--graph-source",
        target.graph_source,
        "--generation",
        target.generation,
        "--registry",
        str(registry),
        "--proof",
        str(proof_file),
    ]
    files = [
        "--handoff",
        str(handoff),
        "--snapshot",
        str(snapshot_file),
        "--schema",
        str(schema_file),
        "--import-mapping",
        str(import_file),
        "--mapping",
        str(S2 / "lpg-mapping.json"),
    ]
    assert cli.main(prefix + ["resolve-graph"] + scope) == 2
    assert cli.main(prefix + ["verify-graph"] + scope + files) == 0
    output = capsys.readouterr()
    report = json.loads(output.out)["report"]
    assert target.uri not in output.out and target.password_env not in output.out and "O001" not in output.out
    assert cli.main(prefix + ["activate-graph", "--report", report] + scope + files) == 0
    capsys.readouterr()
    assert cli.main(prefix + ["resolve-graph"] + scope) == 0
    assert json.loads(capsys.readouterr().out)["report"] == report
    registry.write_text(GraphRegistry(targets=(target.model_copy(update={"enabled": False}),)).model_dump_json())
    assert cli.main(prefix + ["resolve-graph"] + scope) == 2
    assert reader.call_count == 2
