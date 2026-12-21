"""VS-ONTOLOGY-01 task 4.6 — replay and recovery for revisions and releases.

Same-token replays return the original 201 receipt with the same result id;
changed parameters are a 409; a revoked caller gets 403 before any stored
receipt is touched. When the response body was lost (too large or the store
failed) or the worker died between the side effect and the receipt, the
receipt is rebuilt from the authoritative records — the revision's provenance,
the registered release's immutable manifest — never by re-executing the write.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import boto3
import pytest
from coa_common.idempotency import IdempotencyStore
from coa_local_control_plane.ontology_deploy import AuthorizationDeniedError
from coa_local_control_plane.ontology_replay import IdempotentWrites, ReplayError
from ontology_env import IDEMPOTENCY_TABLE, extenddb_endpoint, install_extenddb_env
from test_ontology_release import GOOD_TTL, V2_TTL, Env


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


class Harness:
    """One namespace, one registration, and the idempotent write entries."""

    def __init__(self, env: Env, tmp_path) -> None:
        self.env = env
        self.ns = env.new_namespace(tmp_path)
        env.register_ontology(self.ns, "sales-crm", GOOD_TTL)
        registration = env.storage.get_registration(self.ns, "sales-crm")
        assert registration is not None
        self.registration = registration
        self.store = IdempotencyStore(IDEMPOTENCY_TABLE)
        self.writes = IdempotentWrites(
            tmp_path,
            revisions=env.revisions,
            releases=env.releases,
            store=self.store,
        )

    def revision_body(self, token: str = "tok-rev", **extra) -> dict:
        body = {"registrationId": self.registration["registrationId"], "clientToken": token}
        body.update(extra)
        return body

    def domain(self) -> str:
        return self.env.domain_of(self.ns)

    def release_body(self, revision_ids: list[str], token: str = "tok-rel") -> dict:
        return {"revisionIds": revision_ids, "clientToken": token}


@pytest.fixture()
def harness(storage_env: None, tmp_path) -> Harness:
    return Harness(Env(_storage(), tmp_path), tmp_path)


def _storage():
    from coa_local_control_plane.ontology_storage import OntologyStorage

    storage = OntologyStorage(bucket="ontology-uploads-local")
    storage._s3 = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:18333",
        region_name="us-east-1",
        aws_access_key_id="onto01-admin",
        aws_secret_access_key="onto01-admin-secret",
    )
    return storage


# ----------------------------------------------------------------------
# revision replay


def test_revision_replay_returns_original_receipt(harness: Harness) -> None:
    body = harness.revision_body()
    first = harness.writes.create_revision(harness.ns, "alice", body)
    second = harness.writes.create_revision(harness.ns, "alice", body)
    assert second == first  # 原 201 与同一 revisionId
    assert second["revisionId"] == "v1"
    # 不创建第二份修订：下一个修订名仍是 v2（只有 v1 目录存在）。
    assert harness.env.revisions._next_revision_for(harness.ns, body) == "v2"


def test_revision_crash_after_save_rebuilds_receipt(harness: Harness) -> None:
    """制品写入后、回执完成前崩溃：接管后按 provenance 重建，不再新建修订。"""
    import time

    from coa_common.idempotency import record_key, request_fingerprint

    body = harness.revision_body(token="tok-crash")
    key = record_key(operation="LocalModelCreateRevision", principal="alice", scope=harness.ns, token="tok-crash")
    fingerprint = request_fingerprint(
        {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": harness.ns}
    )
    old_now = int(time.time()) - 600  # 受理窗口已过 → 可接管
    assert harness.store.claim(key, operation="LocalModelCreateRevision", fingerprint=fingerprint, now=old_now)
    planned = harness.env.revisions._next_revision_for(harness.ns, body)
    harness.store.set_intended_result(
        key, created_at=old_now, value={"revisionId": planned, "registrationId": harness.registration["registrationId"]}
    )
    harness.env.revisions.create_revision(harness.ns, body)  # 崩溃前制品已写入
    receipt = harness.writes.create_revision(harness.ns, "alice", body)
    assert receipt["revisionId"] == planned  # 恢复原回执，不创建 v2
    record = harness.store.get(key)
    assert record is not None
    assert record["status"] == "COMPLETED"


def test_revision_changed_params_conflict(harness: Harness) -> None:
    harness.writes.create_revision(harness.ns, "alice", harness.revision_body())
    issued = harness.env.service.issue(
        harness.ns,
        principal_id="alice",
        body={"filename": "v2.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "T"},
    )
    harness.env.storage._s3.put_object(
        Bucket="ontology-uploads-local", Key=issued["s3Key"], Body=V2_TTL.encode("utf-8")
    )
    with pytest.raises(ReplayError) as exc:  # 同令牌改参（mode B）→ 409
        harness.writes.create_revision(
            harness.ns,
            "alice",
            harness.revision_body(baseRevisionId="v1", s3Key=issued["s3Key"]),
        )
    assert exc.value.kind == "conflict"


def test_revision_revoked_caller_gets_forbidden_and_no_receipt(harness: Harness) -> None:
    def denied() -> None:
        raise AuthorizationDeniedError("manageOntology revoked")

    harness.writes.create_revision(harness.ns, "alice", harness.revision_body())
    revoked = IdempotentWrites(
        harness.env.state_dir,
        revisions=harness.env.revisions,
        releases=harness.env.releases,
        store=harness.store,
        authorizer=denied,
    )
    with pytest.raises(ReplayError) as exc:
        revoked.create_revision(harness.ns, "alice", harness.revision_body())
    assert exc.value.kind == "forbidden"  # 不泄露旧回执


def test_revision_concurrent_same_token_conflicts(harness: Harness) -> None:
    import time

    from coa_common.idempotency import record_key, request_fingerprint

    body = harness.revision_body(token="tok-live")
    key = record_key(operation="LocalModelCreateRevision", principal="alice", scope=harness.ns, token="tok-live")
    fingerprint = request_fingerprint(
        {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": harness.ns}
    )
    harness.store.claim(key, operation="LocalModelCreateRevision", fingerprint=fingerprint, now=int(time.time()))
    with pytest.raises(ReplayError) as exc:  # 窗口内仍在受理 → 409
        harness.writes.create_revision(harness.ns, "alice", body)
    assert exc.value.kind == "conflict"
    harness.store.release(key, created_at=int(time.time()))  # 清理


# ----------------------------------------------------------------------
# release replay


def test_release_replay_returns_original_receipt(harness: Harness) -> None:
    harness.writes.create_revision(harness.ns, "alice", harness.revision_body())
    first = harness.writes.create_release(harness.ns, "alice", harness.release_body(["sales-crm:v1"]))
    second = harness.writes.create_release(harness.ns, "alice", harness.release_body(["sales-crm:v1"]))
    assert second == first
    with harness.env.open_control() as control:
        assert len(control.releases(harness.domain())) == 1  # 不创建第二份登记


def test_release_lost_receipt_rebuilds_from_registration(harness: Harness) -> None:
    """发布登记后回执丢失（正文超限被省略）：按登记与摘要重建原 201。"""
    from coa_common.idempotency import record_key, request_fingerprint

    harness.writes.create_revision(harness.ns, "alice", harness.revision_body())
    first = harness.writes.create_release(harness.ns, "alice", harness.release_body(["sales-crm:v1"]))
    body = harness.release_body(["sales-crm:v1"])
    key = record_key(operation="LocalModelCreateRelease", principal="alice", scope=harness.ns, token="tok-rel")
    fingerprint = request_fingerprint(
        {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": harness.ns}
    )
    _ = fingerprint
    # 模拟回执正文缺失：重写为 COMPLETED + body_omitted（原生超限降级的形状）。
    harness.store._table.update_item(
        Key={"PK": key},
        UpdateExpression="SET #bo = :omitted REMOVE #b",
        ExpressionAttributeNames={"#bo": "body_omitted", "#b": "body"},
        ExpressionAttributeValues={":omitted": True},
    )
    rebuilt = harness.writes.create_release(harness.ns, "alice", body)
    assert rebuilt["releaseId"] == first["releaseId"]
    assert rebuilt["manifestSha256"] == first["manifestSha256"]
    assert rebuilt["rebuilt"] is True
    assert rebuilt["graphs"] == first["graphs"]  # 清单与摘要与首次结果一致


def test_release_changed_params_conflict(harness: Harness) -> None:
    harness.writes.create_revision(harness.ns, "alice", harness.revision_body())
    harness.writes.create_revision(harness.ns, "alice", harness.revision_body(token="tok-rev2"))
    harness.writes.create_release(harness.ns, "alice", harness.release_body(["sales-crm:v1"], token="tok-rel"))
    with pytest.raises(ReplayError) as exc:  # 同令牌改清单 → 409
        harness.writes.create_release(harness.ns, "alice", harness.release_body(["sales-crm:v2"], token="tok-rel"))
    assert exc.value.kind == "conflict"


def test_release_unconfirmed_result_answers_unavailable(harness: Harness) -> None:
    """意图存在但权威记录不存在：503，不重放执行。"""
    import time

    from coa_common.idempotency import record_key, request_fingerprint

    body = harness.release_body(["sales-crm:v1"], token="tok-ghost")
    key = record_key(operation="LocalModelCreateRelease", principal="alice", scope=harness.ns, token="tok-ghost")
    fingerprint = request_fingerprint(
        {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": harness.ns}
    )
    old_now = int(time.time()) - 600
    assert harness.store.claim(key, operation="LocalModelCreateRelease", fingerprint=fingerprint, now=old_now)
    harness.store.set_intended_result(
        key, created_at=old_now, value={"releaseId": "r-ghost", "manifestSha256": "0" * 64}
    )
    with pytest.raises(ReplayError) as exc:
        harness.writes.create_release(harness.ns, "alice", body)
    assert exc.value.kind == "unavailable"
    _ = json
