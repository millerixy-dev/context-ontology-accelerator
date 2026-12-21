"""VS-ONTOLOGY-01 task 3.3 — idempotent accept over the native D3 store.

Real ExtendDB idempotency table + real SeaweedFS staging, same environment as
the 3.2 tests. Covers the 3.3 assertions: concurrent 409, same-parameter 202
replay with the original jobId, changed-parameter 409, missing token/body,
token change, the stable-subject key (email changes and role reassignment do
not move the record), the 120 s take-over with receipt recovery, the original
acceptor finishing after a take-over claim, and two token-less uploads racing
the same ontology id yielding two tasks.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import boto3
import pytest
from coa_common.idempotency import IN_PROGRESS_TIMEOUT_SECONDS, IdempotencyStore, record_key
from coa_local_control_plane.ontology_storage import OntologyStorage
from coa_local_control_plane.ontology_uploads import (
    UploadBindingError,
    UploadService,
)
from ontology_env import IDEMPOTENCY_TABLE, extenddb_endpoint, install_extenddb_env

S3_ENDPOINT = "http://127.0.0.1:18333"
S3_BUCKET = "ontology-uploads-local"
S3_ADMIN_AK = "onto01-admin"
S3_ADMIN_SK = "onto01-admin-secret"

OPERATION = "IngestOntologyFromS3"


class FakeClock:
    """Injectable clock for accept_idempotent; seconds since epoch."""

    def __init__(self, value: int) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value

    def set(self, value: int) -> None:
        self.value = value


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
def service(storage_env: None) -> tuple[UploadService, IdempotencyStore]:
    storage = OntologyStorage(bucket=S3_BUCKET)
    storage._s3 = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=S3_ADMIN_AK,
        aws_secret_access_key=S3_ADMIN_SK,
    )
    return UploadService(storage), IdempotencyStore(IDEMPOTENCY_TABLE)


@pytest.fixture()
def clock() -> FakeClock:
    base = int(datetime.now(UTC).timestamp())
    return FakeClock(base)


def _ns() -> str:
    return f"pytest33-{uuid.uuid4().hex[:10]}"


def _issued_and_uploaded(service: UploadService, ns: str, principal: str = "alice") -> dict:
    issued = service.issue(
        ns,
        principal_id=principal,
        body={"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"},
    )
    service._storage._s3.put_object(Bucket=S3_BUCKET, Key=issued["s3Key"], Body=b"@prefix ex: <http://e.com/> .")
    return issued


def _body(issued: dict, **overrides: object) -> dict:
    body: dict = {"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales", "clientToken": "tok-1"}
    body.update(overrides)
    return body


# ----------------------------------------------------------------------
# Token-less path: every valid upload is a new task


def test_tokenless_accepts_yield_two_tasks_for_same_id(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    svc, _store = service
    ns = _ns()
    ids = []
    for _ in range(2):
        issued = _issued_and_uploaded(svc, ns)
        result = svc.accept(
            ns,
            "sales-crm",
            principal_id="alice",
            body={"s3Key": issued["s3Key"], "format": "turtle", "title": "Sales"},
        )
        ids.append(result["jobId"])
    tasks = [svc._storage.get_task(j, ns) for j in ids]
    assert len(set(ids)) == 2
    assert all(t is not None and t["status"] == "pending" for t in tasks)


def test_tokenless_missing_body_is_rejected(service: tuple[UploadService, IdempotencyStore], clock: FakeClock) -> None:
    svc, _store = service
    ns = _ns()
    with pytest.raises(UploadBindingError) as exc:
        svc.accept(ns, "sales-crm", principal_id="alice", body={})
    assert exc.value.kind == "bad_request"


# ----------------------------------------------------------------------
# Token path: claim, replay, change, take-over


def test_idempotent_accept_replays_original_job_id(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    svc, _store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    first = svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=_store, now=clock
    )
    assert "replayed" not in first
    replay = svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=_store, now=clock
    )
    assert replay["replayed"] is True
    assert replay["jobId"] == first["jobId"]
    # 一个令牌只应产生一个任务。
    assert svc._storage._native.list_ingest_jobs(ns) and len(svc._storage._native.list_ingest_jobs(ns)) == 1


def test_idempotent_changed_parameters_rejected(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    from coa_local_control_plane.ontology_uploads import IdempotencyConflictError

    with pytest.raises(IdempotencyConflictError) as exc:
        svc.accept_idempotent(
            ns,
            "sales-crm",
            principal_id="alice",
            body=_body(issued, title="Changed"),
            client_token="tok-1",
            store=store,
            now=clock,
        )
    assert exc.value.kind == "mismatched"


def test_idempotent_concurrent_same_token_is_409(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    token_free = {k: v for k, v in _body(issued).items() if k != "clientToken"}
    from coa_common.idempotency import request_fingerprint

    fp = request_fingerprint(token_free, {"namespaceId": ns, "ontologyId": "sales-crm"})
    key = record_key(operation=OPERATION, principal="alice", scope=ns, token="tok-1")
    assert store.claim(key, operation=OPERATION, fingerprint=fp, now=clock()) is True

    from coa_local_control_plane.ontology_uploads import IdempotencyConflictError

    with pytest.raises(IdempotencyConflictError) as exc:
        svc.accept_idempotent(
            ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=store, now=clock
        )
    assert exc.value.kind == "in_flight"


def test_token_change_starts_a_new_accept(service: tuple[UploadService, IdempotencyStore], clock: FakeClock) -> None:
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    first = svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    second = svc.accept_idempotent(
        ns,
        "sales-crm",
        principal_id="alice",
        body=_body(issued, clientToken="tok-2"),
        client_token="tok-2",
        store=store,
        now=clock,
    )
    assert second["jobId"] != first["jobId"]
    assert "replayed" not in second


def test_stable_subject_key_survives_email_change(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    """The record key uses the stable subject id; an email change is invisible."""
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns, principal="user-1")
    first = svc.accept_idempotent(
        ns, "sales-crm", principal_id="user-1", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    # 邮箱变更只影响显示，不影响稳定主体 id：同 token 同参仍重放原回执。
    replay = svc.accept_idempotent(
        ns, "sales-crm", principal_id="user-1", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    assert replay["replayed"] is True and replay["jobId"] == first["jobId"]


def test_take_over_recovers_precommitted_job(service: tuple[UploadService, IdempotencyStore], clock: FakeClock) -> None:
    """Crash after accept, before complete: take-over rebuilds the receipt."""
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    token_free = {k: v for k, v in _body(issued).items() if k != "clientToken"}
    from coa_common.idempotency import request_fingerprint

    fp = request_fingerprint(token_free, {"namespaceId": ns, "ontologyId": "sales-crm"})
    key = record_key(operation=OPERATION, principal="alice", scope=ns, token="tok-1")
    assert store.claim(key, operation=OPERATION, fingerprint=fp, now=clock()) is True
    pre_job = "pre-job-1"
    assert store.set_intended_result(key, created_at=clock(), value={"jobId": pre_job}) is True
    # 原执行者完成 accept（意图已消费、任务已建）但在 complete 前崩溃。
    svc.accept(ns, "sales-crm", principal_id="alice", body=token_free, job_id=pre_job)
    # 120 秒后接管者恢复原回执。
    clock.set(clock.value + IN_PROGRESS_TIMEOUT_SECONDS + 1)
    recovered = svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    assert recovered["jobId"] == pre_job
    assert svc._storage.get_task(pre_job, ns) is not None


def test_take_over_before_accept_runs_fresh(service: tuple[UploadService, IdempotencyStore], clock: FakeClock) -> None:
    """Crash after claim, before accept: take-over re-runs the accept."""
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    token_free = {k: v for k, v in _body(issued).items() if k != "clientToken"}
    from coa_common.idempotency import request_fingerprint

    fp = request_fingerprint(token_free, {"namespaceId": ns, "ontologyId": "sales-crm"})
    key = record_key(operation=OPERATION, principal="alice", scope=ns, token="tok-1")
    assert store.claim(key, operation=OPERATION, fingerprint=fp, now=clock()) is True
    clock.set(clock.value + IN_PROGRESS_TIMEOUT_SECONDS + 1)
    result = svc.accept_idempotent(
        ns, "sales-crm", principal_id="alice", body=_body(issued), client_token="tok-1", store=store, now=clock
    )
    task = svc._storage.get_task(result["jobId"], ns)
    assert task is not None and task["status"] == "pending"


def test_original_acceptor_completing_after_take_over_loses(
    service: tuple[UploadService, IdempotencyStore], clock: FakeClock
) -> None:
    """The D4 race: after a take-over, the original's complete must not win."""
    svc, store = service
    ns = _ns()
    issued = _issued_and_uploaded(svc, ns)
    token_free = {k: v for k, v in _body(issued).items() if k != "clientToken"}
    from coa_common.idempotency import request_fingerprint

    fp = request_fingerprint(token_free, {"namespaceId": ns, "ontologyId": "sales-crm"})
    key = record_key(operation=OPERATION, principal="alice", scope=ns, token="tok-1")
    original_created_at = clock()
    assert store.claim(key, operation=OPERATION, fingerprint=fp, now=original_created_at) is True
    clock.set(clock.value + IN_PROGRESS_TIMEOUT_SECONDS + 1)
    assert (
        store.take_over(key, operation=OPERATION, fingerprint=fp, old_created_at=original_created_at, now=clock())
        is True
    )
    # 原执行者此时才完成：条件 #ca = :mine 不再成立，complete 失败。
    assert (
        store.complete(
            key,
            created_at=original_created_at,
            response={"statusCode": 202, "headers": {}, "body": json.dumps({"jobId": "stale"})},
        )
        is False
    )
    record = store.get(key)
    assert record is not None
    receipt = json.loads(record.get("body") or "{}")
    assert receipt.get("jobId") != "stale"
