"""VS-ONTOLOGY-01 task 3.6 — ingest-status polling and the read-only graph reads.

Same environment as the executor tests: real ExtendDB + real SeaweedFS, one
snapshot per registration, and no online triple store anywhere (the absence
of Fuseki *is* the no-deployment browsing assertion). Covers D2's 200 / 404
/ 503 (an outage is never a fabricated ``failed``), the D1 paging checks on
the listing, the native overview shape with independent limit/offset paging
and totals, the sample seed, the same-domain same-IRI ambiguity, and the
GraphVertex-shaped class lookup restricted to registered snapshots.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import boto3
import pytest
from coa_common.idempotency import IdempotencyStoreError
from coa_local_control_plane.ontology_executor import OntologyExecutor
from coa_local_control_plane.ontology_graph import GraphReadError, read_class, read_ingest_status, read_overview
from coa_local_control_plane.ontology_storage import OntologyStorage
from ontology_env import extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

TTL_TWO_CLASSES = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    "@prefix ex: <http://example.com/> .\n"
    "ex:Customer a owl:Class ; rdfs:label 'Customer' ; rdfs:comment 'A customer' .\n"
    "ex:Order a owl:Class ; rdfs:subClassOf ex:Customer ; rdfs:label 'Order' .\n"
    "ex:hasOrder a owl:ObjectProperty ; rdfs:domain ex:Customer ; rdfs:range ex:Order ; rdfs:label 'has order' .\n"
    "ex:name a owl:DatatypeProperty ; rdfs:domain ex:Customer ; rdfs:range xsd:string .\n"
)


@pytest.fixture(scope="module")
def storage_env() -> Iterator[None]:
    install_extenddb_env(endpoint=extenddb_endpoint())
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    old = boto3.DEFAULT_SESSION
    boto3.DEFAULT_SESSION = None
    yield
    boto3.DEFAULT_SESSION = old


@pytest.fixture()
def storage(storage_env: None) -> OntologyStorage:
    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return storage


@pytest.fixture()
def registered(storage: OntologyStorage) -> dict:
    """One completed registration of TTL_TWO_CLASSES in a fresh namespace."""
    from coa_local_control_plane.ontology_uploads import UploadService

    ns = f"pytest36-{uuid.uuid4().hex[:10]}"
    service = UploadService(storage)
    issued = service.issue(
        ns,
        principal_id="alice",
        body={"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )
    storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=TTL_TWO_CLASSES.encode("utf-8"))
    accepted = service.accept(
        ns, "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"}
    )
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None
    outcome = executor.execute(task, ns)
    assert outcome.status == "completed"
    return {"ns": ns, "jobId": accepted["jobId"], "outcome": outcome}


# ----------------------------------------------------------------------
# Ingest status (D2)


def test_ingest_status_completed_shape(storage: OntologyStorage, registered: dict) -> None:
    status = read_ingest_status(storage, registered["ns"], "sales-crm", registered["jobId"])
    assert status["jobId"] == registered["jobId"]
    assert status["status"] == "completed"
    assert status["result"]["ontologyId"] == "sales-crm"
    assert status["result"]["classCount"] == 2
    assert status["result"]["embeddingCount"] == 0  # 本地执行器不伪造向量计数


def test_ingest_status_404_unknown_and_cross_ontology(storage: OntologyStorage, registered: dict) -> None:
    ns = registered["ns"]
    with pytest.raises(GraphReadError) as unknown:
        read_ingest_status(storage, ns, "sales-crm", f"job-{uuid.uuid4().hex[:8]}")
    assert unknown.value.kind == "not_found"
    # jobId 属于另一本体：同样 404，不泄露行内容。
    with pytest.raises(GraphReadError) as cross:
        read_ingest_status(storage, ns, "other-onto", registered["jobId"])
    assert cross.value.kind == "not_found"


def test_ingest_status_outage_is_503_never_failed(storage: OntologyStorage, registered: dict) -> None:
    """The dependency is down: the real state is unknowable, so nothing is served."""

    class Outage:
        def get_task(self, *a: object, **k: object) -> None:
            raise IdempotencyStoreError("dynamodb unavailable")

    broken = Outage()
    with pytest.raises(IdempotencyStoreError):
        read_ingest_status(broken, registered["ns"], "sales-crm", registered["jobId"])


# ----------------------------------------------------------------------
# Overview projection


def test_overview_totals_and_pages(storage: OntologyStorage, registered: dict) -> None:
    ns = registered["ns"]
    overview = read_overview(storage, ns, "sales-crm")
    assert overview["totalClasses"] == 2
    assert overview["totalObjectProperties"] == 1
    assert overview["totalDatatypeProperties"] == 1
    assert {c["uri"] for c in overview["classes"]} == {"http://example.com/Customer", "http://example.com/Order"}
    assert overview["classes"][0]["subClassOf"] == []
    order = next(c for c in overview["classes"] if c["uri"] == "http://example.com/Order")
    assert order["subClassOf"] == ["http://example.com/Customer"]
    prop = overview["objectProperties"][0]
    assert prop["uri"] == "http://example.com/hasOrder"
    assert prop["domain"] == "http://example.com/Customer"
    assert prop["range"] == "http://example.com/Order"
    assert overview["datatypeProperties"][0]["range"] == "http://www.w3.org/2001/XMLSchema#string"

    # limit/offset 独立分页。
    paged = read_overview(storage, ns, "sales-crm", limit=1, offset=1)
    assert [c["uri"] for c in paged["classes"]] == ["http://example.com/Order"]
    assert paged["totalClasses"] == 2
    beyond = read_overview(storage, ns, "sales-crm", limit=10, offset=99)
    assert beyond["classes"] == [] and beyond["totalClasses"] == 2


def test_overview_sample_is_bounded_roots_without_properties(storage: OntologyStorage, registered: dict) -> None:
    overview = read_overview(storage, registered["ns"], "sales-crm", sample=True)
    assert [c["uri"] for c in overview["classes"]] == ["http://example.com/Customer"]  # 根类（无本图父类）
    assert overview["objectProperties"] == []
    assert overview["datatypeProperties"] == []
    assert overview["totalClasses"] == 2


def test_overview_unregistered_is_404(storage: OntologyStorage, registered: dict) -> None:
    with pytest.raises(GraphReadError) as exc:
        read_overview(storage, registered["ns"], "no-such-onto")
    assert exc.value.kind == "not_found"


# ----------------------------------------------------------------------
# Class vertex lookup


def test_class_vertex_shape_and_edges(storage: OntologyStorage, registered: dict) -> None:
    vertex = read_class(storage, registered["ns"], "http://example.com/Order")
    assert vertex["kind"] == "class"
    assert vertex["labels"] == ["Order"]
    assert any(t.endswith("owl#Class") for t in vertex["types"])
    sub_edges = [e for e in vertex["edges"] if e["predicate"].endswith("subClassOf")]
    assert len(sub_edges) == 1
    assert sub_edges[0]["neighbor"]["uri"] == "http://example.com/Customer"
    assert sub_edges[0]["neighbor"]["kind"] == "class"
    property_edges = [e for e in vertex["edges"] if e["predicate"].endswith("hasOrder")]
    assert len(property_edges) == 1
    assert property_edges[0]["direction"] == "incoming"
    assert property_edges[0]["neighbor"]["uri"] == "http://example.com/Customer"
    customer = read_class(storage, registered["ns"], "http://example.com/Customer")
    outgoing = [e for e in customer["edges"] if e["predicate"].endswith("hasOrder")]
    assert len(outgoing) == 1
    assert outgoing[0]["direction"] == "outgoing"
    assert outgoing[0]["neighbor"]["uri"] == "http://example.com/Order"
    assert vertex["isMapped"] is False


def test_same_domain_same_iri_ambiguity(storage: OntologyStorage, registered: dict) -> None:
    """Two registered ontologies defining the same IRI must be disambiguated."""
    from coa_local_control_plane.ontology_uploads import UploadService

    ns = registered["ns"]
    service = UploadService(storage)
    issued = service.issue(
        ns,
        principal_id="alice",
        body={"filename": "clone.ttl", "contentType": "text/turtle", "ontologyId": "sales-clone", "title": "Clone"},
    )
    storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=TTL_TWO_CLASSES.encode("utf-8"))
    service.accept(
        ns, "sales-clone", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Clone"}
    )
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None
    outcome = executor.execute(task, ns)
    assert outcome.status == "completed"

    with pytest.raises(GraphReadError) as exc:
        read_class(storage, ns, "http://example.com/Order")
    assert exc.value.kind == "ambiguous"
    # 按登记引用限定后成功。
    first = read_overview(storage, ns, "sales-crm")
    vertex = read_class(
        storage,
        ns,
        "http://example.com/Order",
        registration_id=first["graphUri"] and read_registration_id(storage, ns, "sales-crm"),
    )
    assert vertex["kind"] == "class"


def read_registration_id(storage: OntologyStorage, ns: str, ontology_id: str) -> str:
    registration = storage.get_registration(ns, ontology_id)
    assert registration is not None
    return str(registration["registrationId"])


# ----------------------------------------------------------------------
# No-deployment browsing and listing paging (D1)


def test_browsing_works_without_any_deployment(storage: OntologyStorage, registered: dict) -> None:
    """The reads serve from snapshots only; no Fuseki, no deployment, no network."""
    overview = read_overview(storage, registered["ns"], "sales-crm")
    assert overview["totalClasses"] == 2
    vertex = read_class(storage, registered["ns"], "http://example.com/Customer")
    assert vertex["labels"] == ["Customer"]


def test_registry_listing_paging_d1(storage: OntologyStorage, registered: dict) -> None:
    """D1's page length 1 and the empty-page continuation on the native paging."""
    from coa_local_control_plane.ontology_uploads import UploadService

    ns = registered["ns"]
    # 再登记一行，让页长 1 有两页可走。
    service = UploadService(storage)
    issued = service.issue(
        ns,
        principal_id="alice",
        body={"filename": "clone.ttl", "contentType": "text/turtle", "ontologyId": "sales-clone", "title": "Clone"},
    )
    storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=TTL_TWO_CLASSES.encode("utf-8"))
    service.accept(
        ns, "sales-clone", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Clone"}
    )
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None
    assert executor.execute(task, ns).status == "completed"

    items1, next_key = storage._native.list_ontologies_registry_page(ns, limit=1)
    assert len(items1) == 1
    assert next_key is not None  # 还有第二行
    items2, next_key2 = storage._native.list_ontologies_registry_page(ns, limit=1, exclusive_start_key=next_key)
    assert len(items2) == 1
    # 行耗尽：next_key 变 None，客户端停止续读。
    assert next_key2 is None
    assert {i["ontology_id"] for i in items1 + items2} == {"sales-crm", "sales-clone"}
    # 页短/空但仍可安全续读：过滤无匹配时返回空页。
    empty, key_empty = storage._native.list_ontologies_registry_page(
        ns, limit=1, attribute_equals={"uri": "no-such-uri"}
    )
    assert empty == []
