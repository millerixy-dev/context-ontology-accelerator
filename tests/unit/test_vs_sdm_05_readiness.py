# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 1.2 — activation readiness of the SQL serve.

04A 核验候选经信任绑定、原生 federation 分支与指纹发布成为活动部署；verify 在
每次读取与交付前重推当前状态。覆盖仅有元数据凭据、清单缺失、半完成激活、
同版本 checksum 或字段类型漂移、重扫、版本切换、撤销和清理失败，以及无匹配
就绪记录时零业务读取（VS-SDM-014：零 SQL 提交、零模型行集读取）——协调器只触
信任状态，从不读业务数据。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harness puts deploy/shared/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    ACTIVE_RELEASE,
    ARN,
    CODE,
    DATABASE,
    NS,
    QUERY_REF,
    SRC,
    TrustState,
    activated,
    build_candidate,
    fixture_server,
)

from sdm_connector.binding_manifest import BindingManifest
from sdm_connector.readiness import (
    READY_FLAG_FIELD,
    ActivationCoordinator,
    ReadinessUnavailable,
)

pytestmark = pytest.mark.unit


def coordinator(trust: TrustState, **overrides: Any) -> ActivationCoordinator:
    """A coordinator over the trust state's real stores, with per-test seams."""
    parts: dict[str, Any] = {
        "registry": trust.registry,
        "version_manifest": trust.versions,
        "binding_manifest": trust.bindings,
        "readiness_store": trust.records,
        "sources_reader": trust._sources_reader,
        "federation_runner": trust._federation_runner,
        "queryable_writer": trust._cleanup_writer,
    }
    parts.update(overrides)
    return ActivationCoordinator(**parts)


def partial_candidate_manifest(tmp_path: Path, trust: TrustState, missing: str) -> BindingManifest:
    """A binding-manifest file written by an older process, one field short."""
    candidate = build_candidate(trust.entry)
    candidate.pop(missing)
    path = tmp_path / "binding-manifest-partial.json"
    path.write_text(json.dumps({"entries": {f"{NS}/{SRC}/{CODE}": candidate}}), encoding="utf-8")
    return BindingManifest(path)


def rescan(trust: TrustState, **changes: Any) -> dict[str, Any]:
    """A scanner re-records the model contract; store-managed keys are not carried."""
    entry = {
        key: value for key, value in trust.entry.items() if key not in ("manifestKey", "recordedAt", "contractDigest")
    }
    entry.update(changes)
    return trust.versions.record(entry)


class TestActivationChain:
    """04A 候选经绑定、federation 分支与指纹发布，回读活动部署。"""

    async def test_activation_publishes_and_reads_back_the_active_deployment(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        record = activated(trust)
        assert record["bindingArn"] == ARN
        assert record["database"] == DATABASE
        assert record["queryCredentialRef"] == QUERY_REF
        assert record["publishedVersion"] == "v3"
        fingerprint = record["fingerprint"]
        assert fingerprint["release"] == ACTIVE_RELEASE
        assert fingerprint["queryable"] is True
        assert fingerprint["discoveryDigest"] == trust.entry["contractDigest"]
        assert fingerprint["approvedColumns"] == sorted(fingerprint["approvedColumns"])
        # 回读：verify 重推当前状态，命中同一条记录
        assert trust.coordinator.verify(NS, SRC, CODE) == record
        server.close()

    async def test_activation_reruns_the_native_federation_branch_after_binding_passes(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        # 分支在绑定解析之后运行，携带源行上的 datasourceId；活动标志随后回读
        assert trust.federation_calls == [(NS, SRC, SRC)]
        assert trust.source_row[READY_FLAG_FIELD] is True
        server.close()

    async def test_activation_verifies_the_version_manifest(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        record = activated(trust)
        assert trust.versions.entry(NS, SRC, CODE)["contractDigest"] == record["fingerprint"]["contractDigest"]
        server.close()


class TestActivationRefusals:
    """激活链每一步失败都以稳定原因拒绝，且零业务读取。"""

    async def test_metadata_only_credential_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint, query_ref=None)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.activate(NS, SRC, CODE)
        assert error.value.reason == "query-credential-missing"
        assert trust.records.get(NS, SRC, CODE) is None
        assert trust.federation_calls == []
        assert server.sql_service.requests == [] and server.business_requests() == []
        server.close()

    async def test_missing_version_manifest_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.activate(NS, SRC, "S99999X")
        assert error.value.reason == "version-manifest-missing"
        assert trust.records.get(NS, SRC, "S99999X") is None
        assert trust.federation_calls == []
        server.close()

    async def test_missing_binding_manifest_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        empty = BindingManifest(tmp_path / "binding-manifest-empty.json")
        with pytest.raises(ReadinessUnavailable) as error:
            coordinator(trust, binding_manifest=empty).activate(NS, SRC, CODE)
        assert error.value.reason == "binding-manifest-missing"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_candidate_from_an_older_process_is_refused(self, tmp_path) -> None:
        """半完成激活：旧版进程留下的候选缺一个核验字段，激活拒绝并点名。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        partial = partial_candidate_manifest(tmp_path, trust, "approvedColumns")
        with pytest.raises(ReadinessUnavailable) as error:
            coordinator(trust, binding_manifest=partial).activate(NS, SRC, CODE)
        assert error.value.reason == "activation-incomplete"
        assert "approvedColumns" in error.value.message
        assert trust.records.get(NS, SRC, CODE) is None
        assert trust.federation_calls == []
        server.close()

    async def test_federation_branch_without_the_flag_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        trust.federation_result = {}
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.activate(NS, SRC, CODE)
        assert error.value.reason == "queryable-not-set"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_unhealthy_executor_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        gate = coordinator(trust, health_reader=lambda: {"ok": False, "reason": "capability-cold"})
        with pytest.raises(ReadinessUnavailable) as error:
            gate.activate(NS, SRC, CODE)
        assert error.value.reason == "executor-unhealthy"
        # 健康探测通过后照常发布
        ok = coordinator(trust, health_reader=lambda: {"ok": True})
        assert ok.activate(NS, SRC, CODE)["fingerprint"]["release"] == ACTIVE_RELEASE
        server.close()

    async def test_stale_discovery_citation_refuses_activation(self, tmp_path) -> None:
        """重扫改写清单后，旧审核引用在激活时即被拒绝。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        rescan(trust, checksum="sha256:" + "9" * 64)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.activate(NS, SRC, CODE)
        assert error.value.reason == "approval-reference-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        assert trust.federation_calls == []
        server.close()

    async def test_version_switch_refuses_activation(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        rescan(trust, publishedVersion="v4")
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.activate(NS, SRC, CODE)
        assert error.value.reason == "version-mismatch"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()


class TestDrift:
    """发布后的任何漂移在读取前拒绝，且记录先撤——即使持久化失败。"""

    async def test_same_version_checksum_drift_withdraws_the_record(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        rescanned = rescan(trust, checksum="sha256:" + "9" * 64)
        assert rescanned["contractDigest"] != trust.entry["contractDigest"]
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "state-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "not-activated"
        server.close()

    async def test_field_type_drift_withdraws_the_record(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        columns = [dict(column) for column in trust.entry["columns"]]
        columns[0]["dataType"] = "string"
        rescan(trust, columns=columns)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "state-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_rescan_rewrites_the_manifest_and_the_record_drifts(self, tmp_path) -> None:
        """内容相同的一次重扫也改写 recordedAt，指纹随之失效。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        rescan(trust)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "state-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_version_switch_after_activation_withdraws_the_record(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        rescan(trust, publishedVersion="v4")
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "version-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_queryable_revoked_by_the_source_row_drifts(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        trust.source_row[READY_FLAG_FIELD] = False
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "queryable-revoked"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()

    async def test_missing_candidate_after_activation_drifts(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        trust.bindings.candidate = lambda *args: None
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "state-drift:binding-manifest-missing"
        server.close()

    async def test_verify_refuses_even_when_the_withdrawal_cannot_persist(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        rescan(trust, checksum="sha256:" + "8" * 64)

        def refuse_remove(*args: object) -> bool:
            raise ReadinessUnavailable("readiness-store-unwritable", "cannot persist the withdrawal")

        trust.records.remove = refuse_remove
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        # 指纹已不一致：即使撤除无法持久化，verify 仍失败关闭
        assert error.value.reason == "readiness-store-unwritable"
        assert trust.records.get(NS, SRC, CODE) is not None  # 旧记录还在，但已不可信
        # 持久化恢复后，重试的 verify 仍拒绝，并完成撤除
        del trust.records.remove
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "state-drift"
        assert trust.records.get(NS, SRC, CODE) is None
        server.close()


class TestWithdrawal:
    """撤销先撤记录再尽力清理；清理失败不留就绪记录。"""

    async def test_withdrawal_removes_the_record_and_clears_the_flag(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        assert trust.coordinator.withdraw(NS, SRC, CODE) is True
        assert trust.records.get(NS, SRC, CODE) is None
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "not-activated"
        assert trust.cleanup_calls == [(NS, SRC)]
        assert trust.source_row[READY_FLAG_FIELD] is False
        assert trust.coordinator.withdraw(NS, SRC, CODE) is False
        server.close()

    async def test_cleanup_failure_still_withdraws_the_record(self, tmp_path, caplog) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        trust.cleanup_raises = RuntimeError("cleanup endpoint down")
        assert trust.coordinator.withdraw(NS, SRC, CODE) is True
        assert trust.records.get(NS, SRC, CODE) is None
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "not-activated"
        assert any(record.message == "sdm_readiness_cleanup_failed" for record in caplog.records)
        server.close()


class TestNoBusinessReads:
    """无匹配就绪记录时零业务读取；federation 分支只在激活链内运行。"""

    async def test_no_matching_readiness_record_means_zero_business_reads(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "not-activated"
        assert trust.federation_calls == []
        assert server.sql_service.requests == [] and server.business_requests() == []
        server.close()

    async def test_a_queryable_flag_alone_never_publishes_readiness(self, tmp_path) -> None:
        """半完成激活：分支已置 queryable 但记录未发布——标志不授权。"""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        trust._federation_runner(NS, SRC, SRC)
        assert trust.source_row[READY_FLAG_FIELD] is True
        with pytest.raises(ReadinessUnavailable) as error:
            trust.coordinator.verify(NS, SRC, CODE)
        assert error.value.reason == "not-activated"
        assert server.sql_service.requests == [] and server.business_requests() == []
        server.close()
