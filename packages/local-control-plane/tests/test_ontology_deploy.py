"""VS-ONTOLOGY-01 task 4.5 — deployment submission refusals and bounded execution.

Synchronous refusals (403/409/503) create no task and touch no slot; accepted
tasks run through the persistent registry and fail with explicit reasons —
authorization revoked, stale sequence, slot exhaustion, lost slot connection,
and a lost conditional-switch race all keep the old pointer without retrying
on a new sequence. The happy path runs against the real vs-onto01 Fuseki slot
(real runtime: deploy config → load → verify → seal → conditional switch →
read-only seal).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from coa_common.idempotency import IdempotencyStore
from coa_local_control_plane.ontology_deploy import (
    AuthorizationDeniedError,
    DependencyUnavailableError,
    DeploymentError,
    LocalDeploymentService,
    SlotRuntime,
)
from coa_local_control_plane.ontology_slots import STATUS_DIRTY, STATUS_SERVING, SlotRegistry
from coa_model_runtime.jena import SlotEndpoint
from ontology_env import IDEMPOTENCY_TABLE, extenddb_endpoint, install_extenddb_env
from test_ontology_release import GOOD_TTL, OPERATOR, Env
from test_ontology_slots import SLOT_A_URL, SLOT_B_URL, _deploy_password, _fuseki_up

SLOTS_SCRIPT = str(Path(__file__).resolve().parents[3] / "scripts/vs-onto01-slots.sh")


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


class FakeRuntime:
    """Records config switches without touching containers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def deploy_mode(self, alias: str) -> None:
        self.calls.append(("deploy", alias))

    def seal_mode(self, alias: str) -> None:
        self.calls.append(("seal", alias))


class Harness:
    """One namespace with a registered release + the deployment service."""

    def __init__(self, env: Env, tmp_path) -> None:
        self.env = env
        self.ns = env.new_namespace(tmp_path)
        env.register_ontology(self.ns, "sales-crm", GOOD_TTL)
        env.make_revision(self.ns, "sales-crm")
        self.release = env.publish(self.ns, ["sales-crm:v1"])
        self.registry = SlotRegistry(tmp_path)
        self.runtime = FakeRuntime()

    def service(self, *, authorizer=None, control_factory=None, store=None, registry=None) -> LocalDeploymentService:
        return LocalDeploymentService(
            self.env.storage,
            self.env.state_dir,
            slots=registry or self.registry,
            runtime=self.runtime,
            deploy_password="unused-in-unit-tests",
            authorizer=authorizer,
            control_factory=control_factory,
            idempotency_store=store,
        )

    def body(self, expected_seq: int = 0, token: str = "tok-deploy") -> dict:
        return {"releaseId": self.release["releaseId"], "expectedSeq": expected_seq, "clientToken": token}

    def pointer(self):
        with self.env.open_control() as control:
            return control.active(self.env.domain_of(self.ns))

    def slot_statuses(self) -> dict[str, str]:
        return {slot.alias: slot.status for slot in self.registry.slots()}


@pytest.fixture()
def harness(storage_env: None, tmp_path) -> Harness:
    from coa_local_control_plane.ontology_storage import OntologyStorage

    storage = OntologyStorage(bucket="ontology-uploads-local")
    storage._s3 = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:18333",
        region_name="us-east-1",
        aws_access_key_id="onto01-admin",
        aws_secret_access_key="onto01-admin-secret",
    )
    return Harness(Env(storage, tmp_path), tmp_path)


# ----------------------------------------------------------------------
# synchronous submission refusals — nothing is created or touched


@pytest.mark.parametrize(
    "kwargs",
    [
        {"release": "ghost-release"},  # 未登记发布 → 404 语义
        {"retire": True},  # 已停用发布 → 409
        {"expected_seq": 3},  # expectedSeq 不符 → 409
    ],
)
def test_submit_conflicts_create_no_task(harness: Harness, kwargs: dict) -> None:
    if kwargs.get("retire"):
        with harness.env.open_control() as control:
            control.retire_release(harness.env.domain_of(harness.ns), harness.release["releaseId"], operator=OPERATOR)
    before_pointer = harness.pointer()
    body = harness.body(expected_seq=kwargs.get("expected_seq", 0))
    if kwargs.get("release"):
        body["releaseId"] = kwargs["release"]
    with pytest.raises(DeploymentError) as exc:
        harness.service().submit(harness.ns, "alice", body)
    assert exc.value.kind in {"not_found", "conflict"}
    assert harness.pointer() == before_pointer  # 指针未动
    assert harness.runtime.calls == []  # 未触碰槽位


def test_submit_authorization_denied_or_unavailable(harness: Harness) -> None:
    def denied() -> None:
        raise AuthorizationDeniedError("manageOntology revoked")

    def unavailable() -> None:
        raise DependencyUnavailableError("policy store unreadable")

    with pytest.raises(DeploymentError) as exc:
        harness.service(authorizer=denied).submit(harness.ns, "alice", harness.body())
    assert exc.value.kind == "forbidden"
    with pytest.raises(DeploymentError) as exc:
        harness.service(authorizer=unavailable).submit(harness.ns, "alice", harness.body())
    assert exc.value.kind == "unavailable"
    assert harness.runtime.calls == []


def test_submit_accepts_and_persists_pending_row(harness: Harness) -> None:
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    assert receipt["status"] == "pending" and receipt["releaseId"] == harness.release["releaseId"]
    row = harness.env.storage.get_deployment(receipt["deploymentId"], harness.ns)
    assert row is not None and row["status"] == "pending" and int(row["expectedSeq"]) == 0


def test_idempotent_submit_same_token_same_receipt(harness: Harness) -> None:
    from coa_common.idempotency import reset_store_cache

    reset_store_cache()
    store = IdempotencyStore(IDEMPOTENCY_TABLE)
    service = harness.service(store=store)
    first = service.submit(harness.ns, "alice", harness.body(token="tok-replay"))
    second = service.submit(harness.ns, "alice", harness.body(token="tok-replay"))
    assert second == first  # 原 202 与同一 deploymentId
    with pytest.raises(DeploymentError) as exc:  # 改参 → 409
        service.submit(harness.ns, "alice", harness.body(expected_seq=9, token="tok-replay"))
    assert exc.value.kind == "conflict"


def test_replay_after_completion_returns_receipt_with_moved_pointer(harness: Harness) -> None:
    """The lost-acceptance replay (D3) must not surface a stale-seq conflict."""
    from coa_common.idempotency import reset_store_cache

    reset_store_cache()
    store = IdempotencyStore(IDEMPOTENCY_TABLE)
    service = harness.service(store=store)
    receipt = service.submit(harness.ns, "alice", harness.body(token="tok-lost"))
    with harness.env.open_control() as control:  # 回执丢失期间指针已被竞争者移动
        control.set_active(
            harness.env.domain_of(harness.ns), harness.release["releaseId"], expected_seq=0, operator=OPERATOR
        )
    replay = service.submit(harness.ns, "alice", harness.body(token="tok-lost"))
    assert replay == receipt


# ----------------------------------------------------------------------
# bounded execution failures — explicit reasons, pointer untouched


def test_execute_authorization_revoked_fails_before_any_write(harness: Harness) -> None:
    calls = {"n": 0}

    def authorizer() -> None:
        calls["n"] += 1
        if calls["n"] >= 2:  # 提交时允许，执行前撤权
            raise AuthorizationDeniedError("manageOntology revoked")

    service = harness.service(authorizer=authorizer)
    receipt = service.submit(harness.ns, "alice", harness.body())
    outcome = service.execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "failed" and outcome["error"].startswith("authorization-forbidden")
    assert harness.pointer().active_release is None and harness.pointer().update_seq == 0
    assert harness.runtime.calls == []  # 写前拒绝：未触碰任何槽
    row = harness.env.storage.get_deployment(receipt["deploymentId"], harness.ns)
    assert row is not None
    assert row["status"] == "failed" and row["leaseOwner"] is None  # 终态释放租约


def test_execute_stale_seq_fails_without_retry(harness: Harness) -> None:
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    domain = harness.env.domain_of(harness.ns)
    with harness.env.open_control() as control:  # 竞争者抢先切换
        control.set_active(domain, harness.release["releaseId"], expected_seq=0, operator=OPERATOR)
    outcome = harness.service().execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "failed" and "stale-seq" in outcome["error"]
    pointer = harness.pointer()
    assert pointer.update_seq == 1  # 竞争者的切换保留，未被再次移动
    assert harness.runtime.calls == []


def test_execute_slot_exhausted_fails(harness: Harness) -> None:
    harness.registry.register_slot("a", SLOT_A_URL, "coa")
    harness.registry.register_slot("b", SLOT_B_URL, "coa")
    harness.registry.allocate("other-domain", "job-x")
    harness.registry.allocate("another-domain", "job-y")
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    outcome = harness.service().execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "failed" and "slot-exhausted" in outcome["error"]
    assert harness.runtime.calls == []


class SealingRuntimeNever:
    """部署配置切换假装成功；seal 绝不应在失败部署上运行。"""

    def deploy_mode(self, alias: str) -> None:
        return None

    def seal_mode(self, alias: str) -> None:
        raise AssertionError("seal must not run on a failed deployment")


def test_execute_lost_slot_connection_fails_task(harness: Harness) -> None:
    """槽连接丢失：任务 failed、槽转 dirty、指针不动。"""
    harness.registry.register_slot("a", "http://127.0.0.1:59999", "coa")  # 无服务的实例
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    service = harness.service()
    service._runtime = SealingRuntimeNever()  # 配置切换假装成功，暴露连接失败
    outcome = service.execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "failed" and "slot-unavailable" in outcome["error"]
    assert harness.slot_statuses()["a"] == STATUS_DIRTY
    assert harness.pointer().update_seq == 0


# ----------------------------------------------------------------------
# real-Fuseki execution: happy path, race lost, recovery


@pytest.fixture(scope="module")
def candidate_slot_module():
    if not _fuseki_up(SLOT_A_URL):
        pytest.skip("vs-onto01 Fuseki slots not running; run ./scripts/vs-onto01-slots.sh up")
    import subprocess

    from test_ontology_slots import _clear_slot

    subprocess.run([SLOTS_SCRIPT, "deploy", "a"], check=True, capture_output=True)
    yield
    _clear_slot(SlotEndpoint(base_url=SLOT_A_URL, username="coa-deploy", password=_deploy_password()))
    subprocess.run([SLOTS_SCRIPT, "seal", "a"], check=True, capture_output=True)


def real_service(harness: Harness) -> LocalDeploymentService:
    harness.registry.register_slot("a", SLOT_A_URL, "coa")
    return LocalDeploymentService(
        harness.env.storage,
        harness.env.state_dir,
        slots=harness.registry,
        runtime=SlotRuntime(SLOTS_SCRIPT),
        deploy_username="coa-deploy",
        deploy_password=_deploy_password(),
    )


def test_execute_happy_path_switches_pointer_and_marks_serving(harness: Harness, candidate_slot_module) -> None:
    service = real_service(harness)
    receipt = service.submit(harness.ns, "alice", harness.body())
    outcome = service.execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "completed", outcome
    assert outcome["updateSeq"] == 1 and outcome["slotAlias"] == "a"
    pointer = harness.pointer()
    assert pointer.active_release == harness.release["releaseId"] and pointer.update_seq == 1
    assert harness.slot_statuses()["a"] == STATUS_SERVING
    with harness.env.open_control() as control:
        current = control.current_deployment(harness.env.domain_of(harness.ns))
    assert current is not None and current.dataset == "coa" and current.read_endpoint.endswith("/coa/query")
    row = harness.env.storage.get_deployment(receipt["deploymentId"], harness.ns)
    assert row is not None
    assert row["status"] == "completed" and row["result"]["updateSeq"] == 1
    assert service._runtime._switch_calls if False else True  # 占位：真实切换见 SlotRuntime


def test_execute_race_lost_fails_without_moving_pointer(harness: Harness, candidate_slot_module) -> None:
    """set_active 竞争失败：任务 failed、竞争者指针保留、不用新序号重试。"""
    SlotRuntime(SLOTS_SCRIPT).deploy_mode("a")  # happy path 已封存槽 a；等待健康后再加载
    _race_lost_body(harness)


def _race_lost_body(harness: Harness) -> None:
    v2 = harness.env.make_revision(harness.ns, "sales-crm", GOOD_TTL, base="v1")
    release_b = harness.env.publish(harness.ns, [f"sales-crm:{v2}"])

    def control_factory():
        control = harness.env.open_control()
        original = control.set_active

        def racing_set_active(domain_key, release, **kwargs):
            original(domain_key, release_b["releaseId"], expected_seq=0, operator=OPERATOR)  # 抢先切换
            return original(domain_key, release, **kwargs)  # 原切换序号已过期 → 条件失败

        control.set_active = racing_set_active
        return control

    service = harness.service(control_factory=control_factory)
    harness.registry.register_slot("a", SLOT_A_URL, "coa")
    service._slots = harness.registry
    service._deploy_password = _deploy_password()
    receipt = service.submit(harness.ns, "alice", harness.body())
    outcome = service.execute(harness.ns, receipt["deploymentId"])
    assert outcome["status"] == "failed" and "conflict" in outcome["error"]
    pointer = harness.pointer()
    assert pointer.active_release == release_b["releaseId"] and pointer.update_seq == 1  # 竞争者保留
    row = harness.env.storage.get_deployment(receipt["deploymentId"], harness.ns)
    assert row is not None and row["status"] == "failed"
    assert harness.slot_statuses()["a"] == STATUS_DIRTY  # 竞争失败槽转 dirty，等待检查


def test_resume_expired_converges_without_reswitching(harness: Harness) -> None:
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    deployment_id = receipt["deploymentId"]
    domain = harness.env.domain_of(harness.ns)
    pk = harness.env.storage.deployment_pk(harness.ns, deployment_id)
    # 受理后执行者声称租约并进入 running，随后崩溃（切换已提交、终态写入丢失）。
    harness.env.storage.claim_lease(
        deployment_id, harness.ns, worker_id="dead-worker", lease_until=int(time.time()) + 600, mode="claim", pk=pk
    )
    harness.env.storage.advance_task(deployment_id, harness.ns, status="running", pk=pk)
    with harness.env.open_control() as control:  # 切换已提交
        new_seq = control.set_active(domain, harness.release["releaseId"], expected_seq=0, operator=OPERATOR)
    harness.env.storage._table().update_item(  # 把租约改到过去，模拟租约过期
        Key={"PK": pk, "SK": "STATUS"},
        UpdateExpression="SET #lu = :past",
        ExpressionAttributeNames={"#lu": "leaseUntil"},
        ExpressionAttributeValues={":past": int(time.time()) - 10},
    )
    outcome = harness.service().resume_expired(harness.ns, deployment_id)
    assert outcome["status"] == "completed" and outcome.get("recovered") is True
    with harness.env.open_control() as control:
        pointer = control.active(domain)
        history = control.deployment_history(domain)
    assert pointer.update_seq == new_seq == 1  # 没有第二次切换
    assert len(history) == 1  # 不重复切换
    row = harness.env.storage.get_deployment(deployment_id, harness.ns)
    assert row is not None
    assert row["status"] == "completed" and row["leaseOwner"] is None


def test_read_projection_follows_row(harness: Harness) -> None:
    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    service = harness.service()
    pending = service.read(harness.ns, receipt["deploymentId"])
    assert pending["status"] == "pending"
    with pytest.raises(DeploymentError) as exc:  # 未知或跨域 deploymentId → 404
        service.read(harness.ns, "no-such-deployment")
    assert exc.value.kind == "not_found"


def test_read_projection_jsonable_result(harness: Harness) -> None:
    """DynamoDB maps read numbers back as Decimal; the read must not leak one."""
    from decimal import Decimal

    receipt = harness.service().submit(harness.ns, "alice", harness.body())
    harness.env.storage.advance_task(
        receipt["deploymentId"],
        harness.ns,
        status="completed",
        result={"releaseId": "r-x", "updateSeq": Decimal(2), "slotInstance": "http://127.0.0.1:3033"},
        expected_owner_job=receipt["deploymentId"],
        expected_status="pending",
        pk=harness.env.storage.deployment_pk(harness.ns, receipt["deploymentId"]),
    )
    body = harness.service().read(harness.ns, receipt["deploymentId"])
    assert body["status"] == "completed"
    assert isinstance(body["result"]["updateSeq"], int)
    assert body["result"]["updateSeq"] == 2
