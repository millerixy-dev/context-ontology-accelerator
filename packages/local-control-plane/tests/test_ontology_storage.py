"""VS-ONTOLOGY-01 task 3.1 — the single ontology storage binding.

The tests run against the round-b ExtendDB container on 127.0.0.1:18090 (the
same endpoint the 1.7 evidence validated) and moto-backed S3 for the object
paths. They cover the 3.1 acceptance points: exclusive registration across
namespaces and against pre-existing CLI rows, D4-validated conditional task
advancement, single-consume upload intents, staged-vs-snapshot key isolation,
immutable snapshots, corrupted-object rejection, rebinding read-back after a
"restart", and the frozen binding (no runtime table switching, no dual write).
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import uuid
from collections.abc import Iterator

import boto3
import pytest
from coa_local_control_plane.ontology_storage import (
    IntentError,
    OntologyStorage,
    RegistrationConflictError,
    StagedObjectMismatch,
    TaskGenerationConflictError,
)
from moto import mock_aws

ENDPOINT = "http://127.0.0.1:18090"
REGION = "us-east-1"
TABLE = "vs-onto01-ontology"
IDEMPOTENCY_TABLE = "vs-onto01-idempotency"
# extenddb-dev 的内置示例凭据（见 scripts/vs-ontology-01/storage_env.py）。
EXAMPLE_AK = "AKIAIOSFODNN7EXAMPLE"
EXAMPLE_SK = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _probe_ready() -> bool:
    """A real ListTables against the shared ExtendDB endpoint."""
    client = boto3.client(
        "dynamodb",
        endpoint_url=ENDPOINT,
        region_name=REGION,
        aws_access_key_id=EXAMPLE_AK,
        aws_secret_access_key=EXAMPLE_SK,
    )
    try:
        client.list_tables()
    except Exception:  # noqa: BLE001
        return False
    return True


@pytest.fixture(scope="module")
def storage_env() -> Iterator[dict[str, str]]:
    """Install the controlled endpoint environment before the first native import."""
    if not _probe_ready():
        pytest.skip("ExtendDB 127.0.0.1:18090 不可用；先运行 scripts/vs-ontology-01/run_storage.py up")
    os.environ["AWS_ENDPOINT_URL_DYNAMODB"] = ENDPOINT
    os.environ["DYNAMODB_TABLE"] = TABLE
    os.environ["DYNAMODB_REGION"] = REGION
    os.environ["IDEMPOTENCY_TABLE"] = IDEMPOTENCY_TABLE
    os.environ["ONTOLOGY_ARTIFACTS_BUCKET"] = "vs-onto01-artifacts"
    os.environ["AWS_ACCESS_KEY_ID"] = EXAMPLE_AK
    os.environ["AWS_SECRET_ACCESS_KEY"] = EXAMPLE_SK
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)
    # 原生模块缓存的是首次导入时的 resource；本模块统一从当前环境重建。
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    # boto3 顶层 resource()/client() 共享 default session，其凭据在首次解析后缓存。
    # 先前测试的 build_app 已把 COA_AUTH 凭据（local/local）缓存进去；生产中授权与
    # 本体存储是同一个受控端点、同一套凭据，不存在切换；本测试进程里是两个本地
    # 端点，因此显式重置 default session（等价于新进程），并在模块结束后恢复。
    old_default_session = boto3.DEFAULT_SESSION
    boto3.DEFAULT_SESSION = None
    yield {"table": TABLE, "idempotency": IDEMPOTENCY_TABLE, "region": REGION}
    boto3.DEFAULT_SESSION = old_default_session


@pytest.fixture()
def storage(storage_env: dict[str, str]) -> OntologyStorage:
    return OntologyStorage(bucket="vs-onto01-test-objects")


@pytest.fixture()
def moto_s3(storage_env: dict[str, str]) -> Iterator[OntologyStorage]:
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket="vs-onto01-test-objects")
        yield OntologyStorage(bucket="vs-onto01-test-objects")


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


# ----------------------------------------------------------------------
# Binding: frozen, environment-derived, no runtime re-pointing


def test_binding_is_frozen_and_matches_env(storage: OntologyStorage) -> None:
    binding = storage.binding
    assert binding.table == TABLE
    assert binding.region == REGION
    assert binding.endpoint_env == ENDPOINT
    assert binding.idempotency_table == IDEMPOTENCY_TABLE
    assert binding.bucket == "vs-onto01-test-objects"
    with pytest.raises(dataclasses.FrozenInstanceError):
        binding.table = "other-table"  # type: ignore[misc]


# ----------------------------------------------------------------------
# Registry: exclusivity across namespaces and against existing CLI rows


def test_register_exclusive_first_write_wins(storage: OntologyStorage) -> None:
    ns, oid = _unique("ns"), _unique("onto")
    record = storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=_unique("job"))
    assert record["registered_by_job"]
    stored = storage.get_registration(ns, oid)
    assert stored is not None
    assert stored["SK"] == f"ONTOLOGY#{oid}"
    assert stored["status"] == "ingesting"


def test_register_exclusive_conflicts_with_existing_cli_row(storage: OntologyStorage) -> None:
    """A pre-existing completed row (native CLI data) is never overwritten."""
    ns, oid = _unique("ns"), _unique("onto")
    native_row = storage._native.put_ontology_registry(
        ns, oid, {"uri": f"https://example.com/{oid}", "parseStatus": "loaded"}
    )
    with pytest.raises(RegistrationConflictError):
        storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=_unique("job"))
    stored = storage.get_registration(ns, oid)
    assert stored is not None
    assert stored["uri"] == native_row["uri"]
    assert "registered_by_job" not in stored


def test_register_exclusive_over_own_placeholder(storage: OntologyStorage) -> None:
    """The task that owns the ``ingesting`` placeholder may complete its row."""
    ns, oid = _unique("ns"), _unique("onto")
    job = _unique("job")
    storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=job)
    # 占位期间，同任务可以再次登记（重放幂等），占位状态保持。
    storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=job)
    stored = storage.get_registration(ns, oid)
    assert stored is not None
    assert stored["registered_by_job"] == job
    assert stored["status"] == "ingesting"
    # 完成写入走原生路径：全量重写丢弃瞬态 status，此后任何占位登记都被拒绝。
    storage._native.put_ontology_registry(ns, oid, {"uri": f"https://example.com/{oid}", "parseStatus": "loaded"})
    final = storage.get_registration(ns, oid)
    assert final is not None
    assert final["parseStatus"] == "loaded"
    assert "status" not in final
    with pytest.raises(RegistrationConflictError):
        storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=_unique("job"))


def test_cross_namespace_same_id_both_register(storage: OntologyStorage) -> None:
    oid = _unique("onto")
    ns1, ns2 = _unique("ns"), _unique("ns")
    storage.register_exclusive(ns1, oid, payload_tag="ttl", job_id=_unique("job"))
    storage.register_exclusive(ns2, oid, payload_tag="ttl", job_id=_unique("job"))
    assert storage.get_registration(ns1, oid) is not None
    assert storage.get_registration(ns2, oid) is not None


# ----------------------------------------------------------------------
# Tasks: D4-validated conditional advancement


def test_advance_task_without_guards_writes_status(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid)
    storage.advance_task(job, ns, status="running")
    task = storage.get_task(job, ns)
    assert task is not None and task["status"] == "running"


def test_advance_task_expected_status_guard(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid)
    storage.advance_task(job, ns, status="running", expected_status="pending")
    # 第二次再带同一期望状态：行已不是 pending，守卫必须拒绝。
    with pytest.raises(TaskGenerationConflictError):
        storage.advance_task(job, ns, status="completed", expected_status="pending")
    task = storage.get_task(job, ns)
    assert task is not None and task["status"] == "running"


def test_advance_task_generation_guard(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid, generation=1)
    storage.advance_task(job, ns, status="running", generation=1)
    # 旧代次的迟到写入被拒绝。
    with pytest.raises(TaskGenerationConflictError):
        storage.advance_task(job, ns, status="completed", generation=0)
    task = storage.get_task(job, ns)
    assert task is not None and task["generation"] == 1


def test_advance_task_owner_guard(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid, generation=0, owner_job=job)
    with pytest.raises(TaskGenerationConflictError):
        storage.advance_task(job, ns, status="running", expected_owner_job="other-job")
    task = storage.get_task(job, ns)
    assert task is not None and task["status"] == "pending"


def test_advance_task_writes_result_and_error(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid)
    storage.advance_task(job, ns, status="completed", result={"registrationId": "reg-1"})
    task = storage.get_task(job, ns)
    assert task is not None and task["result"] == {"registrationId": "reg-1"}
    job2 = _unique("job")
    storage.put_task(job2, ns, oid)
    storage.advance_task(job2, ns, status="error", error="boom")
    task2 = storage.get_task(job2, ns)
    assert task2 is not None and task2["error"] == "boom"


# ----------------------------------------------------------------------
# Upload intents: single consume


def test_intent_single_consume(storage: OntologyStorage) -> None:
    ns = _unique("ns")
    intent = _unique("intent")
    payload = {"purpose": "ontology-upload", "requestFingerprint": "fp-1", "jobId": "job-1"}
    storage.put_intent(intent, ns, payload)
    consumed = storage.consume_intent(intent, purpose="ontology-upload", fingerprint="fp-1")
    assert consumed["jobId"] == "job-1"
    # 第二次消费同一意图：行已被原子删除，强读返回 missing（同样是 caller-safe 的 409）。
    # ``consumed`` 只在并发窗口（读到了行、条件删除却失败）出现，由 D4 组合写入证据覆盖。
    with pytest.raises(IntentError) as exc:
        storage.consume_intent(intent, purpose="ontology-upload", fingerprint="fp-1")
    assert exc.value.kind in {"consumed", "missing"}


def test_intent_mismatched_purpose_and_fingerprint(storage: OntologyStorage) -> None:
    ns = _unique("ns")
    intent = _unique("intent")
    storage.put_intent(intent, ns, {"purpose": "ontology-upload", "requestFingerprint": "fp-1"})
    with pytest.raises(IntentError) as exc_purpose:
        storage.consume_intent(intent, purpose="other-purpose", fingerprint="fp-1")
    assert exc_purpose.value.kind == "mismatched"
    with pytest.raises(IntentError) as exc_fp:
        storage.consume_intent(intent, purpose="ontology-upload", fingerprint="fp-2")
    assert exc_fp.value.kind == "mismatched"
    # 未消费的意图仍在。
    assert storage._table().get_item(Key={"PK": f"INTENT#{intent}", "SK": "INTENT"}).get("Item") is not None


def test_intent_missing(storage: OntologyStorage) -> None:
    with pytest.raises(IntentError) as exc:
        storage.consume_intent(_unique("intent"), purpose="ontology-upload", fingerprint="fp")
    assert exc.value.kind == "missing"


# ----------------------------------------------------------------------
# Objects: staging vs snapshot isolation, corruption, immutability


def test_staging_and_snapshot_prefix_isolation(moto_s3: OntologyStorage) -> None:
    key_a = OntologyStorage.staging_key("ns-a", "upload-1", "onto.ttl")
    key_b = OntologyStorage.snapshot_key("reg-1", "deadbeef")
    assert key_a.startswith("ontology-uploads/")
    assert key_b.startswith("ontology-snapshots/")
    assert not key_a.startswith("ontology-snapshots/")
    assert not key_b.startswith("ontology-uploads/")


def test_load_staged_object_rejects_corrupted_bytes(moto_s3: OntologyStorage) -> None:
    client = moto_s3._s3
    body = b"@prefix ex: <http://example.com/> ."
    digest = hashlib.sha256(body).hexdigest()
    key = OntologyStorage.staging_key("ns-b", "upload-2", "onto.ttl")
    client.put_object(Bucket=moto_s3.binding.bucket, Key=key, Body=body)
    assert moto_s3.load_staged_object(key, expected_sha256=digest) == body.decode("utf-8")
    client.put_object(Bucket=moto_s3.binding.bucket, Key=key, Body=body + b" tampered")
    with pytest.raises(StagedObjectMismatch):
        moto_s3.load_staged_object(key, expected_sha256=digest)


def test_snapshot_immutable_and_digest_checked(moto_s3: OntologyStorage) -> None:
    content = "@prefix ex: <http://example.com/> .\nex:a ex:p ex:b ."
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    key = OntologyStorage.snapshot_key("reg-2", digest)
    moto_s3.put_snapshot(key, content=content, expected_digest=digest)
    # 摘要不匹配的内容在写入前被拒绝。
    with pytest.raises(StagedObjectMismatch):
        moto_s3.put_snapshot(key, content="other", expected_digest=digest)
    # 同键二次写入：不可变快照必须失败。
    with pytest.raises(RegistrationConflictError):
        moto_s3.put_snapshot(key, content=content, expected_digest=digest)
    assert moto_s3.get_snapshot(key) == content


# ----------------------------------------------------------------------
# Rebinding: a fresh process sees the same rows (pytest-level restart)


def test_rebinding_reads_back_same_rows(storage: OntologyStorage) -> None:
    ns, oid, job = _unique("ns"), _unique("onto"), _unique("job")
    storage.put_task(job, ns, oid, generation=2, owner_job=job)
    storage.advance_task(job, ns, status="running", generation=2)
    storage.register_exclusive(ns, oid, payload_tag="ttl", job_id=job)

    reborn = OntologyStorage(bucket=storage.binding.bucket)
    task = reborn.get_task(job, ns)
    assert task is not None
    assert task["status"] == "running" and task["generation"] == 2
    registration = reborn.get_registration(ns, oid)
    assert registration is not None
    assert registration["status"] == "ingesting"
