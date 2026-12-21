"""VS-ONTOLOGY-01 task 3.2 — the upload binding layer.

DynamoDB side runs against the real round-b ExtendDB endpoint; the S3 side
runs against the real SeaweedFS 4.58 instance from the 1.8 evidence (same
endpoint, admin credentials, bucket ``ontology-uploads-local``), so this file
doubles as the pytest-level re-verification of the real endpoint. moto is not
usable here: while ``mock_aws`` is active it swaps the credentials of every
botocore client, which would also corrupt the direct ExtendDB calls.

The 3.2 assertions: issue binds principal, namespace UUID, ontology id, key,
format, size limit and expiry into the intent row with a server-side random
key; a different principal, wrong namespace, forged key, changed parameters,
oversized or cleaned-up object all fail closed and leave no task row behind.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from coa_local_control_plane.ontology_storage import OntologyStorage
from coa_local_control_plane.ontology_uploads import (
    UPLOAD_MAX_BYTES,
    UPLOAD_URL_TTL_S,
    UploadBindingError,
    UploadService,
)
from ontology_env import extenddb_endpoint, install_extenddb_env

# SeaweedFS 实例与凭据固定为 1.8 证据环境的值（s3.config，本机回环）。
S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"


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
def service(storage_env: None) -> UploadService:
    storage = OntologyStorage(bucket=S3_BUCKET)
    # S3 client 用显式 admin 凭据与端点：进程环境里 AWS_ACCESS_KEY_ID 属于 ExtendDB。
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return UploadService(storage)


def _ns() -> str:
    # 每个测试独立命名空间，键天然隔离 1.8 证据数据。
    return f"pytest32-{uuid.uuid4().hex[:10]}"


def _issue(service: UploadService, namespace: str, principal: str = "alice") -> dict:
    return service.issue(
        namespace,
        principal_id=principal,
        body={"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )


def _upload(service: UploadService, issued: dict, body: bytes = b"@prefix ex: <http://e.com/> .") -> None:
    service._storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=body)


def _cleanup(service: UploadService, issued: dict) -> None:
    with contextlib.suppress(Exception):
        service._storage._s3.delete_object(Bucket=S3_BUCKET, Key=issued["s3Key"])


# ----------------------------------------------------------------------
# Issue: server-side random key and the full intent binding


def test_issue_binds_all_fields(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    try:
        assert issued["s3Key"] == f"ontology-uploads/{ns}/{issued['uploadId']}/sales.ttl"
        assert issued["uploadId"] and issued["format"] == "turtle"
        assert "Expires=" in issued["uploadUrl"] or "X-Amz-Expires" in issued["uploadUrl"]
        record = service._storage.get_intent(issued["uploadId"])
        assert record is not None
        assert record["principalId"] == "alice"
        assert record["namespace"] == ns
        assert record["ontologyId"] == "sales-crm"
        assert record["contentType"] == "text/turtle"
        assert record["maxBytes"] == UPLOAD_MAX_BYTES
        assert record["purpose"] == "ontology-upload"
        # 随机部分必须由服务端生成：两次签发的键不同。
        issued2 = _issue(service, ns)
        assert issued2["s3Key"] != issued["s3Key"]
        _cleanup(service, issued2)
    finally:
        _cleanup(service, issued)


def test_issue_rejects_bad_filename_and_content_type(service: UploadService) -> None:
    ns = _ns()
    for bad in ("", "../evil.ttl", "a/b.ttl", "a\\b.ttl"):
        with pytest.raises(UploadBindingError) as exc:
            service.issue(
                ns, principal_id="alice", body={"filename": bad, "contentType": "text/turtle", "ontologyId": "o"}
            )
        assert exc.value.kind == "bad_request"
    with pytest.raises(UploadBindingError) as exc:
        service.issue(
            ns, principal_id="alice", body={"filename": "x.txt", "contentType": "text/plain", "ontologyId": "o"}
        )
    assert exc.value.kind == "bad_request"


def test_issue_ttl_and_expiry_recorded(service: UploadService) -> None:
    issued = _issue(service, _ns())
    _cleanup(service, issued)
    record = service._storage.get_intent(issued["uploadId"])
    assert record is not None
    expiry = datetime.fromisoformat(record["expiresAt"])
    assert timedelta(0) < expiry - datetime.now(UTC) <= timedelta(seconds=UPLOAD_URL_TTL_S)


# ----------------------------------------------------------------------
# Accept: happy path and every 3.2 rejection


def test_accept_creates_one_pending_task(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    _upload(service, issued)
    try:
        result = service.accept(
            ns, "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"}
        )
        assert result["status"] == "pending"
        task = service._storage.get_task(result["jobId"], ns)
        assert task is not None
        assert task["status"] == "pending"
        assert task["ontology_id"] == "sales-crm"
    finally:
        _cleanup(service, issued)


def test_accept_rejects_forged_key(service: UploadService) -> None:
    ns = _ns()
    with pytest.raises(UploadBindingError) as exc:
        service.accept(ns, "sales-crm", principal_id="alice", body={"s3Key": "uploads/other/x.ttl", "format": "turtle"})
    assert exc.value.kind == "bad_key"
    with pytest.raises(UploadBindingError) as exc:
        service.accept(
            ns,
            "sales-crm",
            principal_id="alice",
            body={"s3Key": f"ontology-uploads/{_ns()}/no-such/upload.ttl", "format": "turtle"},
        )
    assert exc.value.kind == "bad_key"


def test_accept_rejects_wrong_namespace(service: UploadService) -> None:
    issued = _issue(service, _ns())
    _upload(service, issued)
    try:
        with pytest.raises(UploadBindingError) as exc:
            service.accept(
                _ns(), "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle"}
            )
        assert exc.value.kind == "bad_key"  # 键的命名空间段先拒绝
    finally:
        _cleanup(service, issued)


def test_accept_rejects_different_principal(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns, principal="alice")
    _upload(service, issued)
    try:
        with pytest.raises(UploadBindingError) as exc:
            service.accept(ns, "sales-crm", principal_id="mallory", body={"s3Key": issued["s3Key"], "format": "turtle"})
        assert exc.value.kind == "mismatched"
    finally:
        _cleanup(service, issued)


def test_accept_rejects_changed_parameters(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    _upload(service, issued)
    try:
        with pytest.raises(UploadBindingError) as exc:
            service.accept(ns, "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "nquads"})
        assert exc.value.kind == "mismatched"
        with pytest.raises(UploadBindingError) as exc:
            service.accept(ns, "other-onto", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle"})
        assert exc.value.kind == "mismatched"
    finally:
        _cleanup(service, issued)


def test_accept_rejects_oversized_object(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    service._storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=b"x" * (UPLOAD_MAX_BYTES + 1))
    try:
        with pytest.raises(UploadBindingError) as exc:
            service.accept(
                ns,
                "sales-crm",
                principal_id="alice",
                body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"},
            )
        assert exc.value.kind == "too_large"
    finally:
        _cleanup(service, issued)


def test_accept_rejects_cleaned_up_object(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    _upload(service, issued)
    service._storage._s3.delete_object(Bucket=S3_BUCKET, Key=issued["s3Key"])
    with pytest.raises(UploadBindingError) as exc:
        service.accept(
            ns, "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"}
        )
    assert exc.value.kind == "missing_object"


def test_accept_rejects_expired_intent(service: UploadService) -> None:
    ns = _ns()
    issued = _issue(service, ns)
    _upload(service, issued)
    try:
        # 把意图的到期时间改到过去，模拟签发后长时间未提交。
        storage = service._storage
        item = storage.get_intent(issued["uploadId"])
        assert item is not None
        item["expiresAt"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        storage._table().put_item(Item=item)
        with pytest.raises(UploadBindingError) as exc:
            service.accept(
                ns,
                "sales-crm",
                principal_id="alice",
                body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"},
            )
        assert exc.value.kind == "expired"
    finally:
        _cleanup(service, issued)


def test_rejections_leave_no_task_rows(service: UploadService) -> None:
    """Every rejection path must not create a task: registered content unchanged."""
    ns = _ns()
    issued = _issue(service, ns)
    _upload(service, issued)
    try:
        rejected = 0
        for principal, onto, fmt in (
            ("mallory", "sales-crm", "turtle"),
            ("alice", "other-onto", "turtle"),
            ("alice", "sales-crm", "nquads"),
        ):
            with pytest.raises(UploadBindingError):
                service.accept(ns, onto, principal_id=principal, body={"s3Key": issued["s3Key"], "format": fmt})
            rejected += 1
        assert rejected == 3
        tasks = service._storage._native.list_ingest_jobs(ns)
        assert tasks == []
    finally:
        _cleanup(service, issued)
