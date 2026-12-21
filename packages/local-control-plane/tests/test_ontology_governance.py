"""VS-ONTOLOGY-01 task 3.4 — offline governance of the import content.

The native rules are reused verbatim (reserved ids from coa_common, the
derived-marker strip from the native ingest module, offline parsing from
coa_model_runtime). The 3.4 assertions: encoded reserved names are refused at
issue and accept; caller-supplied derived markers and the governed vocabulary
are stripped; unsupported coa_import:* directives are refused (no local R2RML
resolution); syntax errors are refused with row/column hints where available;
owl:imports and external IRIs stay plain triples with no network access; the
governed Turtle — never the raw upload bytes — is what lands in the immutable
snapshot, verifiable against its digest.
"""

from __future__ import annotations

import hashlib
import urllib.parse
import uuid
from collections.abc import Iterator

import pytest
from coa_common.constants import GOVERNED_METRICS_ONTOLOGY_ID, GOVERNED_VOCAB_URI, IMPORT_VOCAB_URI, VOCAB_URI
from coa_local_control_plane.ontology_governance import GovernanceError, govern, validate_ontology_id
from coa_local_control_plane.ontology_uploads import UploadBindingError, UploadService
from ontology_env import extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

OPERATION = "IngestOntologyFromS3"

# 派生标记按谓词 IRI 匹配，必须用原生 VOCAB_URI 生成 payload 才能命中原生规则。
TTL_HEADER = f"@prefix coa: <{VOCAB_URI}> .\n@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
TTL_CLASS = "ex:Customer a owl:Class .\n"


@pytest.fixture(scope="module")
def storage_env() -> Iterator[None]:
    install_extenddb_env(endpoint=extenddb_endpoint())
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    yield


@pytest.fixture()
def service(storage_env: None) -> UploadService:
    import boto3
    from coa_local_control_plane.ontology_storage import OntologyStorage

    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return UploadService(storage)


def _ns() -> str:
    return f"pytest34-{uuid.uuid4().hex[:10]}"


# ----------------------------------------------------------------------
# Reserved ids: plain and encoded variants


def test_plain_and_encoded_reserved_ids_refused() -> None:
    validate_ontology_id("sales-crm")
    for variant in (
        GOVERNED_METRICS_ONTOLOGY_ID,
        urllib.parse.quote(GOVERNED_METRICS_ONTOLOGY_ID, safe=""),
        urllib.parse.quote(urllib.parse.quote(GOVERNED_METRICS_ONTOLOGY_ID, safe=""), safe=""),
        urllib.parse.quote(
            urllib.parse.quote(urllib.parse.quote(GOVERNED_METRICS_ONTOLOGY_ID, safe=""), safe=""), safe=""
        ),
    ):
        with pytest.raises(GovernanceError) as exc:
            validate_ontology_id(variant)
        assert exc.value.kind == "reserved_id"
    with pytest.raises(GovernanceError):
        validate_ontology_id("")
    with pytest.raises(GovernanceError):
        validate_ontology_id(None)


def test_issue_and_accept_refuse_reserved_id(service: UploadService) -> None:
    ns = _ns()
    for variant in (GOVERNED_METRICS_ONTOLOGY_ID, urllib.parse.quote(GOVERNED_METRICS_ONTOLOGY_ID, safe="")):
        with pytest.raises(UploadBindingError) as exc:
            service.issue(
                ns,
                principal_id="alice",
                body={"filename": "x.ttl", "contentType": "text/turtle", "ontologyId": variant, "title": ""},
            )
        assert exc.value.kind == "bad_request"


# ----------------------------------------------------------------------
# Governance: markers, governed vocabulary, imports, syntax, external refs


def _ttl(*lines: str) -> str:
    return TTL_HEADER + "@prefix ex: <http://example.com/> .\n" + "".join(lines)


def test_govern_strips_caller_supplied_derived_markers() -> None:
    payload = _ttl(
        "ex:Customer a owl:Class .\n",
        "ex:Customer coa:isMapped true .\n",
        "ex:Customer coa:physicalName 'customer' .\n",
        "ex:name coa:mappedDomain ex:Customer .\n",
        "ex:name coa:mappedRange ex:Name .\n",
        "ex:Customer coa:queryBackend 'sql' .\n",
        "ex:Customer coa:dataSourceId 'ds-1' .\n",
    )
    content = govern(payload)
    assert content.removed_marker_triples == 6
    for marker in ("isMapped", "physicalName", "mappedDomain", "mappedRange", "queryBackend", "dataSourceId"):
        assert f"coa:{marker}" not in content.turtle
    assert "ex:Customer" in content.turtle  # 业务内容保留


def test_govern_strips_governed_vocabulary() -> None:
    payload = (
        "@prefix gv: <" + GOVERNED_VOCAB_URI + "> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        + TTL_HEADER
        + "@prefix ex: <http://example.com/> .\n"
        "ex:Metric gv:metricOf ex:Dashboard .\n"
        "ex:Fake rdfs:subClassOf gv:GovernedMetric .\n"
        "ex:Customer a owl:Class .\n"
    )
    content = govern(payload)
    assert "gv:metricOf" not in content.turtle
    assert "rdfs:subClassOf" not in content.turtle
    assert content.removed_marker_triples >= 2


def test_govern_refuses_unsupported_import_directives() -> None:
    # coa_import:* 命名空间的指令在本地无法解析：明确拒绝，而不是静默剥离。
    payload = (
        "@prefix imp: <" + IMPORT_VOCAB_URI + "> .\n"
        "@prefix ex: <http://example.com/> .\n"
        "ex:Customer imp:dataSourceName 'crm-db' .\n"
        "ex:Customer imp:ignore true .\n"
    )
    with pytest.raises(GovernanceError) as exc:
        govern(payload)
    assert exc.value.kind == "unsupported_import"
    assert "2 directive triple(s)" in str(exc.value)


def test_govern_refuses_syntax_errors(service: UploadService) -> None:
    with pytest.raises(GovernanceError) as exc:
        govern("this is not turtle at all <<<")
    assert exc.value.kind == "syntax"
    assert "Not well-formed Turtle" in str(exc.value)


def test_govern_keeps_external_references_offline() -> None:
    """owl:imports and absolute IRIs stay plain triples; nothing is dereferenced."""
    payload = (
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        "@prefix ex: <http://example.com/> .\n"
        "<http://example.com/ontologies/sales> owl:imports <http://external.example.com/shared-core> .\n"
        "ex:Customer a owl:Class ; rdfs:seeAlso <http://external.example.com/docs/customer> .\n"
    )
    content = govern(payload)
    assert "<http://external.example.com/shared-core>" in content.turtle
    assert "<http://external.example.com/docs/customer>" in content.turtle


# ----------------------------------------------------------------------
# Snapshot: governed content only, digest-verifiable


def test_governed_content_is_what_the_snapshot_holds(service: UploadService) -> None:
    raw = _ttl(
        "ex:Customer a owl:Class .\n",
        "ex:Customer coa:isMapped true .\n",
    )
    content = govern(raw)
    storage = service._storage
    reg_id = f"reg-{uuid.uuid4().hex[:8]}"
    key = storage.snapshot_key(reg_id, content.digest)
    storage.put_snapshot(key, content=content.turtle, expected_digest=content.digest)
    try:
        stored = storage.get_snapshot(key)
        assert stored == content.turtle
        assert hashlib.sha256(stored.encode("utf-8")).hexdigest() == content.digest
        # 原始字节绝不进快照：isMapped 标记不存在。
        assert "isMapped" not in stored
    finally:
        storage._s3.delete_object(Bucket=S3_BUCKET, Key=key)
