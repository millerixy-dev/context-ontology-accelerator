"""VS-ONTOLOGY-01 tasks 4.1 + 4.2 — the single revision entry and its gate.

Real ExtendDB registry + real SeaweedFS staging; the revision artifacts and
the control store live in a pytest tmp state directory. Covers 4.1 (both
creation modes, source verification, stable graph names, traceable
provenance, untouched registration and older revisions) and 4.2 (the
discoverability gate: rdfs:Class-only, rdf:Property-only, mixed and valid
OWL inputs; browsable-but-not-discoverable declarations are refused with an
explicit diagnosis, cross-graph references left to the release check).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import boto3
import pytest
from coa_local_control_plane.local_revisions import (
    ONTOLOGY_FILE,
    OPERATOR,
    LocalRevisionService,
    RevisionError,
    check_discoverability,
)
from coa_local_control_plane.ontology_executor import OntologyExecutor
from coa_local_control_plane.ontology_storage import OntologyStorage
from coa_local_control_plane.ontology_uploads import UploadService
from ontology_env import extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

GOOD_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class ; rdfs:label 'Customer' .\n"
    "ex:name a owl:DatatypeProperty ; rdfs:domain ex:Customer ; rdfs:range xsd:string .\n"
)
V2_TTL = GOOD_TTL + "ex:Vip a owl:Class ; rdfs:label 'VIP' .\n"
RDFS_ONLY_TTL = (
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a rdfs:Class .\n"
)
RDF_PROPERTY_ONLY_TTL = (
    "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:name a rdf:Property ; rdfs:domain ex:Customer .\n"
)
MIXED_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class, rdfs:Class .\n"
)


@pytest.fixture(scope="module")
def storage_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    install_extenddb_env(endpoint=extenddb_endpoint())
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    old = boto3.DEFAULT_SESSION
    boto3.DEFAULT_SESSION = None
    yield
    boto3.DEFAULT_SESSION = old


class Env:
    """One control state dir + storage, with helper to register a namespace."""

    def __init__(self, storage: OntologyStorage, state_dir) -> None:
        self.storage = storage
        self.state_dir = state_dir
        self.service = UploadService(storage)
        self.executor = OntologyExecutor(storage)

    def new_namespace(self, tmp_path) -> str:
        from coa_model_runtime.control import LocalControl

        ns_uuid = str(uuid.uuid4())
        name = f"ns-{uuid.uuid4().hex[:10]}"
        control = LocalControl(tmp_path / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
        try:
            control.register_namespace(ns_uuid, name, operator=OPERATOR)
        finally:
            control.close()
        return ns_uuid

    def register_ontology(self, ns: str, ontology_id: str, content: str) -> dict:
        issued = self.service.issue(
            ns,
            principal_id="alice",
            body={"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": ontology_id, "title": "Sales"},
        )
        self.storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=content.encode("utf-8"))
        self.service.accept(
            ns, ontology_id, principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"}
        )
        task = self.executor.claim_next(ns)
        assert task is not None
        outcome = self.executor.execute(task, ns)
        assert outcome.status == "completed", outcome
        return {"outcome": outcome, "issued": issued}

    def revisions(self) -> LocalRevisionService:
        return LocalRevisionService(self.storage, self.state_dir)


@pytest.fixture()
def env(storage_env: None, tmp_path) -> Env:
    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return Env(storage, tmp_path)


# ----------------------------------------------------------------------
# 4.1: mode A — from a registration


def test_mode_a_creates_first_revision_with_provenance(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    result = env.revisions().create_revision(
        ns, {"registrationId": registration["registrationId"], "clientToken": "tok-1"}
    )
    assert result["revisionId"] == "v1"
    assert result["source"] == "registration"
    assert result["digest"] == registration["digest"]
    assert result["graphIri"].endswith("/sales-crm") and "://" in result["graphIri"]  # 图名稳定派生
    # 文件落地：本体制品 + 来源记录。
    revisions = LocalRevisionService(env.storage, env.state_dir)
    files = revisions._artifacts.revision_files(revisions._domain_key(ns), "sales-crm", "v1")
    assert ONTOLOGY_FILE in files and "provenance.json" in files
    provenance_json = revisions._artifacts.read_revision_file(
        revisions._domain_key(ns), "sales-crm", "v1", "provenance.json"
    )
    assert provenance_json is not None
    provenance = json.loads(provenance_json)
    assert provenance["registrationId"] == registration["registrationId"]
    assert provenance["snapshotDigest"] == registration["digest"]
    # 原登记不变。
    after = env.storage.get_registration(ns, "sales-crm")
    assert after is not None
    assert after["digest"] == registration["digest"]


def test_mode_a_accepts_urn_ontology_id_with_encoded_graph_iri(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    ontology_id = "urn:sales:order:live"
    env.register_ontology(ns, ontology_id, GOOD_TTL)
    registration = env.storage.get_registration(ns, ontology_id)
    assert registration is not None
    result = env.revisions().create_revision(
        ns, {"registrationId": registration["registrationId"], "clientToken": "tok-urn"}
    )
    assert result["revisionId"] == "v1"
    assert result["graphIri"].endswith("/urn%3Asales%3Aorder%3Alive")


def test_mode_a_twice_creates_v2_with_stable_graph(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    revisions = env.revisions()
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    body = {"registrationId": registration["registrationId"], "clientToken": "tok-1"}
    first = revisions.create_revision(ns, body)
    second = revisions.create_revision(ns, body)  # 同一登记可再次创建（幂等回执语义在 4.6 复测）
    assert first["graphIri"] == second["graphIri"]  # 图名稳定
    assert first["revisionId"] == "v1" and second["revisionId"] == "v2"


def test_pending_registration_cannot_source_revision(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    # 只占位不执行：parseStatus 仍是 ingesting（带登记 ID 以便查找）。
    wip_id = str(uuid.uuid4())
    env.storage.register_exclusive(ns, "wip-onto", payload_tag="ttl", job_id="job-wip", item={"registrationId": wip_id})
    revisions = env.revisions()
    with pytest.raises(RevisionError) as exc:
        revisions.create_revision(ns, {"registrationId": wip_id, "clientToken": "tok"})
    assert exc.value.kind == "mismatched"


def test_tampered_snapshot_digest_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    # 改登记行的摘要字段，模拟制品被改动。
    row = dict(registration)
    row["digest"] = "0" * 64
    env.storage._table().put_item(Item=row)
    with pytest.raises(RevisionError) as exc:
        env.revisions().create_revision(ns, {"registrationId": registration["registrationId"], "clientToken": "tok"})
    assert exc.value.kind == "mismatched"


# ----------------------------------------------------------------------
# 4.1: mode B — explicit new revision


def test_mode_b_imports_next_revision_keeps_old_and_registry(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    revisions = env.revisions()
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    v1 = revisions.create_revision(ns, {"registrationId": registration["registrationId"], "clientToken": "tok-1"})
    v1_turtle = revisions._artifacts.read_revision_file(revisions._domain_key(ns), "sales-crm", "v1", ONTOLOGY_FILE)
    # 新上传 → v2。
    issued = env.service.issue(
        ns,
        principal_id="alice",
        body={"filename": "sales-v2.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )
    env.storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=V2_TTL.encode("utf-8"))
    v2 = revisions.create_revision(
        ns,
        {
            "registrationId": registration["registrationId"],
            "clientToken": "tok-2",
            "baseRevisionId": v1["revisionId"],
            "s3Key": issued["s3Key"],
        },
    )
    assert v2["revisionId"] == "v2" and v2["source"] == "import"
    assert v2["digest"] != v1["digest"]
    # 旧修订逐字节不变；Registry 摘要不变（新修订不更新登记）。
    assert (
        revisions._artifacts.read_revision_file(revisions._domain_key(ns), "sales-crm", "v1", ONTOLOGY_FILE)
        == v1_turtle
    )
    row_after = env.storage.get_registration(ns, "sales-crm")
    assert row_after is not None and row_after["digest"] == registration["digest"]
    provenance_json = revisions._artifacts.read_revision_file(
        revisions._domain_key(ns), "sales-crm", "v2", "provenance.json"
    )
    assert provenance_json is not None
    provenance = json.loads(provenance_json)
    assert provenance["baseRevisionId"] == "v1"


def test_mode_b_missing_base_revision_refused(env: Env, tmp_path) -> None:
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", GOOD_TTL)
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    issued = env.service.issue(
        ns,
        principal_id="alice",
        body={"filename": "x.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )
    env.storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=V2_TTL.encode("utf-8"))
    with pytest.raises(RevisionError) as exc:
        env.revisions().create_revision(
            ns,
            {
                "registrationId": registration["registrationId"],
                "clientToken": "tok",
                "baseRevisionId": "v99",
                "s3Key": issued["s3Key"],
            },
        )
    assert exc.value.kind == "not_found"


# ----------------------------------------------------------------------
# 4.2: discoverability gate


def _gate(ttl: str) -> None:
    from coa_model_runtime.graphs import graph_iri_for, parse_single_graph

    graph = parse_single_graph(ttl)
    check_discoverability(graph, "onto-x", graph_iri_for("ns-x", "onto-x"))


def test_gate_refuses_rdfs_class_only() -> None:
    with pytest.raises(RevisionError) as exc:
        _gate(RDFS_ONLY_TTL)
    assert exc.value.kind == "not_discoverable"
    assert "http://example.com/Customer" in str(exc.value)
    assert "owl:Class" in str(exc.value)  # 诊断给出补救声明


def test_gate_refuses_rdf_property_only() -> None:
    with pytest.raises(RevisionError) as exc:
        _gate(RDF_PROPERTY_ONLY_TTL)
    assert exc.value.kind == "not_discoverable"


def test_gate_accepts_mixed_and_valid_owl() -> None:
    _gate(MIXED_TTL)  # 混合声明以 owl:Class 为准
    _gate(GOOD_TTL)  # 有效 OWL


def test_gate_runs_on_revision_entry(env: Env, tmp_path) -> None:
    """The gate is part of the entry: a rdfs:Class-only upload cannot become a revision."""
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "sales-crm", RDFS_ONLY_TTL)
    registration = env.storage.get_registration(ns, "sales-crm")
    assert registration is not None
    with pytest.raises(RevisionError) as exc:
        env.revisions().create_revision(ns, {"registrationId": registration["registrationId"], "clientToken": "tok"})
    assert exc.value.kind == "not_discoverable"
