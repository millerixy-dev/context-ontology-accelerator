"""VS-ONTOLOGY-01 task 4.4 — persistent slot mutex and real-Fuseki verification.

Part A: the SQLite slot registry — allocation atomicity, cross-domain and
cross-alias isolation, restart persistence (未决归属 refuses allocation),
slot exhaustion refusing before any write, serving/retained/dirty transitions
and operator-only reclaim.

Part B: ReleaseDeployer verified against the real vs-onto01 Fuseki slots
(./scripts/vs-onto01-slots.sh up): default-graph emptiness, missing and extra
graphs, non-isomorphic read-back, equivalent serialization passing, and a
retired release refused before any write.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from coa_local_control_plane.ontology_slots import (
    STATUS_FREE,
    STATUS_OCCUPIED,
    STATUS_RETAINED,
    STATUS_SERVING,
    SlotError,
    SlotRegistry,
)
from coa_model_runtime.jena import SlotEndpoint, build_jena_adapter
from coa_ontology.local.artifacts import LocalArtifacts
from coa_ontology.local.control import LocalControl
from coa_ontology.local.deploy import ReleaseDeployer
from test_ontology_release import CUSTOMER_TTL, OPERATOR, ORDER_TTL, Env

SLOT_A_URL = "http://127.0.0.1:3033"
SLOT_B_URL = "http://127.0.0.1:3034"
DEPLOY_USER = "coa-deploy"


@pytest.fixture(scope="module")
def storage_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    import boto3
    from ontology_env import extenddb_endpoint, install_extenddb_env

    install_extenddb_env(endpoint=extenddb_endpoint())
    from coa_ontology import dynamo_store as native

    native._table = None
    native._dao = None
    old = boto3.DEFAULT_SESSION
    boto3.DEFAULT_SESSION = None
    yield
    boto3.DEFAULT_SESSION = old


def _deploy_password() -> str:
    env_file = __import__("pathlib").Path(__file__).resolve().parents[3] / "deploy/macos/vs-onto01/.env"
    for line in env_file.read_text().splitlines():
        if line.startswith("COA_DEPLOY_PASSWORD="):
            return line.split("=", 1)[1]
    raise RuntimeError(f"missing COA_DEPLOY_PASSWORD in {env_file}")


# ----------------------------------------------------------------------
# Part A — registry semantics


@pytest.fixture()
def registry(tmp_path) -> SlotRegistry:
    registry = SlotRegistry(tmp_path)
    registry.register_slot("a", SLOT_A_URL, "coa")
    registry.register_slot("b", SLOT_B_URL, "coa")
    return registry


def _statuses(registry: SlotRegistry) -> dict[str, str]:
    return {slot.alias: slot.status for slot in registry.slots()}


def test_allocate_prefers_other_instance_and_marks_occupied(registry: SlotRegistry) -> None:
    allocation = registry.allocate("ns-sales", "job-1")
    assert allocation.instance_url in {SLOT_A_URL, SLOT_B_URL}
    assert allocation.holder == "job-1"
    statuses = _statuses(registry)
    assert statuses[allocation.alias] == STATUS_OCCUPIED
    assert sum(1 for status in statuses.values() if status == STATUS_FREE) == 1


def test_two_domains_do_not_share_a_slot(registry: SlotRegistry) -> None:
    first = registry.allocate("ns-sales", "job-1")
    second = registry.allocate("ns-orders", "job-2")
    assert first.instance_url != second.instance_url  # 不同别名/实例各自占用
    assert first.alias != second.alias
    assert _statuses(registry) == {"a": STATUS_OCCUPIED, "b": STATUS_OCCUPIED}
    with pytest.raises(SlotError) as exc:  # 跨域不得占用他域在用槽
        registry.allocate("ns-third", "job-3")
    assert exc.value.kind == "exhausted"


def test_concurrent_allocation_is_mutually_exclusive(tmp_path) -> None:
    import threading

    # 单空槽竞争：两个执行者恰好一个赢得占用。
    solo = SlotRegistry(tmp_path)
    solo.register_slot("a", SLOT_A_URL, "coa")
    outcomes: list[str] = []
    errors: list[str] = []

    def claim(holder: str) -> None:
        try:
            outcomes.append(solo.allocate("ns-sales", holder).alias)
        except SlotError as error:
            errors.append(error.kind)

    threads = [threading.Thread(target=claim, args=(f"job-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(outcomes) == 1 and outcomes[0] == "a"
    assert errors == ["exhausted"]
    assert _statuses(solo) == {"a": STATUS_OCCUPIED}


def test_restart_persists_ownership_and_refuses(tmp_path) -> None:
    # 单槽注册表：占用后重启，未决归属不得静默分配或回收。
    registry = SlotRegistry(tmp_path)
    registry.register_slot("a", SLOT_A_URL, "coa")
    allocation = registry.allocate("ns-sales", "job-1")
    # 进程重启：同一状态目录上的新注册表实例。
    restarted = SlotRegistry(tmp_path)
    statuses = {slot.alias: slot.status for slot in restarted.slots()}
    assert statuses[allocation.alias] == STATUS_OCCUPIED  # 占用不因重启解除
    with pytest.raises(SlotError) as exc:  # 未决归属不得静默分配
        restarted.allocate("ns-sales", "job-2")
    assert exc.value.kind == "exhausted"
    with pytest.raises(SlotError) as exc:  # 无排空确认的回收被拒绝
        restarted.reclaim(allocation.instance_url, allocation.dataset, operator="op", confirm_drained=False)
    assert exc.value.kind == "unconfirmed"
    restarted.reclaim(allocation.instance_url, allocation.dataset, operator="op", confirm_drained=True)
    assert {slot.alias: slot.status for slot in restarted.slots()}[allocation.alias] == STATUS_FREE


def test_mark_serving_retains_old_slot_and_serving_is_protected(registry: SlotRegistry) -> None:
    old = registry.allocate("ns-sales", "job-1")
    registry.mark_serving(old.instance_url, old.dataset, "ns-sales")
    assert registry.serving_slot("ns-sales") is not None
    # 第二次部署：拿到另一个槽，切换后旧槽保留给在途请求。
    new = registry.allocate("ns-sales", "job-2")
    registry.mark_serving(new.instance_url, new.dataset, "ns-sales")
    statuses = _statuses(registry)
    assert statuses[new.alias] == STATUS_SERVING
    assert statuses[old.alias] == STATUS_RETAINED  # 旧槽不得仅凭指针变化回收
    with pytest.raises(SlotError) as exc:
        registry.reclaim(new.instance_url, new.dataset, operator="op", confirm_drained=True)
    assert exc.value.kind == "serving"  # 在役槽不可回收
    registry.reclaim(old.instance_url, old.dataset, operator="op", confirm_drained=True)
    assert _statuses(registry)[old.alias] == STATUS_FREE


def test_mark_failed_makes_dirty_and_unallocatable(tmp_path) -> None:
    registry = SlotRegistry(tmp_path)
    registry.register_slot("a", SLOT_A_URL, "coa")
    allocation = registry.allocate("ns-sales", "job-1")
    registry.mark_failed(allocation.instance_url, allocation.dataset)
    assert _statuses(registry)[allocation.alias] == "dirty"
    restarted = SlotRegistry(tmp_path)
    with pytest.raises(SlotError):
        restarted.allocate("ns-sales", "job-2")
    restarted.reclaim(allocation.instance_url, allocation.dataset, operator="op", confirm_drained=True)
    assert _statuses(restarted)[allocation.alias] == STATUS_FREE


def test_exhaustion_refuses_before_any_write(registry: SlotRegistry, tmp_path) -> None:
    first = registry.allocate("ns-sales", "job-1")
    second = registry.allocate("ns-orders", "job-2")
    before = {slot.alias: (slot.status, slot.holder) for slot in registry.slots()}
    with pytest.raises(SlotError) as exc:
        registry.allocate("ns-third", "job-3")
    assert exc.value.kind == "exhausted"
    after = {slot.alias: (slot.status, slot.holder) for slot in registry.slots()}
    assert before == after  # 写前拒绝：任何状态都未改变
    assert first.holder == "job-1" and second.holder == "job-2"


# ----------------------------------------------------------------------
# Part B — real Fuseki verification


def _fuseki_up(url: str) -> bool:
    try:
        response = httpx.get(f"{url}/$/ping", timeout=3, trust_env=False)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="module")
def candidate_slot(tmp_path_factory: pytest.TempPathFactory):
    """Slot A switched to the deploy (write) config for the whole module."""
    if not (_fuseki_up(SLOT_A_URL) and _fuseki_up(SLOT_B_URL)):
        pytest.skip("vs-onto01 Fuseki slots not running; run ./scripts/vs-onto01-slots.sh up")
    import subprocess

    root = __import__("pathlib").Path(__file__).resolve().parents[3]
    subprocess.run([str(root / "scripts/vs-onto01-slots.sh"), "deploy", "a"], check=True, capture_output=True)
    import time

    time.sleep(6)
    endpoint = SlotEndpoint(base_url=SLOT_A_URL, username=DEPLOY_USER, password=_deploy_password())
    yield endpoint
    _clear_slot(endpoint)
    subprocess.run([str(root / "scripts/vs-onto01-slots.sh"), "seal", "a"], check=True, capture_output=True)


def _clear_slot(endpoint: SlotEndpoint) -> None:
    """Delete every named graph and the default graph (deploy identity)."""
    with httpx.Client(auth=(endpoint.username, endpoint.password), timeout=10, trust_env=False) as client:
        response = client.post(
            endpoint.url("query"),
            data={"query": "SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"},
        )
        for row in response.json().get("results", {}).get("bindings", []):
            graph = row["g"]["value"]
            client.delete(endpoint.url("data"), params={"graph": graph})
        client.delete(endpoint.url("data"), params={"default": ""})  # GSP 默认图删除必须 ?default


@pytest.fixture(scope="module")
def fuseki_env(storage_env: None, tmp_path_factory: pytest.TempPathFactory, candidate_slot) -> Env:
    tmp_path = tmp_path_factory.mktemp("fuseki-release")
    import boto3
    from coa_local_control_plane.ontology_storage import OntologyStorage

    storage = OntologyStorage(bucket="ontology-uploads-local")
    storage._s3 = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:18333",
        region_name="us-east-1",
        aws_access_key_id="onto01-admin",
        aws_secret_access_key="onto01-admin-secret",
    )
    env = Env(storage, tmp_path)
    ns = env.new_namespace(tmp_path)
    env.register_ontology(ns, "customer-model", CUSTOMER_TTL)
    env.register_ontology(ns, "order-model", ORDER_TTL)
    env.make_revision(ns, "customer-model")
    env.make_revision(ns, "order-model")
    env.ns = ns
    env.release = env.publish(ns, ["customer-model:v1", "order-model:v1"])
    return env


def _deployer(env: Env) -> tuple[ReleaseDeployer, LocalControl]:
    control = LocalControl(env.state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
    return ReleaseDeployer(control, LocalArtifacts(env.state_dir)), control


def _candidate(endpoint: SlotEndpoint, env: Env):
    return build_jena_adapter(endpoint, env.domain_of(env.ns))


def test_load_and_verify_passes_with_equivalent_serialization(fuseki_env: Env, candidate_slot) -> None:
    deployer, control = _deployer(fuseki_env)
    candidate = _candidate(candidate_slot, fuseki_env)
    loaded = deployer.load_release(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert len(loaded) == 2
    report = deployer.verify_candidate(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert report.passed, report.failures  # 读回序列化不同也按同构通过
    _clear_slot(candidate_slot)


def test_default_graph_triple_fails_verification(fuseki_env: Env, candidate_slot) -> None:
    deployer, _ = _deployer(fuseki_env)
    candidate = _candidate(candidate_slot, fuseki_env)
    deployer.load_release(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    with httpx.Client(auth=(candidate_slot.username, candidate_slot.password), timeout=10, trust_env=False) as client:
        client.put(  # 默认图写入一条三元组
            candidate_slot.url("data"),
            content="<http://example.com/x> <http://example.com/y> <http://example.com/z> .",
            headers={"Content-Type": "text/turtle"},
        )
    report = deployer.verify_candidate(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert not report.passed and not report.default_graph_empty
    _clear_slot(candidate_slot)


def test_missing_graph_fails_verification(fuseki_env: Env, candidate_slot) -> None:
    deployer, _ = _deployer(fuseki_env)
    candidate = _candidate(candidate_slot, fuseki_env)
    # 只装一份图：manifest 两份，核验必须发现缺失。
    from coa_local_control_plane.ontology_storage import OntologyStorage  # noqa: F401

    turtle = fuseki_env.revisions._artifacts.read_revision_file(
        fuseki_env.domain_of(fuseki_env.ns), "customer-model", "v1", "ontology.ttl"
    )
    candidate.load_turtle("customer-model", turtle)
    report = deployer.verify_candidate(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert any("missing from the candidate slot" in failure for failure in report.failures)
    _clear_slot(candidate_slot)


def test_extra_graph_fails_verification(fuseki_env: Env, candidate_slot) -> None:
    deployer, _ = _deployer(fuseki_env)
    candidate = _candidate(candidate_slot, fuseki_env)
    deployer.load_release(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    with httpx.Client(auth=(candidate_slot.username, candidate_slot.password), timeout=10, trust_env=False) as client:
        client.put(
            candidate_slot.url("data"),
            params={"graph": "https://coa.local/ghost-domain/ghost-onto"},
            content="<http://example.com/s> <http://example.com/p> <http://example.com/o> .",
            headers={"Content-Type": "text/turtle"},
        )
    report = deployer.verify_candidate(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert any("present on the candidate but not in the manifest" in failure for failure in report.failures)
    _clear_slot(candidate_slot)


def test_non_isomorphic_read_back_fails_verification(fuseki_env: Env, candidate_slot) -> None:
    deployer, _ = _deployer(fuseki_env)
    candidate = _candidate(candidate_slot, fuseki_env)
    deployer.load_release(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    # 直接改写一份图（去掉一条三元组）：读回与快照不同构。
    with httpx.Client(auth=(candidate_slot.username, candidate_slot.password), timeout=10, trust_env=False) as client:
        client.put(
            candidate_slot.url("data"),
            params={"graph": "https://coa.local/" + fuseki_env.domain_of(fuseki_env.ns) + "/customer-model"},
            content="@prefix ex: <http://example.com/> .\nex:Customer a <http://www.w3.org/2002/07/owl#Class> .\n",
            headers={"Content-Type": "text/turtle"},
        )
    report = deployer.verify_candidate(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], candidate)
    assert any("does not read back isomorphic" in failure for failure in report.failures)
    _clear_slot(candidate_slot)


def test_retired_release_refused_before_any_write(fuseki_env: Env, candidate_slot) -> None:
    deployer, control = _deployer(fuseki_env)
    control.retire_release(fuseki_env.domain_of(fuseki_env.ns), fuseki_env.release["releaseId"], operator=OPERATOR)
    candidate = _candidate(candidate_slot, fuseki_env)
    graphs_before = sorted(candidate.named_graphs())
    from coa_ontology.local.deploy import DeploymentRefusedError

    with pytest.raises(DeploymentRefusedError):
        deployer.deploy(
            fuseki_env.domain_of(fuseki_env.ns),
            fuseki_env.release["releaseId"],
            candidate,
            operator=OPERATOR,
            dataset="coa",
            read_endpoint=f"{candidate_slot.base_url}/coa/query",
            expected_seq=0,
        )
    assert sorted(candidate.named_graphs()) == graphs_before  # 拒绝发生在任何写入之前
