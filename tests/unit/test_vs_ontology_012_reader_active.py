# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Route B readers: the ACTIVE pointer is the only serving source (VS-ONTOLOGY-012).

The SQL Serve side binds through the engine's ACTIVE row, refuses every stale
in-flight request at delivery, and answers the deployment's reader-confirm
step. The static manifest writer keeps its pre-012 behavior (test_vs_ontology_010).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from coa_mcp.local_discovery import resolve_schema
from coa_serve.local_query_app import loopback_allowed_hosts
from vs_sdm_04_harness import NS, SRC
from vs_sdm_05_harness import SERVE_ORIGIN, SERVE_PORT

# The SDM harness installs the deployment module on sys.path.
from sdm_connector.sql_serve import (  # isort: skip
    SqlServeApp,
    SqlServeConfig,
    SqlServeConfigError,
    select_ttl_writer,
)
from sdm_connector.ttl_context import ActiveTtlWriter, TtlWriter

pytestmark = pytest.mark.unit

DEPLOYMENT = "20261229T101112Z-deadbeef"
REDEPLOYMENT = "20261229T120000Z-cafebabe"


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


def _seed_active(aws: Any, root: Path, namespace: str, deployment: str, manifest: bytes) -> str:
    artifact = root / namespace / deployment
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "release.json").write_bytes(manifest)
    aws.put_item(
        Item={
            "PK": f"NAMESPACE#{namespace}",
            "SK": "ACTIVE",
            "version": 1,
            "deployment_id": deployment,
            "artifact_ref": f"{namespace}/{deployment}/release.json",
            "digest": hashlib.sha256(manifest).hexdigest(),
        }
    )
    return hashlib.sha256(manifest).hexdigest()


@pytest.fixture()
def active_release(tmp_path: Path, aws: Any) -> tuple[Path, str, dict[str, Any]]:
    """The route B layout: one committed deployment under the shared release root."""
    root = tmp_path / "releases"
    from coa_model_runtime.graphs import graph_iri_for

    ttl = b"""
@prefix ex: <urn:test:> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:C a owl:Class ; rdfs:label "Items" .
ex:p a owl:DatatypeProperty ; rdfs:domain ex:C ; rdfs:label "Item number" .
ex:q a owl:DatatypeProperty ; rdfs:domain ex:C ; rdfs:label "RESTRICTED" .
"""
    (root / NS / DEPLOYMENT).mkdir(parents=True)
    (root / NS / DEPLOYMENT / "model.ttl").write_bytes(ttl)
    doc = dict(
        namespaceId=NS,
        domainKey="sales",
        graphs=[
            dict(
                ontologyId="items",
                graphIri=graph_iri_for("sales", "items"),
                file="model.ttl",
                sha256=hashlib.sha256(ttl).hexdigest(),
            )
        ],
        release="r1",
        model=dict(
            code="items",
            sourceId=SRC,
            modelVersion="v1",
            discoveryDigest="d",
            classIri="urn:test:C",
            columns={"id": "urn:test:p", "secret": "urn:test:q"},
        ),
    )
    manifest = json.dumps(doc).encode()
    digest = _seed_active(aws, root, NS, DEPLOYMENT, manifest)
    fp = dict(
        release="r1",
        database="db",
        modelVersion="v1",
        discoveryDigest="d",
        approvedColumns=["id", "secret"],
        columns=[["id", "int", 1], ["secret", "string", 2]],
    )
    return root, digest, dict(namespaceId=NS, sourceId=SRC, code="items", fingerprint=fp)


async def test_the_writer_binds_through_active_and_refuses_stale_requests(
    active_release: tuple[Path, str, dict[str, Any]], aws: Any
) -> None:
    root, _digest, record = active_release
    llm = SimpleNamespace()
    writer = ActiveTtlWriter(root, llm)
    generator, probe = writer.bind(NS, SRC, record, frozenset(["id"]))
    assert generator is not None
    probe()

    # Same version redeployed: a new immutable directory and pointer movement.
    manifest = (root / NS / DEPLOYMENT / "release.json").read_bytes()
    _seed_active(aws, root, NS, REDEPLOYMENT, manifest)
    (root / NS / REDEPLOYMENT / "model.ttl").write_bytes((root / NS / DEPLOYMENT / "model.ttl").read_bytes())
    aws.update_item(
        Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"},
        UpdateExpression="SET deployment_id = :d, artifact_ref = :r",
        ExpressionAttributeValues={":d": REDEPLOYMENT, ":r": f"{NS}/{REDEPLOYMENT}/release.json"},
    )
    with pytest.raises(ValueError, match="stale"):
        probe()
    # A fresh request binds to the redeployment; only the in-flight one is stale.
    new_generator, new_probe = writer.bind(NS, SRC, record, frozenset(["id"]))
    assert new_generator is not None
    new_probe()


async def test_a_revoked_or_unreadable_registry_refuses_the_writer(
    active_release: tuple[Path, str, dict[str, Any]], aws: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _digest, record = active_release
    llm = SimpleNamespace()
    generator, probe = ActiveTtlWriter(root, llm).bind(NS, SRC, record, frozenset(["id"]))
    assert generator is not None
    aws.delete_item(Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"})
    with pytest.raises(ValueError, match="no ACTIVE deployment"):
        probe()
    # A registry outage must refuse too, never fall back to the last known row.
    monkeypatch.setenv("DYNAMODB_TABLE", "absent-table")
    with pytest.raises(ValueError, match="unreadable"):
        ActiveTtlWriter(root, llm).bind(NS, SRC, record, frozenset(["id"]))


def test_discovery_resolves_the_active_deployment(active_release: tuple[Path, str, dict[str, Any]]) -> None:
    root, _digest, _record = active_release
    result = resolve_schema(
        root / "unused-state",
        NS,
        ttl=True,
        ttl_root=root,
        limit=1,
        include_properties=False,
        class_filter="urn:test:C",
        username="",
        password="",
    )
    assert result.payload and result.payload["ontologyVersion"] == "r1"
    assert result.payload["classes"] == [{"uri": "urn:test:C", "label": "Items"}]


def _config(federation: tuple[str, ...] = ()) -> SqlServeConfig:
    return SqlServeConfig(
        namespace_id=NS,
        source_id=SRC,
        model_code="items",
        registry_path="/r",
        version_manifest_path="/v",
        binding_manifest_path="/b",
        readiness_store_path="/s",
        snapshot_basis="live",
        federation_models=federation,
    )


def test_the_serving_source_is_selected_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("COA_TTL_RELEASE_ROOT", raising=False)
    monkeypatch.delenv("SDM_SQL_TTL_MANIFEST", raising=False)
    llm = SimpleNamespace()
    assert select_ttl_writer(_config(), llm) == (None, None)
    monkeypatch.setenv("SDM_SQL_TTL_MANIFEST", str(tmp_path / "release.json"))
    writer, ops_root = select_ttl_writer(_config(), llm)
    assert isinstance(writer, TtlWriter) and ops_root is None
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(tmp_path))
    with pytest.raises(SqlServeConfigError, match="one TTL source"):
        select_ttl_writer(_config(), llm)
    monkeypatch.delenv("SDM_SQL_TTL_MANIFEST")
    writer, ops_root = select_ttl_writer(_config(), llm)
    assert isinstance(writer, ActiveTtlWriter) and ops_root == tmp_path
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", "relative/root")
    with pytest.raises(SqlServeConfigError, match="absolute"):
        select_ttl_writer(_config(), llm)
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(tmp_path))
    with pytest.raises(SqlServeConfigError, match="single model"):
        select_ttl_writer(_config(("companion",)), llm)


async def _post_ops(app: SqlServeApp, payload: dict[str, Any] | bytes) -> tuple[int, dict[str, Any]]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=SERVE_ORIGIN) as client:
        response = await client.post(
            "/ops/deploy-verify",
            content=payload if isinstance(payload, bytes) else json.dumps(payload).encode(),
            headers={"host": f"127.0.0.1:{SERVE_PORT}", "content-type": "application/json"},
        )
    return response.status_code, response.json()


def _verify_app(ops_release_root: Path | None) -> SqlServeApp:
    return SqlServeApp(
        SimpleNamespace(correlation_factory=None),  # the ops route answers before any dependency is touched
        allowed_hosts=loopback_allowed_hosts("127.0.0.1", SERVE_PORT),
        coordinator=None,
        source_id=SRC,
        model_code="items",
        approved_table="items",
        ops_release_root=ops_release_root,
    )


async def test_the_reader_confirms_a_candidate_by_deployment_id(
    active_release: tuple[Path, str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, _record = active_release
    app = _verify_app(root)
    status, body = await _post_ops(app, {"namespaceId": NS, "deploymentId": DEPLOYMENT})
    assert (status, body) == (200, {"ok": True, "digest": digest})
    status, body = await _post_ops(app, {"namespaceId": NS, "deploymentId": "20261229T101112Z-missing00"})
    assert status == 200 and body["ok"] is False
    status, body = await _post_ops(app, {"namespaceId": NS})
    assert status == 400 and body["ok"] is False


async def test_the_verify_endpoint_stays_off_without_a_release_root() -> None:
    app = _verify_app(None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=SERVE_ORIGIN) as client:
        response = await client.post(
            "/ops/deploy-verify",
            json={"namespaceId": NS, "deploymentId": DEPLOYMENT},
            headers={"host": f"127.0.0.1:{SERVE_PORT}"},
        )
    assert response.status_code == 404
