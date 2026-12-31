# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Explorer snapshot reads exactly the committed ACTIVE release, once."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from coa_model_runtime import explorer
from coa_model_runtime.explorer import ExplorerSnapshot, read_explorer_snapshot

pytestmark = pytest.mark.unit

NS = "11111111-2222-4333-8444-555555555555"
DEPLOYMENT = "20261231T034718Z-610bf4f3"
TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <http://coa.local/pc#> .

ex: a owl:Ontology .
ex:Order a owl:Class ;
    rdfs:label "Order" ;
    rdfs:comment "An order." .
ex:orderId a owl:DatatypeProperty ;
    rdfs:label "Order ID" ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .
ex:hasLine a owl:ObjectProperty ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Order .
"""


@pytest.fixture()
def aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Moto-backed engine table, empty; tests seed their own ACTIVE rows."""
    import boto3
    from moto import mock_aws

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("DYNAMODB_TABLE", raising=False)
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="ontology-engine",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )


def _commit(
    root: Path,
    aws: Any,
    doc: dict[str, Any],
    files: dict[str, bytes],
    *,
    deployment: str = DEPLOYMENT,
    version: int = 10,
):
    """Write one deployment's files and manifest, then point ACTIVE at it."""
    artifact = root / NS / deployment
    artifact.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (artifact / name).write_bytes(data)
    manifest = json.dumps(doc).encode()
    (artifact / "release.json").write_bytes(manifest)
    aws.put_item(
        Item={
            "PK": f"NAMESPACE#{NS}",
            "SK": "ACTIVE",
            "version": version,
            "deployment_id": deployment,
            "artifact_ref": f"{NS}/{deployment}/release.json",
            "digest": hashlib.sha256(manifest).hexdigest(),
        }
    )
    return artifact


def _v2(entries: list[dict[str, Any]], *, release: str = "v10") -> dict[str, Any]:
    return {
        "namespaceId": NS,
        "domainKey": NS,
        "formatVersion": 2,
        "release": release,
        "models": [{"code": entry["ontologyId"]} for entry in entries],
        "graphs": entries,
    }


def _entry(ontology_id: str, *, file: str = "ontology.ttl", data: bytes = TURTLE.encode(), **overrides: Any):
    entry = {
        "ontologyId": ontology_id,
        "file": file,
        "graphIri": f"https://coa.local/{NS}/{ontology_id}",
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    entry.update(overrides)
    return entry


@pytest.fixture()
def release_root(tmp_path: Path, aws: Any) -> Path:
    """A root serving one v2 release whose three models share one file."""
    root = tmp_path / "releases"
    entries = [_entry(code) for code in ("model_a", "model_b", "model_c")]
    _commit(root, aws, _v2(entries), {"ontology.ttl": TURTLE.encode()})
    return root


def test_one_file_is_parsed_once_however_many_models_reference_it(
    release_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed: list[int] = []
    real = explorer.parse_single_graph

    def counting(data: str | bytes, **kwargs: Any):
        parsed.append(len(data))
        return real(data, **kwargs)

    monkeypatch.setattr(explorer, "parse_single_graph", counting)
    snapshot = read_explorer_snapshot(NS, release_root=release_root)

    assert parsed == [len(TURTLE.encode())]
    assert isinstance(snapshot, ExplorerSnapshot)
    assert [g.ontology_id for g in snapshot.graphs] == ["model_a", "model_b", "model_c"]
    assert {id(g.triples) for g in snapshot.graphs} == {id(snapshot.graphs[0].triples)}
    assert snapshot.version == 10
    assert snapshot.release == "v10"


def test_the_single_model_release_stays_readable(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    doc = {
        "namespaceId": NS,
        "domainKey": NS,
        "release": "item_impl_detail-v4",
        "model": {"code": "item_impl_detail", "classIri": "http://coa.local/pc#Order"},
        "graphs": [_entry("item_impl_detail")],
    }
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    snapshot = read_explorer_snapshot(NS, release_root=root)

    assert snapshot.release == "item_impl_detail-v4"
    assert len(snapshot.graphs) == 1
    assert snapshot.graphs[0].graph_iri == f"https://coa.local/{NS}/item_impl_detail"


def test_a_missing_active_pointer_refuses(tmp_path: Path, aws: Any) -> None:
    with pytest.raises(ValueError, match="no ACTIVE deployment"):
        read_explorer_snapshot(NS, release_root=tmp_path / "releases")


def test_a_foreign_domain_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    doc = _v2([_entry("model_a")])
    doc["domainKey"] = "22222222-2222-4333-8444-555555555555"
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="another domain"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_bad_graph_digest_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    _commit(root, aws, _v2([_entry("model_a")]), {"ontology.ttl": TURTLE.encode() + b"# tampered\n"})

    with pytest.raises(ValueError, match="declared digest"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_bad_manifest_digest_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    artifact = _commit(root, aws, _v2([_entry("model_a")]), {"ontology.ttl": TURTLE.encode()})
    (artifact / "release.json").write_bytes((artifact / "release.json").read_bytes() + b" ")

    with pytest.raises(ValueError, match="committed digest"):
        read_explorer_snapshot(NS, release_root=root)


@pytest.mark.parametrize("version", [1, 3, "2", None, True])
def test_an_unknown_format_refuses(tmp_path: Path, aws: Any, version: Any) -> None:
    root = tmp_path / "releases"
    doc = _v2([_entry("model_a")])
    doc["formatVersion"] = version
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="format version"):
        read_explorer_snapshot(NS, release_root=root)


def test_models_without_a_format_version_refuse(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    doc = _v2([_entry("model_a")])
    del doc["formatVersion"]
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="without a format version"):
        read_explorer_snapshot(NS, release_root=root)


def test_models_and_graphs_must_agree(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    doc = _v2([_entry("model_a")])
    doc["models"] = [{"code": "model_b"}]
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="models and graphs disagree"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_multi_model_release_built_for_another_version_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    _commit(root, aws, _v2([_entry("model_a")], release="v9"), {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="not version 10"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_foreign_graph_iri_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    entry = _entry("model_a", graphIri="https://coa.local/other/model_a")
    _commit(root, aws, _v2([entry]), {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="declares graph"):
        read_explorer_snapshot(NS, release_root=root)


@pytest.mark.parametrize("file", ["../escape.ttl", "/etc/passwd", "missing.ttl"])
def test_a_file_outside_the_deployment_refuses(tmp_path: Path, aws: Any, file: str) -> None:
    root = tmp_path / "releases"
    data = TURTLE.encode()
    _commit(root, aws, _v2([_entry("model_a", file=file, data=data)]), {"ontology.ttl": data})
    (root / "escape.ttl").write_bytes(data)

    with pytest.raises(ValueError):
        read_explorer_snapshot(NS, release_root=root)


def test_two_files_without_an_owner_refuse(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    other = TURTLE.replace("Order", "Invoice").encode()
    doc = _v2([_entry("model_a"), _entry("model_b", file="other.ttl", data=other)])
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode(), "other.ttl": other})

    with pytest.raises(ValueError, match="cannot attribute them to one ontology"):
        read_explorer_snapshot(NS, release_root=root)


def test_conflicting_digests_for_one_file_refuse(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    data = TURTLE.encode()
    doc = _v2([_entry("model_a"), _entry("model_b", sha256="0" * 64)])
    _commit(root, aws, doc, {"ontology.ttl": data})

    with pytest.raises(ValueError, match="conflicting digests"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_single_model_class_the_ontology_does_not_declare_refuses(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    doc = {
        "namespaceId": NS,
        "domainKey": NS,
        "release": "item_impl_detail-v4",
        "model": {"code": "item_impl_detail", "classIri": "http://coa.local/pc#Absent"},
        "graphs": [_entry("item_impl_detail")],
    }
    _commit(root, aws, doc, {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="maps a class its ontology does not declare"):
        read_explorer_snapshot(NS, release_root=root)


def test_unparsable_and_empty_files_refuse(tmp_path: Path, aws: Any) -> None:
    root = tmp_path / "releases"
    broken = b"@prefix owl: <http://www.w3.org/2002/07/owl#> .\nex:Order a"
    _commit(root, aws, _v2([_entry("model_a", data=broken)]), {"ontology.ttl": broken})

    with pytest.raises(ValueError, match="not well-formed Turtle"):
        read_explorer_snapshot(NS, release_root=root)

    empty = b""
    _commit(
        root,
        aws,
        _v2([_entry("model_a", data=empty)]),
        {"ontology.ttl": empty},
        deployment="20261231T040000Z-empty",
    )

    with pytest.raises(ValueError, match="declares no triples"):
        read_explorer_snapshot(NS, release_root=root)


def test_an_oversized_file_refuses(tmp_path: Path, aws: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "releases"
    monkeypatch.setattr(explorer, "MAX_GRAPH_BYTES", 8)
    _commit(root, aws, _v2([_entry("model_a")]), {"ontology.ttl": TURTLE.encode()})

    with pytest.raises(ValueError, match="exceeds 8 bytes"):
        read_explorer_snapshot(NS, release_root=root)


def test_a_pointer_that_moves_while_reading_refuses(release_root: Path, aws: Any) -> None:
    snapshot = read_explorer_snapshot(NS, release_root=release_root)
    snapshot.confirm()

    new_id = "20261231T050000Z-cafebabe"
    doc = _v2([_entry("model_a")], release="v11")
    _commit(release_root, aws, doc, {"ontology.ttl": TURTLE.encode()}, deployment=new_id, version=11)

    with pytest.raises(ValueError, match="stale"):
        snapshot.confirm()
    assert read_explorer_snapshot(NS, release_root=release_root).deployment_id == new_id
