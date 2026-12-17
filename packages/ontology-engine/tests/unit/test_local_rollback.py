# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for rollback, retirement, isolated rebuild, cache invalidation and bindings.

Covers task 2.5 of openspec/changes/vs01-neo4j-model-discovery: a deployment
that is interrupted leaves the previous version serving, a retired release can
no longer be rolled back to, a rebuild needs an empty isolated slot, a version
conflict preserves the current pointer, a binding verified against a superseded
deployment stops being usable, and a cached discovery result never outlives the
deployment it was computed under.

Everything runs offline against an in-memory fake slot and a temporary state
directory: no container, network or credential is involved.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local import (
    CONTROL_DB_NAME,
    FIXTURE_ALT_DOMAIN_KEY,
    FIXTURE_ALT_NAMESPACE_UUID,
    FIXTURE_DOMAIN_KEY,
    FIXTURE_NAMESPACE_UUID,
    BindingVersionMismatchError,
    ControlConflictError,
    LocalArtifacts,
    LocalControl,
    UnauthorizedOperatorError,
    UnknownBindingError,
    UnknownReleaseError,
    initialize_state,
)
from coa_ontology.local.artifacts import GraphEntry
from coa_ontology.local.cache import DeploymentScopedCache
from coa_ontology.local.control import ReleaseGraphRecord
from coa_ontology.local.deploy import (
    DeploymentConflictError,
    DeploymentRefusedError,
    DeploymentVerificationError,
    ReleaseDeployer,
)
from coa_ontology.local.graphs import graph_iri_for
from coa_ontology.local.jena import SlotEndpoint, SlotSealedError, build_jena_adapter

from .vs01_fixtures import (
    CUSTOMER_V1,
    ONTOLOGY_IDS,
    PRODUCT_V1,
    RELEASE_A_REVISIONS,
    RELEASE_B_REVISIONS,
    SALES_V1,
    SALES_V2,
    SUPPLIER_V1,
)

OPERATOR = "vs01-local"
ADMINS = frozenset({OPERATOR})
DOMAIN = FIXTURE_DOMAIN_KEY
ONTOLOGIES = ONTOLOGY_IDS


class FakeSlot:
    """An in-memory slot that keeps named graphs and an empty default graph."""

    def __init__(self) -> None:
        self.graphs: dict[str, str] = {}
        self.default_triples: list[tuple[str, str, str]] = []

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        self.graphs[graph_iri] = turtle

    def get_graph(self, url: str, graph_iri: str) -> str | None:
        return self.graphs.get(graph_iri)

    def select(self, url: str, query: str) -> list[dict[str, str]]:
        return [{"g": iri} for iri in sorted(self.graphs)]

    def ask(self, url: str, query: str) -> bool:
        return bool(self.default_triples)


class FailingSlot(FakeSlot):
    """A slot whose write fails after *fail_after* successful writes.

    This is what an interrupted deployment looks like from the deployer's side:
    the transport raises part-way through loading the manifest.
    """

    def __init__(self, *, fail_after: int) -> None:
        super().__init__()
        self._fail_after = fail_after
        self.writes = 0

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        if self.writes >= self._fail_after:
            raise ConnectionError("slot became unreachable mid-load")
        self.writes += 1
        super().put_graph(url, graph_iri, turtle)


class DroppingSlot(FakeSlot):
    """A slot that silently loses one graph during loading, as a faulty write would.

    The deployer reloads the manifest itself, so a graph deleted after loading
    would simply come back; the fault has to happen during the load.
    """

    def __init__(self, *, drop: str) -> None:
        super().__init__()
        self._drop = drop

    def put_graph(self, url: str, graph_iri: str, turtle: str) -> None:
        if graph_iri == self._drop:
            return
        super().put_graph(url, graph_iri, turtle)


@pytest.fixture
def state(tmp_path):
    """A state directory with the four sample ontologies registered."""
    state_dir = tmp_path / "state"
    initialize_state(state_dir, FIXTURE_NAMESPACE_UUID, DOMAIN, operator=OPERATOR)
    artifacts = LocalArtifacts(state_dir)
    control = LocalControl(state_dir / CONTROL_DB_NAME, admin_operators=ADMINS)
    for ontology_id in ONTOLOGIES:
        control.register_ontology(DOMAIN, ontology_id, graph_iri_for(DOMAIN, ontology_id), operator=OPERATOR)
    yield state_dir, artifacts, control
    control.close()


def entries(revisions: dict[str, str]) -> list[ReleaseGraphRecord]:
    return [
        ReleaseGraphRecord(
            domain_key=DOMAIN,
            release="",
            ontology_id=ontology_id,
            graph_iri=graph_iri_for(DOMAIN, ontology_id),
            revision=revisions[ontology_id],
        )
        for ontology_id in ONTOLOGIES
    ]


def _entry(record: ReleaseGraphRecord) -> GraphEntry:
    return GraphEntry(ontology_id=record.ontology_id, graph_iri=record.graph_iri, revision=record.revision)


def _digest(artifacts: LocalArtifacts, release: str) -> str:
    digest = artifacts.manifest_sha256(DOMAIN, release)
    assert digest is not None
    return digest


def seed_release_a(artifacts: LocalArtifacts, control: LocalControl) -> None:
    sources = {"customer": CUSTOMER_V1, "sales": SALES_V1, "product": PRODUCT_V1, "supplier": SUPPLIER_V1}
    for ontology_id, turtle in sources.items():
        artifacts.save_revision(DOMAIN, ontology_id, "v1", {"ontology.ttl": turtle})
    artifacts.write_release(DOMAIN, "A", [_entry(e) for e in entries(RELEASE_A_REVISIONS)])
    control.register_release(
        DOMAIN, "A", _digest(artifacts, "A"), operator=OPERATOR, graphs=entries(RELEASE_A_REVISIONS)
    )


def seed_release_b(artifacts: LocalArtifacts, control: LocalControl) -> None:
    artifacts.save_revision(DOMAIN, "sales", "v2", {"ontology.ttl": SALES_V2})
    artifacts.write_release(DOMAIN, "B", [_entry(e) for e in entries(RELEASE_B_REVISIONS)])
    control.register_release(
        DOMAIN, "B", _digest(artifacts, "B"), operator=OPERATOR, graphs=entries(RELEASE_B_REVISIONS)
    )


def adapter_for(slot: FakeSlot):
    return build_jena_adapter(SlotEndpoint(base_url="http://127.0.0.1:3032"), DOMAIN, transport=slot)


def deploy_a(deployer: ReleaseDeployer, slot: FakeSlot, *, dataset: str = "tdb-a"):
    return deployer.deploy(
        DOMAIN,
        "A",
        adapter_for(slot),
        operator=OPERATOR,
        dataset=dataset,
        read_endpoint=f"http://127.0.0.1:3031/{dataset}/query",
        expected_seq=0,
    )


def deploy_b(deployer: ReleaseDeployer, slot: FakeSlot, *, dataset: str = "tdb-b", expected_seq: int = 1):
    return deployer.deploy(
        DOMAIN,
        "B",
        adapter_for(slot),
        operator=OPERATOR,
        dataset=dataset,
        read_endpoint=f"http://127.0.0.1:3032/{dataset}/query",
        expected_seq=expected_seq,
    )


# ── an interrupted deployment keeps the previous version ─────────────────────


def test_an_interrupted_load_leaves_the_previous_deployment_in_place(state):
    """Spec: 候选写入成功但验证或切换失败 → 保留当时有效的部署."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())

    before = control.active(DOMAIN)
    slot = FailingSlot(fail_after=2)

    with pytest.raises(ConnectionError):
        deploy_b(deployer, slot, expected_seq=before.update_seq)

    after = control.active(DOMAIN)
    assert after == before
    assert after.active_release == "A"
    assert len(control.deployment_history(DOMAIN)) == 1


def test_an_interrupted_deployment_never_seals_the_candidate(state):
    """A slot that failed mid-load stays writable, so it can be discarded and retried."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FailingSlot(fail_after=1)
    candidate = adapter_for(slot)

    with pytest.raises(ConnectionError):
        ReleaseDeployer(control, artifacts).deploy(
            DOMAIN,
            "A",
            candidate,
            operator=OPERATOR,
            dataset="tdb-a",
            read_endpoint="x",
            expected_seq=0,
        )

    assert candidate.sealed is False


def test_a_verified_candidate_is_sealed_before_the_pointer_moves(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    slot = FakeSlot()
    candidate = adapter_for(slot)

    ReleaseDeployer(control, artifacts).deploy(
        DOMAIN, "A", candidate, operator=OPERATOR, dataset="tdb-a", read_endpoint="x", expected_seq=0
    )

    assert candidate.sealed is True
    # A sealed slot accepts no further write, so nothing can change it after verification.
    with pytest.raises(SlotSealedError):
        candidate.load_turtle("sales", SALES_V2)


# ── rollback restores the whole earlier release ──────────────────────────────


def test_rollback_to_a_restores_every_graph_of_a(state):
    """Spec: 回滚与已停用版本 → 完整恢复 A 的图名集合和各图修订."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    slot = FakeSlot()
    result = deployer.rollback(
        DOMAIN,
        "A",
        adapter_for(slot),
        operator=OPERATOR,
        dataset="tdb-rollback",
        read_endpoint="http://127.0.0.1:3032/rollback/query",
        expected_seq=2,
    )

    assert result.release == "A"
    assert result.update_seq == 3
    assert control.active(DOMAIN).active_release == "A"
    # The whole release is back: B's sales v2 content is gone.
    assert slot.graphs[graph_iri_for(DOMAIN, "sales")] == SALES_V1
    assert set(slot.graphs) == {graph_iri_for(DOMAIN, oid) for oid in ONTOLOGIES}


def test_rollback_records_its_own_deployment_entry(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    deployer.rollback(
        DOMAIN,
        "A",
        adapter_for(FakeSlot()),
        operator=OPERATOR,
        dataset="tdb-rollback",
        read_endpoint="x",
        expected_seq=2,
    )

    assert [h.release for h in control.deployment_history(DOMAIN)] == ["A", "B", "A"]
    assert control.current_deployment(DOMAIN).dataset == "tdb-rollback"


def test_rollback_may_not_reuse_the_serving_slot(state):
    """Design step 6: 原槽位在请求结束前不得复用."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot(), dataset="tdb-a")
    deploy_b(deployer, FakeSlot(), dataset="tdb-b")

    slot = FakeSlot()
    with pytest.raises(DeploymentRefusedError):
        deployer.rollback(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-b",
            read_endpoint="x",
            expected_seq=2,
        )

    assert slot.graphs == {}
    assert control.active(DOMAIN).active_release == "B"


def test_rollback_to_an_unregistered_release_is_refused(state):
    """Spec: 业务域不匹配 → 拒绝该次回滚并保持现行有效指向."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    slot = FakeSlot()

    with pytest.raises(UnknownReleaseError):
        deployer.rollback(
            DOMAIN,
            "B",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=1,
        )

    assert slot.graphs == {}
    assert control.active(DOMAIN).active_release == "A"


def test_rollback_across_domains_is_refused(state):
    """A release registered in another domain can never be rolled back into this one."""
    state_dir, artifacts, control = state
    seed_release_a(artifacts, control)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator=OPERATOR)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())

    with pytest.raises(UnknownReleaseError):
        deployer.rollback(
            DOMAIN,
            FIXTURE_ALT_DOMAIN_KEY,
            adapter_for(FakeSlot()),
            operator=OPERATOR,
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=1,
        )

    assert control.active(DOMAIN).active_release == "A"


def test_rollback_to_a_retired_release_is_refused(state):
    """Spec: 若 A 已停用…则拒绝该次回滚并保持现行有效指向."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    control.retire_release(DOMAIN, "A", operator=OPERATOR)
    slot = FakeSlot()

    with pytest.raises(DeploymentRefusedError):
        deployer.rollback(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=2,
        )

    assert slot.graphs == {}
    assert control.active(DOMAIN).active_release == "B"


def test_a_failed_rollback_verification_keeps_the_current_pointer(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    # The candidate silently loses one graph while the manifest is loaded.
    slot = DroppingSlot(drop=graph_iri_for(DOMAIN, "supplier"))

    with pytest.raises(DeploymentVerificationError):
        deployer.rollback(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=2,
        )

    assert control.active(DOMAIN).active_release == "B"
    assert len(control.deployment_history(DOMAIN)) == 2


def test_a_version_conflict_during_rollback_keeps_the_current_pointer(state):
    """Spec: 切换时预期旧版本与实际版本冲突 → 保留当时有效的部署."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    with pytest.raises(DeploymentConflictError):
        deployer.rollback(
            DOMAIN,
            "A",
            adapter_for(FakeSlot()),
            operator=OPERATOR,
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=1,  # stale: the pointer is already at 2
        )

    assert control.active(DOMAIN).active_release == "B"
    assert control.active(DOMAIN).update_seq == 2
    assert len(control.deployment_history(DOMAIN)) == 2


def test_an_unauthorized_operator_cannot_roll_back(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    slot = FakeSlot()

    with pytest.raises(UnauthorizedOperatorError):
        deployer.rollback(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator="intruder",
            dataset="tdb-rollback",
            read_endpoint="x",
            expected_seq=2,
        )

    assert slot.graphs == {}
    assert control.active(DOMAIN).active_release == "B"


# ── retirement ───────────────────────────────────────────────────────────────


def test_a_retired_release_cannot_be_deployed(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    control.retire_release(DOMAIN, "A", operator=OPERATOR)
    slot = FakeSlot()

    with pytest.raises(DeploymentRefusedError):
        ReleaseDeployer(control, artifacts).deploy(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-a",
            read_endpoint="x",
            expected_seq=0,
        )

    assert slot.graphs == {}
    assert control.active(DOMAIN).active_release is None


def test_retiring_keeps_the_registration_and_history(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    control.retire_release(DOMAIN, "A", operator=OPERATOR)

    assert control.is_retired(DOMAIN, "A") is True
    assert control.is_retired(DOMAIN, "B") is False
    # The registration, its digest and its graph entries stay readable.
    assert control.release_digest(DOMAIN, "A") == artifacts.manifest_sha256(DOMAIN, "A")
    assert len(control.release_graphs(DOMAIN, "A")) == 4


def test_retiring_is_idempotent(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)

    control.retire_release(DOMAIN, "A", operator=OPERATOR)
    control.retire_release(DOMAIN, "A", operator=OPERATOR)

    assert control.is_retired(DOMAIN, "A") is True


def test_the_serving_release_cannot_be_retired(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deploy_a(ReleaseDeployer(control, artifacts), FakeSlot())

    with pytest.raises(ControlConflictError):
        control.retire_release(DOMAIN, "A", operator=OPERATOR)

    assert control.is_retired(DOMAIN, "A") is False
    assert control.active(DOMAIN).active_release == "A"


def test_retiring_an_unregistered_release_is_refused(state):
    _, _, control = state

    with pytest.raises(UnknownReleaseError):
        control.retire_release(DOMAIN, "Z", operator=OPERATOR)


def test_an_unauthorized_operator_cannot_retire(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)

    with pytest.raises(UnauthorizedOperatorError):
        control.retire_release(DOMAIN, "A", operator="intruder")

    assert control.is_retired(DOMAIN, "A") is False


# ── isolated rebuild ─────────────────────────────────────────────────────────


def test_rebuild_restores_the_release_into_an_empty_slot(state):
    """Spec: 在线本体图不可用 → 从完整快照重建到隔离数据集并重新核验切换."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())

    slot = FakeSlot()
    result = deployer.rebuild(
        DOMAIN,
        "B",
        adapter_for(slot),
        operator=OPERATOR,
        dataset="tdb-rebuild",
        read_endpoint="http://127.0.0.1:3032/rebuild/query",
        expected_seq=2,
    )

    assert result.release == "B"
    assert control.active(DOMAIN).active_release == "B"
    assert control.active(DOMAIN).update_seq == 3
    assert set(slot.graphs) == {graph_iri_for(DOMAIN, oid) for oid in ONTOLOGIES}
    assert slot.graphs[graph_iri_for(DOMAIN, "sales")] == SALES_V2


def test_rebuild_refuses_a_slot_that_still_holds_content(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())

    slot = FakeSlot()
    slot.graphs["https://coa.local/retail/leftover"] = CUSTOMER_V1

    with pytest.raises(DeploymentRefusedError):
        deployer.rebuild(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-rebuild",
            read_endpoint="x",
            expected_seq=1,
        )

    assert control.active(DOMAIN).active_release == "A"
    assert control.active(DOMAIN).update_seq == 1


def test_rebuild_refuses_a_slot_with_a_non_empty_default_graph(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())

    slot = FakeSlot()
    slot.default_triples.append(("s", "p", "o"))

    with pytest.raises(DeploymentRefusedError):
        deployer.rebuild(
            DOMAIN,
            "A",
            adapter_for(slot),
            operator=OPERATOR,
            dataset="tdb-rebuild",
            read_endpoint="x",
            expected_seq=1,
        )

    assert control.active(DOMAIN).update_seq == 1


def test_rebuild_may_not_target_the_serving_dataset(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot(), dataset="tdb-a")

    with pytest.raises(DeploymentRefusedError):
        deployer.rebuild(
            DOMAIN,
            "A",
            adapter_for(FakeSlot()),
            operator=OPERATOR,
            dataset="tdb-a",
            read_endpoint="x",
            expected_seq=1,
        )

    assert control.active(DOMAIN).update_seq == 1


def test_rebuild_refuses_a_retired_release(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    control.retire_release(DOMAIN, "A", operator=OPERATOR)

    with pytest.raises(DeploymentRefusedError):
        deployer.rebuild(
            DOMAIN,
            "A",
            adapter_for(FakeSlot()),
            operator=OPERATOR,
            dataset="tdb-rebuild",
            read_endpoint="x",
            expected_seq=2,
        )

    assert control.active(DOMAIN).active_release == "B"


# ── bindings stop matching a superseded deployment ───────────────────────────


def test_a_binding_matches_the_deployment_it_was_verified_against(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deploy_a(ReleaseDeployer(control, artifacts), FakeSlot())

    control.record_binding(DOMAIN, "neo4j-s2", "A", 1, operator=OPERATOR)
    binding = control.resolve_binding(DOMAIN, "neo4j-s2")

    assert binding.release == "A"
    assert binding.update_seq == 1


def test_a_new_deployment_invalidates_a_binding_of_the_old_one(state):
    """Spec: 仅与 A 匹配的 Neo4j 绑定停止可用，B 的本体发现不受影响."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    control.record_binding(DOMAIN, "neo4j-s2", "A", 1, operator=OPERATOR)

    deploy_b(deployer, FakeSlot())

    with pytest.raises(BindingVersionMismatchError):
        control.resolve_binding(DOMAIN, "neo4j-s2")
    # The ontology deployment itself is unaffected.
    assert control.active(DOMAIN).active_release == "B"


def test_a_rollback_invalidates_the_binding_of_the_rolled_back_release(state):
    """Spec: 回滚后依赖 B 的旧缓存与图绑定不可用."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    control.record_binding(DOMAIN, "neo4j-s2", "B", 2, operator=OPERATOR)

    deployer.rollback(
        DOMAIN,
        "A",
        adapter_for(FakeSlot()),
        operator=OPERATOR,
        dataset="tdb-rollback",
        read_endpoint="x",
        expected_seq=2,
    )

    with pytest.raises(BindingVersionMismatchError):
        control.resolve_binding(DOMAIN, "neo4j-s2")


def test_a_binding_of_another_domain_is_never_resolved(state):
    state_dir, artifacts, control = state
    seed_release_a(artifacts, control)
    deploy_a(ReleaseDeployer(control, artifacts), FakeSlot())
    control.record_binding(DOMAIN, "neo4j-s2", "A", 1, operator=OPERATOR)
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator=OPERATOR)

    with pytest.raises(UnknownBindingError):
        control.resolve_binding(FIXTURE_ALT_DOMAIN_KEY, "neo4j-s2")


def test_a_binding_cannot_be_recorded_against_an_unregistered_release(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)

    with pytest.raises(UnknownReleaseError):
        control.record_binding(DOMAIN, "neo4j-s2", "Z", 0, operator=OPERATOR)


def test_an_unauthorized_operator_cannot_record_a_binding(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)

    with pytest.raises(UnauthorizedOperatorError):
        control.record_binding(DOMAIN, "neo4j-s2", "A", 0, operator="intruder")

    assert control.bindings(DOMAIN) == []


def test_resolving_a_binding_without_a_deployment_is_refused(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    control.record_binding(DOMAIN, "neo4j-s2", "A", 0, operator=OPERATOR)

    with pytest.raises(BindingVersionMismatchError):
        control.resolve_binding(DOMAIN, "neo4j-s2")


# ── cache invalidation follows the deployment ────────────────────────────────


def test_a_cached_result_is_reused_within_the_same_deployment(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    deploy_a(ReleaseDeployer(control, artifacts), FakeSlot())
    cache = DeploymentScopedCache(control)

    cache.put(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}, ["ex:Order"])

    assert cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}) == ["ex:Order"]
    assert cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 20}) is None


def test_a_new_deployment_invalidates_the_previous_cache_entry(state):
    """Spec: 后续发现请求只看到 B，依赖 B 的旧缓存不可用."""
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    cache = DeploymentScopedCache(control)
    cache.put(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}, ["ex:Order"])

    deploy_b(deployer, FakeSlot())

    assert cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}) is None
    assert cache.invalidate_stale() == 1
    assert cache.size() == 0


def test_a_rollback_invalidates_the_cache_of_the_rolled_back_release(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    cache = DeploymentScopedCache(control)
    cache.put(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}, ["ex:Return"])

    deployer.rollback(
        DOMAIN,
        "A",
        adapter_for(FakeSlot()),
        operator=OPERATOR,
        dataset="tdb-rollback",
        read_endpoint="x",
        expected_seq=2,
    )

    assert cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}) is None


def test_an_entry_written_after_the_switch_is_reusable(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    seed_release_b(artifacts, control)
    deployer = ReleaseDeployer(control, artifacts)
    deploy_a(deployer, FakeSlot())
    deploy_b(deployer, FakeSlot())
    cache = DeploymentScopedCache(control)

    scope = cache.put(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}, ["ex:Return"])

    assert scope.release == "B"
    assert cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}) == ["ex:Return"]
    assert cache.invalidate_stale() == 0


def test_a_cache_read_without_a_deployment_is_refused(state):
    _, artifacts, control = state
    seed_release_a(artifacts, control)
    cache = DeploymentScopedCache(control)

    with pytest.raises(LookupError):
        cache.get(FIXTURE_NAMESPACE_UUID, {"maxResults": 10})


def test_an_unregistered_uuid_is_refused_by_the_cache(state):
    _, _, control = state
    cache = DeploymentScopedCache(control)

    with pytest.raises(Exception) as excinfo:
        cache.get("00000000-0000-4000-8000-000000000000", {"maxResults": 10})

    assert "No namespace registered" in str(excinfo.value)


def test_a_cross_domain_request_never_reads_another_domains_entry(state):
    state_dir, artifacts, control = state
    seed_release_a(artifacts, control)
    deploy_a(ReleaseDeployer(control, artifacts), FakeSlot())
    initialize_state(state_dir, FIXTURE_ALT_NAMESPACE_UUID, FIXTURE_ALT_DOMAIN_KEY, operator=OPERATOR)
    cache = DeploymentScopedCache(control)
    cache.put(FIXTURE_NAMESPACE_UUID, {"maxResults": 10}, ["ex:Order"])

    # The other domain has no deployment of its own, so it cannot be served at all.
    with pytest.raises(LookupError):
        cache.get(FIXTURE_ALT_NAMESPACE_UUID, {"maxResults": 10})
