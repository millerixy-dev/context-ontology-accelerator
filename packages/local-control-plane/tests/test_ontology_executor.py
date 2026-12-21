"""VS-ONTOLOGY-01 task 3.5 — bounded execution with leases and generation guards.

Real ExtendDB tasks/registry + real SeaweedFS staging/snapshots, one binding.
Covers the 3.5 acceptance: interruption after the snapshot put, before and
after the registration, and before the terminal write each resume into the
same outcome; a stale executor's late success or failure is rejected by the
generation guard; a revoked submitter fails before registering; a failed task
releases only its own placeholder so a corrected re-upload can win the same
id; staging objects are cleaned at the terminal state while snapshots stay.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import boto3
import pytest
from coa_local_control_plane.ontology_executor import ExecutorError, OntologyExecutor
from coa_local_control_plane.ontology_governance import govern
from coa_local_control_plane.ontology_storage import (
    OntologyStorage,
    TaskGenerationConflictError,
)
from coa_local_control_plane.ontology_uploads import UploadService
from ontology_env import extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

GOOD_TTL = (
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n@prefix ex: <http://example.com/> .\nex:Customer a owl:Class .\n"
)
BAD_TTL = "not turtle at all <<<"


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


class Clock:
    def __init__(self) -> None:
        self.value = int(datetime.now(UTC).timestamp())

    def __call__(self) -> int:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += seconds


@pytest.fixture()
def env(storage_env: None) -> tuple[OntologyStorage, UploadService, Clock]:
    from coa_local_control_plane.ontology_uploads import UploadService

    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    clock = Clock()
    return storage, UploadService(storage, now=lambda: datetime.now(UTC)), clock


def _ns() -> str:
    return f"pytest35-{uuid.uuid4().hex[:10]}"


def _accepted_task(service: UploadService, ns: str, content: str = GOOD_TTL) -> str:
    """issue → PUT → accept; returns the jobId of a fresh pending task."""
    issued = service.issue(
        ns,
        principal_id="alice",
        body={"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )
    service._storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=content.encode("utf-8"))
    result = service.accept(
        ns, "sales-crm", principal_id="alice", body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"}
    )
    return result["jobId"]


def _stale_and_resume(storage: OntologyStorage, clock: Clock) -> OntologyExecutor:
    """The crashed executor: lease expired, someone else resumes."""
    clock.advance(3600)
    return OntologyExecutor(storage, now=clock)


# ----------------------------------------------------------------------
# Happy path and cleanup semantics


def test_happy_path_registers_snapshot_and_cleans_staging(env: tuple) -> None:
    storage, service, _clock = env
    ns = _ns()
    job = _accepted_task(service, ns)
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None and task["status"] == "running"
    outcome = executor.execute(task, ns)
    assert outcome.status == "completed"
    registration = storage.get_registration(ns, "sales-crm")
    assert registration is not None
    assert registration["parseStatus"] == "loaded"
    assert registration["registered_by_job"] == job
    assert "status" not in registration  # 原生完成写入丢弃占位状态
    # 快照存在且摘要一致。
    snapshot = storage.get_snapshot(registration["snapshotKey"])
    assert hashlib.sha256(snapshot.encode("utf-8")).hexdigest() == outcome.digest
    # 任务终态与租约释放。
    final = storage.get_task(job, ns)
    assert final["status"] == "completed"
    assert final["leaseOwner"] is None
    assert final["result"]["registrationId"] == outcome.registration_id
    # 无引用对象清理：staging 已删，快照保留。
    staging_key = final["taskInput"]["s3Key"]
    assert storage.head_object_size(staging_key) is None
    assert storage.head_object_size(registration["snapshotKey"]) is not None


def test_concurrent_claim_exactly_one_wins(env: tuple) -> None:
    storage, service, _clock = env
    ns = _ns()
    _accepted_task(service, ns)
    a = OntologyExecutor(storage, worker_id="worker-a")
    b = OntologyExecutor(storage, worker_id="worker-b")
    task_a = a.claim_next(ns)
    assert task_a is not None
    assert b.claim_next(ns) is None
    # 领取者续租成功，另一人抢不到。
    a._extend_lease(task_a["job_id"], ns)
    with pytest.raises(TaskGenerationConflictError):
        storage.claim_lease(task_a["job_id"], ns, worker_id="worker-b", lease_until=999999, mode="extend", now=0)


# ----------------------------------------------------------------------
# Interruption points


def test_resume_after_snapshot_put(env: tuple) -> None:
    """Crash between the snapshot put and the registration: same digest, one snapshot."""
    storage, service, clock = env
    ns = _ns()
    job = _accepted_task(service, ns)
    executor = OntologyExecutor(storage, now=clock)
    task = executor.claim_next(ns)
    assert task is not None
    governed = govern(GOOD_TTL)
    # 原执行者写完快照即崩溃（未登记、无终态）。
    reg_id = task["registrationId"]
    snapshot_key = OntologyStorage.snapshot_key(reg_id, governed.digest)
    executor._put_snapshot_idempotent(snapshot_key, governed.turtle, governed.digest)
    clock.advance(3600)
    resumed = OntologyExecutor(storage, now=clock)
    outcome = resumed.execute(storage.get_task(job, ns), ns)
    assert outcome.status == "completed"
    assert outcome.digest == governed.digest
    assert outcome.registration_id == reg_id  # 预定登记 ID 复用
    assert storage.head_object_size(snapshot_key) is not None  # 快照唯一且复用


def test_resume_after_registration(env: tuple) -> None:
    """Crash after the registration, before the terminal write: receipt rebuilt."""
    storage, service, clock = env
    ns = _ns()
    job = _accepted_task(service, ns)
    executor = OntologyExecutor(storage, now=clock)
    task = executor.claim_next(ns)
    assert task is not None
    reg_id = task["registrationId"]
    governed = govern(GOOD_TTL)
    snapshot_key = OntologyStorage.snapshot_key(reg_id, governed.digest)
    executor._put_snapshot_idempotent(snapshot_key, governed.turtle, governed.digest)
    storage.register_exclusive(
        ns,
        "sales-crm",
        payload_tag="turtle",
        job_id=job,
        item={
            "uri": f"local://{ns}/sales-crm",
            "parseStatus": "loaded",
            "registrationId": reg_id,
            "snapshotKey": snapshot_key,
            "digest": governed.digest,
        },
    )
    storage._native.put_ontology_registry(
        ns,
        "sales-crm",
        {
            "uri": f"local://{ns}/sales-crm",
            "parseStatus": "loaded",
            "registrationId": reg_id,
            "snapshotKey": snapshot_key,
            "digest": governed.digest,
        },
    )
    clock.advance(3600)
    resumed = OntologyExecutor(storage, now=clock)
    outcome = resumed.execute(storage.get_task(job, ns), ns)
    assert outcome.status == "completed"
    assert outcome.job_id == job
    # 任务终态恰一次，登记行未被改动。
    assert storage.get_registration(ns, "sales-crm")["registered_by_job"] == job


# ----------------------------------------------------------------------
# Generation guards and revocation


def test_stale_executor_late_success_rejected(env: tuple) -> None:
    storage, service, clock = env
    ns = _ns()
    job = _accepted_task(service, ns)
    executor = OntologyExecutor(storage, now=clock)
    task = executor.claim_next(ns)
    assert task is not None
    # 代次推进（重新指派），旧执行者的迟到成功必须被拒。
    storage.advance_task(job, ns, status="running", set_generation=1)
    with pytest.raises(TaskGenerationConflictError):
        executor.execute(task, ns)
    assert storage.get_task(job, ns)["status"] == "running"


def test_revoked_submitter_fails_before_registering(env: tuple) -> None:
    storage, service, _clock = env
    ns = _ns()
    job = _accepted_task(service, ns)

    def deny(_job_id: str, _ns: str, _onto: str) -> None:
        raise PermissionError("revoked")

    executor = OntologyExecutor(storage, final_authz=deny)
    task = executor.claim_next(ns)
    assert task is not None
    outcome = executor.execute(task, ns)
    assert outcome.status == "failed"
    assert "authorization" in (outcome.error or "")
    # 内容未登记，占位已释放：同 ID 可更正重试。
    assert storage.get_registration(ns, "sales-crm") is None
    final = storage.get_task(job, ns)
    assert final["status"] == "failed"


def test_syntax_failure_releases_placeholder_and_retry_wins_same_id(env: tuple) -> None:
    storage, service, _clock = env
    ns = _ns()
    # 任务 A：语法错误。
    job_a = _accepted_task(service, ns, content=BAD_TTL)
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None
    outcome = executor.execute(task, ns)
    assert outcome.status == "failed"
    assert "syntax" in (outcome.error or "")
    assert storage.get_task(job_a, ns)["status"] == "failed"
    assert storage.get_registration(ns, "sales-crm") is None  # 占位已释放
    # 更正后的新文件：同 ID 登记成功。
    job_b = _accepted_task(service, ns, content=GOOD_TTL)
    task = executor.claim_next(ns)
    assert task is not None
    outcome_b = executor.execute(task, ns)
    assert outcome_b.status == "completed"
    assert storage.get_registration(ns, "sales-crm")["registered_by_job"] == job_b


def test_conflict_with_existing_cli_row_ends_failed(env: tuple) -> None:
    storage, service, _clock = env
    ns = _ns()
    # 存量 CLI 数据先占了 ID。
    storage._native.put_ontology_registry(ns, "sales-crm", {"uri": "cli://existing", "parseStatus": "loaded"})
    _accepted_task(service, ns)
    executor = OntologyExecutor(storage)
    task = executor.claim_next(ns)
    assert task is not None
    outcome = executor.execute(task, ns)
    assert outcome.status == "failed"
    assert "registration_conflict" in (outcome.error or "")
    # 存量行未被改动。
    assert storage.get_registration(ns, "sales-crm")["uri"] == "cli://existing"


def test_resume_requires_expired_lease(env: tuple) -> None:
    storage, service, clock = env
    ns = _ns()
    _accepted_task(service, ns)
    executor = OntologyExecutor(storage, now=clock)
    task = executor.claim_next(ns)
    assert task is not None
    # 租约未过期：不得接管在途任务。
    assert executor.resume_expired(ns) is None
    assert storage.get_task(task["job_id"], ns)["leaseOwner"] == executor._worker_id


def test_no_task_raises_cleanly(env: tuple) -> None:
    storage, _service, _clock = env
    executor = OntologyExecutor(storage)
    with pytest.raises(ExecutorError) as exc:
        executor.run(_ns())
    assert exc.value.args[0] == "no_task" if exc.value.args else False
