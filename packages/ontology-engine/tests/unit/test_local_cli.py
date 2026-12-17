# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local management commands.

Covers the command surface tasks 2.1, 2.4 and 2.5 require: a local command
validates the business domain and parses single-graph Turtle, export returns one
graph only, publish refuses an invalid candidate, and the commands are never
reachable through MCP. The switch commands are exercised through the same
in-memory fake slot the deployer tests use, so no container is involved.
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local import (
    FIXTURE_DOMAIN_KEY,
    FIXTURE_NAMESPACE_UUID,
    DeploymentRefusedError,
    OntologyParseError,
    TermValidationError,
)
from coa_ontology.local.cli import main
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.jena import build_jena_adapter

from .vs01_fixtures import (
    CUSTOMER_V1,
    ONTOLOGY_IDS,
    PRODUCT_V1,
    RELEASE_C_SOURCES,
    SALES_INVALID_C,
    SALES_V1,
    SALES_V2,
    SUPPLIER_V1,
)

OPERATOR = "vs01-local"
DOMAIN = FIXTURE_DOMAIN_KEY
SOURCES = {"customer": CUSTOMER_V1, "sales": SALES_V1, "product": PRODUCT_V1, "supplier": SUPPLIER_V1}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A state directory with the operator configured through the environment."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("COA_VS01_STATE", str(state_dir))
    monkeypatch.setenv("COA_VS01_OPERATOR", OPERATOR)
    return state_dir, tmp_path


def run(*argv: str) -> int:
    """Run one command and return its exit code."""
    return main(list(argv))


def emit(capsys) -> dict:
    """Return the JSON payload the last command printed.

    Several commands run in one test, so the captured output holds more than one
    document; the last complete top-level object is the one under test.
    """
    out = capsys.readouterr().out
    decoder = json.JSONDecoder()
    payloads = []
    index = 0
    while index < len(out):
        while index < len(out) and out[index].isspace():
            index += 1
        if index >= len(out):
            break
        payload, index = decoder.raw_decode(out, index)
        payloads.append(payload)
    return payloads[-1]


def seed_domain(workspace) -> None:
    """Initialize the domain and register the four sample ontologies."""
    state_dir, _ = workspace
    assert run("init", "--uuid", FIXTURE_NAMESPACE_UUID, "--domain", DOMAIN) == 0
    for ontology_id in ONTOLOGY_IDS:
        assert run("register-ontology", "--domain", DOMAIN, "--ontology", ontology_id) == 0


def write_turtle(tmp_path, name: str, turtle: str) -> str:
    """Write a Turtle document into the workspace and return its path."""
    path = tmp_path / name
    path.write_text(turtle, encoding="utf-8")
    return str(path)


def import_release_a(workspace) -> None:
    """Import the four v1 revisions and publish release A."""
    _, tmp_path = workspace
    for ontology_id, turtle in SOURCES.items():
        path = write_turtle(tmp_path, f"{ontology_id}-v1.ttl", turtle)
        assert run("import", "--domain", DOMAIN, "--ontology", ontology_id, "--revision", "v1", "--file", path) == 0
    graphs = [f"{ontology_id}:v1" for ontology_id in ONTOLOGY_IDS]
    assert run("publish", "--domain", DOMAIN, "--release", "A", *sum((["--graph", g] for g in graphs), [])) == 0


# ── initialization and registration ───────────────────────────────────────────


def test_init_registers_the_pair(workspace, capsys):
    assert run("init", "--uuid", FIXTURE_NAMESPACE_UUID, "--domain", DOMAIN) == 0

    payload = emit(capsys)

    assert payload["domain"] == DOMAIN
    assert payload["uuid"] == FIXTURE_NAMESPACE_UUID
    assert payload["created"] is True


def test_register_ontology_resolves_the_graph_iri_server_side(workspace, capsys):
    assert run("init", "--uuid", FIXTURE_NAMESPACE_UUID, "--domain", DOMAIN) == 0
    capsys.readouterr()

    assert run("register-ontology", "--domain", DOMAIN, "--ontology", "sales") == 0

    payload = emit(capsys)
    assert payload["graphIri"] == graph_iri_for(DOMAIN, "sales")


# ── import ───────────────────────────────────────────────────────────────────


def test_import_saves_an_immutable_revision(workspace, capsys):
    seed_domain(workspace)
    _, tmp_path = workspace
    capsys.readouterr()

    path = write_turtle(tmp_path, "sales-v1.ttl", SALES_V1)
    assert run("import", "--domain", DOMAIN, "--ontology", "sales", "--revision", "v1", "--file", path) == 0

    payload = emit(capsys)
    assert payload["revision"] == "v1"
    assert payload["bytes"] == len(SALES_V1.encode("utf-8"))


def test_import_refuses_malformed_turtle(workspace):
    seed_domain(workspace)
    _, tmp_path = workspace
    path = write_turtle(tmp_path, "broken.ttl", "@prefix ex: <https://e/> . ex:a ex:b")

    with pytest.raises(OntologyParseError) as excinfo:
        run("import", "--domain", DOMAIN, "--ontology", "sales", "--revision", "v1", "--file", path)

    assert "Turtle" in str(excinfo.value)


def test_import_refuses_a_missing_file(workspace, capsys):
    seed_domain(workspace)
    capsys.readouterr()

    assert run("import", "--domain", DOMAIN, "--ontology", "sales", "--revision", "v1", "--file", "/nonexistent") == 2

    assert "No such file" in capsys.readouterr().err


def test_import_refuses_an_illegal_revision_name(workspace):
    seed_domain(workspace)
    _, tmp_path = workspace
    path = write_turtle(tmp_path, "sales.ttl", SALES_V1)

    with pytest.raises(ValueError):
        run("import", "--domain", DOMAIN, "--ontology", "sales", "--revision", "../v1", "--file", path)


# ── publish ──────────────────────────────────────────────────────────────────


def test_publish_registers_the_release_and_its_graphs(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)

    payload = emit(capsys)

    assert payload["release"] == "A"
    assert payload["manifestSha256"]
    assert {g["ontologyId"] for g in payload["graphs"]} == set(ONTOLOGY_IDS)
    assert all(g["graphIri"].startswith(f"https://coa.local/{DOMAIN}/") for g in payload["graphs"])


def test_publish_refuses_the_invalid_candidate(workspace):
    """Task 2.6: an invalid candidate is never published, so it never reaches a slot."""
    seed_domain(workspace)
    _, tmp_path = workspace
    for ontology_id, turtle in RELEASE_C_SOURCES.items():
        path = write_turtle(tmp_path, f"{ontology_id}-c.ttl", turtle)
        assert run("import", "--domain", DOMAIN, "--ontology", ontology_id, "--revision", "v2", "--file", path) == 0
    graphs = [f"{ontology_id}:v2" for ontology_id in ONTOLOGY_IDS]

    with pytest.raises(TermValidationError) as excinfo:
        run("publish", "--domain", DOMAIN, "--release", "C", *sum((["--graph", g] for g in graphs), []))

    assert any("placed" in issue.term for issue in excinfo.value.issues)


def test_publish_refuses_an_unregistered_ontology(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    code = run("publish", "--domain", DOMAIN, "--release", "Z", "--graph", "unknown:v1")

    assert code == 2
    assert "not registered" in capsys.readouterr().err


def test_publish_refuses_a_malformed_graph_argument(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    code = run("publish", "--domain", DOMAIN, "--release", "Z", "--graph", "sales")

    assert code == 2
    assert "expected <ontology-id>:<revision>" in capsys.readouterr().err


def test_publish_refuses_a_revision_that_was_never_imported(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    code = run("publish", "--domain", DOMAIN, "--release", "Z", "--graph", "sales:v9")

    assert code == 2
    assert "run import first" in capsys.readouterr().err


# ── export ───────────────────────────────────────────────────────────────────


def test_export_returns_one_graph_only(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    assert run("export", "--domain", DOMAIN, "--release", "A", "--ontology", "sales") == 0

    out = capsys.readouterr().out
    assert "ex:Order" in out
    # No other graph's declarations may be mixed in.
    assert "ex:Customer" not in out
    assert "ex:Supplier" not in out


def test_export_writes_a_file_with_its_graph_name(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    _, tmp_path = workspace
    capsys.readouterr()
    target = tmp_path / "sales.ttl"

    assert run("export", "--domain", DOMAIN, "--release", "A", "--ontology", "sales", "--output", str(target)) == 0

    payload = emit(capsys)
    assert payload["graphIri"] == graph_iri_for(DOMAIN, "sales")
    assert payload["revision"] == "v1"
    assert target.read_text(encoding="utf-8") == SALES_V1


def test_export_refuses_an_ontology_the_release_does_not_contain(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    code = run("export", "--domain", DOMAIN, "--release", "A", "--ontology", "unknown")

    assert code == 2
    assert "has no ontology" in capsys.readouterr().err


# ── status ───────────────────────────────────────────────────────────────────


def test_status_reports_the_pointer_and_history(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    assert run("status", "--domain", DOMAIN) == 0

    payload = emit(capsys)
    assert payload["activeRelease"] is None
    assert payload["updateSeq"] == 0
    assert {r["release"] for r in payload["releases"]} == {"A"}
    assert payload["history"] == []


def test_status_requires_a_state_directory(monkeypatch, capsys):
    monkeypatch.delenv("COA_VS01_STATE", raising=False)
    monkeypatch.setenv("COA_VS01_OPERATOR", OPERATOR)

    assert run("status", "--domain", DOMAIN) == 2

    assert "No state directory" in capsys.readouterr().err


def test_status_requires_an_operator(workspace, monkeypatch, capsys):
    seed_domain(workspace)
    monkeypatch.delenv("COA_VS01_OPERATOR", raising=False)
    capsys.readouterr()

    assert run("status", "--domain", DOMAIN) == 2

    assert "No operator" in capsys.readouterr().err


# ── retire ───────────────────────────────────────────────────────────────────


def test_retire_marks_the_release(workspace, capsys):
    seed_domain(workspace)
    import_release_a(workspace)
    capsys.readouterr()

    assert run("retire", "--domain", DOMAIN, "--release", "A") == 0

    assert emit(capsys)["retired"] is True


# ── the switch commands need a slot identity from the environment ────────────


def test_deploy_without_a_slot_identity_is_refused(workspace, capsys, monkeypatch):
    seed_domain(workspace)
    import_release_a(workspace)
    monkeypatch.delenv("COA_VS01_DEPLOY_USER", raising=False)
    monkeypatch.delenv("COA_VS01_DEPLOY_PASSWORD", raising=False)
    capsys.readouterr()

    code = run(
        "deploy",
        "--domain",
        DOMAIN,
        "--release",
        "A",
        "--slot-url",
        "http://127.0.0.1:3032",
        "--dataset",
        "tdb-b",
        "--expected-seq",
        "0",
    )

    assert code == 2
    assert "Slot identity missing" in capsys.readouterr().err


def test_deploy_refuses_a_retired_release(workspace, capsys, monkeypatch):
    seed_domain(workspace)
    import_release_a(workspace)
    run("retire", "--domain", DOMAIN, "--release", "A")
    monkeypatch.setenv("COA_VS01_DEPLOY_USER", "coa-deploy")
    monkeypatch.setenv("COA_VS01_DEPLOY_PASSWORD", "irrelevant")
    capsys.readouterr()

    with pytest.raises(DeploymentRefusedError) as excinfo:
        run(
            "deploy",
            "--domain",
            DOMAIN,
            "--release",
            "A",
            "--slot-url",
            "http://127.0.0.1:3032",
            "--dataset",
            "tdb-b",
            "--expected-seq",
            "0",
        )

    assert "retired" in str(excinfo.value)


def test_the_switch_commands_accept_no_graph_iri(workspace):
    """The graph name is resolved by the server; no command takes one."""
    from coa_ontology.local.cli import build_parser

    parser = build_parser()
    for command in ("deploy", "rollback", "rebuild"):
        with pytest.raises(SystemExit):
            parser.parse_args(
                [
                    command,
                    "--domain",
                    DOMAIN,
                    "--release",
                    "A",
                    "--slot-url",
                    "http://127.0.0.1:3032",
                    "--dataset",
                    "tdb-b",
                    "--expected-seq",
                    "0",
                    "--graph-iri",
                    "https://coa.local/other/x",
                ]
            )


# ── the commands are never MCP tools ─────────────────────────────────────────


def test_the_local_commands_are_not_registered_as_mcp_tools():
    """Design step 1: MCP 不提供导入和导出命令."""
    import coa_ontology.local.cli as cli

    source = cli.__doc__ or ""
    assert "never registered as MCP tools" in source

    # The module exposes no MCP server, no tool registry and no tool decorator.
    assert not hasattr(cli, "mcp")
    assert not hasattr(cli, "tool")
    assert not hasattr(cli, "register_tool")


def test_the_local_package_is_not_imported_by_the_mcp_server():
    """A discovery caller must not reach a management command through the MCP package."""
    import coa_mcp.server as server

    assert "coa_ontology.local" not in (server.__doc__ or "")
    for name in dir(server):
        value = getattr(server, name)
        module = getattr(value, "__module__", "") or ""
        assert not module.startswith("coa_ontology.local")


def test_a_sealed_slot_refuses_a_second_deploy_through_the_adapter(workspace):
    """The write surface closes after verification, so a slot cannot be reused."""
    state_dir, _ = workspace
    seed_domain(workspace)
    import_release_a(workspace)

    class Slot:
        def __init__(self) -> None:
            self.graphs: dict[str, str] = {}

        def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
            self.graphs[graph_iri] = turtle

        def get_graph(self, url: str, graph_iri: str) -> str | None:
            return self.graphs.get(graph_iri)

        def select(self, url: str, query: str) -> list[dict[str, str]]:
            return [{"g": iri} for iri in sorted(self.graphs)]

        def ask(self, url: str, query: str) -> bool:
            return False

    from coa_ontology.local import CONTROL_DB_NAME, LocalArtifacts, LocalControl, ReleaseDeployer
    from coa_ontology.local.jena import SlotEndpoint, SlotSealedError

    slot = Slot()
    adapter = build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=slot)
    with LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=frozenset({OPERATOR})) as control:
        deployer = ReleaseDeployer(control, LocalArtifacts(state_dir))
        deployer.deploy(DOMAIN, "A", adapter, operator=OPERATOR, dataset="tdb-b", read_endpoint="x", expected_seq=0)

    assert adapter.sealed is True
    with pytest.raises(SlotSealedError):
        adapter.load_turtle("sales", SALES_V2)


def test_an_invalid_candidate_never_becomes_a_release(workspace):
    """The invalid C stays unpublished, so no slot can ever load it."""
    seed_domain(workspace)
    _, tmp_path = workspace
    for ontology_id, turtle in RELEASE_C_SOURCES.items():
        path = write_turtle(tmp_path, f"{ontology_id}-c.ttl", turtle)
        assert run("import", "--domain", DOMAIN, "--ontology", ontology_id, "--revision", "v2", "--file", path) == 0
    graphs = [f"{ontology_id}:v2" for ontology_id in ONTOLOGY_IDS]

    with pytest.raises(TermValidationError):
        run("publish", "--domain", DOMAIN, "--release", "C", *sum((["--graph", g] for g in graphs), []))

    assert run("status", "--domain", DOMAIN) == 0


def test_the_invalid_sales_graph_is_the_only_difference(workspace):
    """Sanity: the C fixture differs from A only in the sales graph."""
    assert RELEASE_C_SOURCES["customer"] == CUSTOMER_V1
    assert RELEASE_C_SOURCES["sales"] == SALES_INVALID_C
    assert RELEASE_C_SOURCES["product"] == PRODUCT_V1
    assert RELEASE_C_SOURCES["supplier"] == SUPPLIER_V1
