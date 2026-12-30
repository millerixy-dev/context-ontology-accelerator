# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS01 LPG contract checks against a persisted ontology deployment."""

import json
from pathlib import Path

import pytest
from coa_ontology.local import cli
from coa_ontology.local.lpg import (
    GraphSchema,
    ImportMapping,
    MappingError,
    OntologyMapping,
    validate_import_mapping,
    validate_mapping,
    validate_schema,
)
from pydantic import ValidationError

from .test_local_deploy import DOMAIN, OPERATOR, seed_release_a, seed_release_b
from .test_local_deploy import state as state

S2 = Path(__file__).resolve().parents[4] / "deploy" / "macos" / "vs01" / "s2"
SOURCE = "s2-neo4j"


def _read(kind):
    return json.loads((S2 / f"{kind}.json").read_bytes())


@pytest.fixture
def active(state):
    root, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    control.set_active(DOMAIN, "B", expected_seq=0, operator=OPERATOR)
    return root, artifacts, control


def _validate(active, schema, mapping):
    _, artifacts, control = active
    return validate_mapping(
        control, artifacts, DOMAIN, SOURCE, GraphSchema.model_validate(schema), OntologyMapping.model_validate(mapping)
    )


def test_cli_traces_placed_through_customer_v1_and_sales_v2(active, capsys):
    root, _, control = active
    before = control.release_digest(DOMAIN, "B")
    args = ["--state", str(root), "validate-lpg", "--domain", DOMAIN, "--graph-source", SOURCE]
    for opt, artifact in (("schema", "lpg-schema"), ("mapping", "lpg-mapping"), ("import-mapping", "import-mapping")):
        args.extend((f"--{opt}", str(S2 / f"{artifact}.json")))
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["release"] == "B" and result["deployment_seq"] == 1
    assert result["manifest_sha256"] == before == control.release_digest(DOMAIN, "B")
    terms = {item["iri"].split("#")[-1]: (item["ontology"], item["revision"]) for item in result["terms"]}
    assert (terms["placed"], terms["Customer"], terms["Order"]) == (
        ("customer", "v1"),
        ("customer", "v1"),
        ("sales", "v2"),
    )
    assert control.bindings(DOMAIN) == []


@pytest.mark.parametrize(
    "change,rule",
    [
        (lambda s: s["nodes"]["OrderLine"].update(key=["order_id", "order_id"]), "key.invalid"),
        (lambda s: s["nodes"]["OrderLine"]["fields"]["line_no"].update(required=False), "key.required"),
        (lambda s: s["nodes"]["SalesOrder"]["fields"]["amount_cents"].update(type="string"), "field.unit"),
        (lambda s: s["nodes"]["SalesOrder"]["fields"]["order_date"].update(type="integer"), "field.timezone"),
        (lambda s: s["relationships"]["PLACED"].update(target="Missing"), "edge.endpoint"),
    ],
)
def test_schema_reports_invalid_structure(change, rule):
    payload = _read("lpg-schema")
    change(payload)
    with pytest.raises(MappingError, match=rule):
        validate_schema(GraphSchema.model_validate(payload))


def test_schema_refuses_unknown_cardinality():
    payload = _read("lpg-schema")
    payload["relationships"]["PLACED"]["exactly_one"] = "either"
    with pytest.raises(ValidationError, match="relationships.PLACED.exactly_one"):
        GraphSchema.model_validate(payload)


@pytest.mark.parametrize(
    "change,rule",
    [
        (lambda m: m.update(graph_source="other"), "mapping.scope"),
        (lambda m: m.update(domain="other"), "mapping.scope"),
        (lambda m: m.update(release="A"), "mapping.active_release"),
        (lambda m: m.update(schema_version="unknown"), "mapping.schema_version"),
        (lambda m: m["nodes"].update(Order=m["nodes"].pop("SalesOrder")), "mapping.labels"),
        (lambda m: m["nodes"]["SalesOrder"]["term"].update(revision="v1"), "term.graph_revision"),
        (lambda m: m["relationships"]["PLACED"].update(graph="https://coa.local/retail/sales"), "term.graph_revision"),
        (
            lambda m: m["relationships"]["PLACED"].update(
                ontology="supplier", graph="https://coa.local/retail/supplier"
            ),
            "term.declaration",
        ),
        (lambda m: m["nodes"]["SalesOrder"]["fields"]["amount_cents"].update(iri="urn:missing"), "term.declaration"),
        (
            lambda m: m["nodes"]["SalesOrder"]["fields"]["amount_cents"].update(iri="https://example.org/sales#status"),
            "term.range",
        ),
    ],
)
def test_mapping_reports_invalid_scope_or_term(active, change, rule):
    mapping = _read("lpg-mapping")
    change(mapping)
    with pytest.raises(MappingError, match=rule):
        _validate(active, _read("lpg-schema"), mapping)


@pytest.mark.parametrize(
    "ends,rule", [({"source": "SalesOrder"}, "edge.direction"), ({"target": "Product"}, "edge.target")]
)
def test_mapping_checks_declared_direction_and_both_ends(active, ends, rule):
    schema = _read("lpg-schema")
    schema["relationships"]["PLACED"].update(ends)
    with pytest.raises(MappingError, match=rule):
        _validate(active, schema, _read("lpg-mapping"))


def test_import_column_rename_preserves_semantic_mapping(active):
    schema = _read("lpg-schema")
    mapping = _read("lpg-mapping")
    original = _validate(active, schema, mapping)
    imports = _read("import-mapping")
    imports["columns"]["SalesOrder"]["amount_cents"] = "payment_amount_minor"
    imports["version"] = "s2-import-v2"
    validate_import_mapping(GraphSchema.model_validate(schema), ImportMapping.model_validate(imports))
    assert _validate(active, schema, mapping) == original


def test_mapping_requires_the_registered_manifest(active):
    root, _, _ = active
    manifest = root / "ontologies" / DOMAIN / "releases" / "B" / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(MappingError, match="mapping.manifest_digest"):
        _validate(active, _read("lpg-schema"), _read("lpg-mapping"))
