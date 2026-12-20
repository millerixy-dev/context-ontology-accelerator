# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""F01–F07：撤权传播、故障注入与跨域隔离证据。

首次观测与稳定结果分开记录；任何失败只记证据，不伪造通过。
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from . import authz, runtime, watcher
from .backends import BackendSpec, _docker, wait_healthy
from .config import DOMAINS, RRM_TABLE, GrantSpec
from .evidence import EvidenceWriter
from .fixtures import build_grant_item
from .native import dao
from .tables import independent_client, query_all

SAMPLE_INTERVAL_MS = 100
TIMEOUT_MS = 5000
STABLE_SAMPLES = 2

BOB = GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", DOMAINS["R"])
BOB_DIRECT = GrantSpec("User", "bob", "data-steward", "Namespace", DOMAINS["R"])


def _rrm_dao() -> Any:
    return dao(os.environ.get("RRM_TABLE_NAME", RRM_TABLE))


def _roles_dao() -> Any:
    return dao(os.environ.get("ROLES_TABLE_NAME", ""))


def _restore(grant: GrantSpec) -> None:
    _rrm_dao().put(build_grant_item(grant), auto_timestamp=False)


def _decision(alias: str, domain: str, *, roles: tuple[str, ...] | None = None) -> dict[str, Any]:
    principal = next(item for item in authz.PRINCIPALS if item.alias == alias)
    if roles is not None:
        principal = authz.Principal(
            principal.alias,
            principal.user_id,
            principal.email,
            roles,
        )
    return authz.decision_once(principal, domain, probe=authz.Probe())


class _PrestartedProcess:
    """删除授权前启动并导入原生模块的第二进程，删除后再由信号触发。"""

    def __init__(self, alias: str, domain: str, output: Path) -> None:
        self.directory = output / f"f01-watch-{os.getpid()}-{time.time_ns()}"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ready_path = self.directory / "ready.json"
        self.trigger_path = self.directory / "trigger.json"
        self.result_path = self.directory / "result.json"
        self.stdout_path = self.directory / "stdout.log"
        self.stderr_path = self.directory / "stderr.log"
        self.alias = alias
        self.domain = domain
        self.output = output
        self.process: subprocess.Popen[bytes] | None = None
        self.spawned_at_ms = 0
        self.ready_at_ms: int | None = None
        self.modules: list[str] = []
        self.is_ready = False

    def start(self) -> bool:
        """启动观察进程，等待其完成基线校验与原生模块导入。"""
        run_py = Path(__file__).resolve().parents[1] / "run.py"
        command = [
            sys.executable,
            str(run_py),
            "decision-watcher",
            "--backend",
            os.environ.get("VS_POC_BACKEND", "A"),
            "--baseline",
            str(runtime.state().baseline_root),
            "--run-id",
            os.environ.get("VS_POC_RUN_ID", "second-process"),
            "--output",
            str(self.output),
            "--subject",
            self.alias,
            "--domain",
            self.domain,
            "--ready",
            str(self.ready_path),
            "--trigger",
            str(self.trigger_path),
            "--result",
            str(self.result_path),
        ]
        self.spawned_at_ms = watcher.now_ms()
        out = self.stdout_path.open("w", encoding="utf-8")
        err = self.stderr_path.open("w", encoding="utf-8")
        try:
            self.process = subprocess.Popen(command, stdout=out, stderr=err)
        finally:
            out.close()
            err.close()
        if not watcher.wait_for_file(self.ready_path, timeout_s=30.0):
            return False
        payload = watcher.read_signal(self.ready_path)
        self.ready_at_ms = int(payload.get("at_ms") or 0)
        self.modules = [str(name) for name in payload.get("modules", [])]
        self.is_ready = bool(self.ready_at_ms) and bool(self.modules)
        return self.is_ready

    def fire(self) -> dict[str, Any]:
        """触发一次决策并等待结果；超时记为证据而不是通过。"""
        watcher.write_signal(self.trigger_path, {"at_ms": watcher.now_ms()})
        if not watcher.wait_for_file(self.result_path, timeout_s=15.0):
            return {
                "allowed": False,
                "reject_layer": "watcher-timeout",
                "probe_calls": 0,
                "error_type": "TimeoutError",
            }
        return watcher.read_signal(self.result_path)

    def close(self) -> None:
        """结束观察进程并清理本轮临时信号目录。"""
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        shutil.rmtree(self.directory, ignore_errors=True)


def _decision_with_emf(alias: str, domain: str) -> tuple[dict[str, Any], int]:
    """捕获原生进程内 EMF 行，避免把故障误判为正常拒绝。"""
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        decision = _decision(alias, domain)
    emf_lines = sum(1 for line in stdout.getvalue().splitlines() if line.startswith("{") and '"_aws"' in line)
    return decision, emf_lines


def _index_visibility(principal_key: str, namespace_key: str) -> dict[str, Any]:
    client = independent_client()
    table = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
    principal_items, _ = query_all(
        client,
        table_name=table,
        index_name="PrincipalIndex",
        key_name="principalKey",
        key_value=principal_key,
        page_size=2,
    )
    namespace_items, _ = query_all(
        client,
        table_name=table,
        index_name="NamespaceGrantsIndex",
        key_name="namespaceKey",
        key_value=namespace_key,
        page_size=2,
    )
    return {
        "PrincipalIndex": len(principal_items),
        "NamespaceGrantsIndex": len(namespace_items),
    }


def _wait_stable(
    alias: str,
    domain: str,
    *,
    roles: tuple[str, ...] | None = None,
) -> tuple[dict[str, Any], list[bool]]:
    """记录首次决策与连续两次一致的稳定决策，不等待固定时长。"""
    first = _decision(alias, domain, roles=roles)
    stable = 0
    current = first
    samples: list[bool] = []
    deadline = time.monotonic() + TIMEOUT_MS / 1000
    while time.monotonic() < deadline and stable < STABLE_SAMPLES:
        current = _decision(alias, domain, roles=roles)
        samples.append(current["allowed"])
        stable = stable + 1 if current["allowed"] == first["allowed"] else 0
        if stable < STABLE_SAMPLES:
            time.sleep(SAMPLE_INTERVAL_MS / 1000)
    return current, samples


def f01(writer: EvidenceWriter, output: Path) -> dict[str, Any]:
    """删除唯一组授权：第二进程预先就绪，删除后立即触发并追踪收敛。"""
    item = build_grant_item(BOB)
    key = {"PK": item["PK"], "SK": item["SK"]}
    instance = _rrm_dao()
    instance.put(item, auto_timestamp=False)
    session = _PrestartedProcess("bob", "R", output)
    try:
        before = _decision("bob", "R")
        ready = session.start()
        instance.delete(key)  # 删除确认后立即计时
        deleted_at_ms = watcher.now_ms()
        second = session.fire()
        first = _decision("bob", "R")
        started = time.monotonic()

        samples: list[dict[str, Any]] = []
        stable = 0
        deadline = started + TIMEOUT_MS / 1000
        while time.monotonic() < deadline and stable < STABLE_SAMPLES:
            decision = _decision("bob", "R")
            base = instance.get(key, consistent_read=True)
            indexes = _index_visibility(item["principalKey"], item["namespaceKey"])
            denied = not decision["allowed"]
            stable = stable + 1 if denied else 0
            samples.append(
                {
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "allowed": decision["allowed"],
                    "base_visible": base is not None,
                    "indexes": indexes,
                }
            )
            if stable < STABLE_SAMPLES:
                time.sleep(SAMPLE_INTERVAL_MS / 1000)
    finally:
        session.close()
        _restore(BOB)
    converged = stable >= STABLE_SAMPLES
    first_allowed = first["allowed"] or second["allowed"]
    ready_before_delete = bool(ready and session.ready_at_ms and session.ready_at_ms < deleted_at_ms)
    decided_at_ms = int(second.get("decided_at_ms") or 0)
    timing = {
        "spawned_at_ms": session.spawned_at_ms,
        "ready_at_ms": session.ready_at_ms,
        "deleted_at_ms": deleted_at_ms,
        "triggered_at_ms": int(second.get("triggered_at_ms") or 0),
        "decided_at_ms": decided_at_ms,
        "spawn_to_ready_ms": (session.ready_at_ms - session.spawned_at_ms) if session.ready_at_ms else None,
        "delete_to_trigger_ms": int(second.get("triggered_at_ms") or 0) - deleted_at_ms,
        "trigger_to_decision_ms": (decided_at_ms - int(second.get("triggered_at_ms") or 0)) if decided_at_ms else None,
        "delete_to_decision_ms": (decided_at_ms - deleted_at_ms) if decided_at_ms else None,
        "ready_before_delete": ready_before_delete,
        "preloaded_modules": session.modules,
    }
    writer.record(
        "F01",
        subject="bob",
        domain="R",
        stage="revocation",
        expected="second process ready before delete; first may be stale; stable deny required",
        actual=(
            f"first_allowed={first_allowed}; second_allowed={second['allowed']}; "
            f"converged={converged}; samples={len(samples)}; ready_before_delete={ready_before_delete}"
        ),
        first_decision=first,
        stable_decision=samples[-1] if samples else {},
        stage_detail=timing,
        readback=second,
        notes=f"interval_ms={SAMPLE_INTERVAL_MS}; timeout_ms={TIMEOUT_MS}; stable={STABLE_SAMPLES}",
        probe_calls=first["probe_calls"] + second.get("probe_calls", 0),
    )
    return {
        "before": before,
        "first": first,
        "second": second,
        "samples": samples,
        "converged": converged,
        "first_allowed": first_allowed,
        "ready_before_delete": ready_before_delete,
        "timing": timing,
    }


def f02_f03(writer: EvidenceWriter) -> dict[str, Any]:
    """F02 重叠授权撤销与恢复；F03 有效组变化。"""
    item = build_grant_item(BOB)
    direct = build_grant_item(BOB_DIRECT)
    instance = _rrm_dao()
    instance.put(item, auto_timestamp=False)
    instance.put(direct, auto_timestamp=False)
    steps: list[dict[str, Any]] = []

    def step(case: str, label: str, expected: bool, *, roles: tuple[str, ...] | None = None) -> None:
        first = _decision("bob", "R", roles=roles)
        stable, samples = _wait_stable("bob", "R", roles=roles)
        ok = stable["allowed"] == expected
        steps.append(
            {
                "case": case,
                "step": label,
                "expected": expected,
                "first": first["allowed"],
                "stable": stable["allowed"],
                "samples": samples,
                "ok": ok,
            }
        )
        writer.record(
            case,
            subject="bob",
            domain="R",
            stage=label,
            expected="allow" if expected else "deny",
            actual="allow" if stable["allowed"] else "deny",
            reject_layer=stable["reject_layer"],
            probe_calls=stable["probe_calls"],
            first_decision=first,
            stable_decision=stable,
        )

    try:
        step("F02", "both-grants", True)
        instance.delete({"PK": direct["PK"], "SK": direct["SK"]})
        step("F02", "group-remains", True)
        instance.delete({"PK": item["PK"], "SK": item["SK"]})
        step("F02", "last-revoked", False)
        _restore(BOB)
        step("F02", "restored", True)
        step("F03", "group-present", True)
        step("F03", "group-removed-from-identity", False, roles=())
    finally:
        _restore(BOB)
        if instance.get({"PK": direct["PK"], "SK": direct["SK"]}, consistent_read=True):
            instance.delete({"PK": direct["PK"], "SK": direct["SK"]})
    return {"steps": steps, "ok": all(item["ok"] for item in steps)}


def f04(writer: EvidenceWriter) -> dict[str, Any]:
    """F04：删除、置空、损坏必需策略，记录原生实际表现。"""
    instance = _roles_dao()
    mutations: list[tuple[str, dict[str, Any]]] = [
        ("default-missing", {"PK": "GLOBAL", "SK": "ROLE#default", "delete": True}),
        ("default-empty", {"PK": "GLOBAL", "SK": "ROLE#default", "cedarPolicy": ""}),
        ("default-corrupt", {"PK": "GLOBAL", "SK": "ROLE#default", "cedarPolicy": "not cedar"}),
        ("role-missing", {"PK": "NAMESPACE_TEMPLATE", "SK": "ROLE#data-steward", "delete": True}),
    ]
    results: list[dict[str, Any]] = []
    for label, mutation in mutations:
        key = {"PK": mutation["PK"], "SK": mutation["SK"]}
        original = instance.get(key, consistent_read=True)
        try:
            if mutation.get("delete"):
                instance.delete(key)
            else:
                instance.update(key, {"cedarPolicy": mutation["cedarPolicy"]}, auto_timestamp=False)
            decision = _decision("bob", "R")
            results.append(
                {
                    "case": label,
                    "allowed": decision["allowed"],
                    "reject_layer": decision["reject_layer"],
                    "matches_product_expectation": not decision["allowed"],
                }
            )
            writer.record(
                "F04",
                subject="bob",
                domain="R",
                stage=label,
                expected="product requires deny on missing required policy",
                actual="allow" if decision["allowed"] else "deny",
                reject_layer=decision["reject_layer"],
                probe_calls=decision["probe_calls"],
                matches_product_expectation=not decision["allowed"],
            )
        finally:
            if original:
                instance.put(original, auto_timestamp=False)
    return {"results": results, "note": "原生实测与产品要求分开记录"}


class _PageFaultDAO:
    """保留原生 query_all 逻辑，但在第二页注入失败的第二页故障包装。"""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.calls = 0
        self.partial_items = 0

    def query(self, params: Any) -> Any:
        self.calls += 1
        if self.calls == 1:
            page = self.real.query(params)
            self.partial_items += len(page.items)
            if not page.last_evaluated_key:
                page.last_evaluated_key = {"PK": {"S": "POC-TEST#FAULT"}, "SK": {"S": "PAGE#2"}}
            return page
        raise RuntimeError("POC-injected pagination failure on page 2")

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        """直接调用原生基类的分页实现，确保走的是基线代码。"""
        return type(self.real).query_all(self, params)


def _f05_table_missing(writer: EvidenceWriter, run_id: str) -> dict[str, Any]:
    """RRM 表名指向不存在的表，验证原生授权读取失败关闭。"""
    table = f"coa-poc-f05-missing-{run_id}-{time.time_ns() % 100000}"
    client = independent_client()
    try:
        client.describe_table(TableName=table)
        raise RuntimeError(f"故障表名已存在: {table}")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise

    original = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
    os.environ["RRM_TABLE_NAME"] = table
    try:
        decision, emf_lines = _decision_with_emf("admin", "R")
    finally:
        os.environ["RRM_TABLE_NAME"] = original
    writer.record(
        "F05",
        subject="admin",
        domain="R",
        stage="table-missing",
        expected="deny on grant read failure; no probe",
        actual="allow" if decision["allowed"] else "deny",
        reject_layer=decision["reject_layer"],
        probe_calls=decision["probe_calls"],
        error_type=decision.get("error_type", ""),
        emf_lines=emf_lines,
        readback={"table_name": table, "table_exists": False},
    )
    return {
        "case": "table-missing",
        "allowed": decision["allowed"],
        "layer": decision["reject_layer"],
        "emf_lines": emf_lines,
    }


def _f05_index_missing(writer: EvidenceWriter, run_id: str) -> dict[str, Any]:
    """建一张没有 PrincipalIndex 的临时表，验证缺索引时失败关闭。"""
    table = f"coa-poc-f05-noindex-{run_id}-{time.time_ns() % 100000}"
    client = independent_client()
    client.create_table(
        TableName=table,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    try:
        deadline = time.monotonic() + 30.0
        while client.describe_table(TableName=table)["Table"]["TableStatus"] != "ACTIVE":
            if time.monotonic() > deadline:
                raise TimeoutError(f"临时表未就绪: {table}")
            time.sleep(0.2)
        dao(table).put(build_grant_item(BOB), auto_timestamp=False)
        original = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
        os.environ["RRM_TABLE_NAME"] = table
        try:
            decision, emf_lines = _decision_with_emf("bob", "R")
        finally:
            os.environ["RRM_TABLE_NAME"] = original
        writer.record(
            "F05",
            subject="bob",
            domain="R",
            stage="index-missing",
            expected="deny on index query failure; no probe",
            actual="allow" if decision["allowed"] else "deny",
            reject_layer=decision["reject_layer"],
            probe_calls=decision["probe_calls"],
            error_type=decision.get("error_type", ""),
            emf_lines=emf_lines,
            readback={"table_name": table, "index_name": "PrincipalIndex", "index_exists": False},
        )
        return {
            "case": "index-missing",
            "allowed": decision["allowed"],
            "layer": decision["reject_layer"],
            "emf_lines": emf_lines,
        }
    finally:
        client.delete_table(TableName=table)


def _f05_pagination(writer: EvidenceWriter) -> dict[str, Any]:
    """在原生 query_all 的第二页注入失败，验证不返回部分结果。"""
    module = authz.native_import("coa_serve.role_resolver")
    original_factory = module.DynamoDBDAO
    wrappers: list[_PageFaultDAO] = []

    def factory(*args: Any, **kwargs: Any) -> _PageFaultDAO:
        wrapper = _PageFaultDAO(original_factory(*args, **kwargs))
        wrappers.append(wrapper)
        return wrapper

    module.DynamoDBDAO = factory
    try:
        try:
            module.resolve_profile(
                user_id="bob",
                groups=["retail-stewards"],
                namespace=DOMAINS["R"],
                email="",
            )
            raw_error = ""
        except Exception as exc:  # 原生链路必须把异常向上抛，不能返回部分角色
            raw_error = type(exc).__name__
        decision, emf_lines = _decision_with_emf("bob", "R")
    finally:
        module.DynamoDBDAO = original_factory

    pages = sum(item.calls for item in wrappers)
    partial_items = sum(item.partial_items for item in wrappers)
    ok = bool(raw_error) and not decision["allowed"] and decision["reject_layer"] == "service-unavailable"
    writer.record(
        "F05",
        subject="bob",
        domain="R",
        stage="pagination-mid-failure",
        expected="deny; no partial result",
        actual="allow" if decision["allowed"] else "deny",
        reject_layer=decision["reject_layer"],
        probe_calls=decision["probe_calls"],
        error_type=raw_error,
        emf_lines=emf_lines,
        readback={
            "pages_attempted": pages,
            "items_from_first_page": partial_items,
            "partial_result_returned": bool(decision["allowed"]),
        },
        notes="harness-injected cursor on page 1 and failure on page 2; native query_all path exercised",
        matches_product_expectation=ok,
    )
    return {
        "case": "pagination-mid-failure",
        "allowed": decision["allowed"],
        "layer": decision["reject_layer"],
        "error_type": raw_error,
        "pages_attempted": pages,
        "emf_lines": emf_lines,
        "ok": ok,
    }


def f05(writer: EvidenceWriter, spec: BackendSpec | None) -> dict[str, Any]:
    """F05：停服、缺表、缺索引与分页中断，全部实际执行并取证。"""
    observations: list[dict[str, Any]] = []
    if spec is not None:
        _docker(["stop", spec.container])
        try:
            decision, emf_lines = _decision_with_emf("admin", "R")
            observations.append(
                {"case": "service-stop", "allowed": decision["allowed"], "layer": decision["reject_layer"]}
            )
            writer.record(
                "F05",
                subject="admin",
                domain="R",
                stage="service-stop",
                expected="deny; no probe",
                actual="allow" if decision["allowed"] else "deny",
                reject_layer=decision["reject_layer"],
                probe_calls=decision["probe_calls"],
                emf_lines=emf_lines,
            )
        finally:
            _docker(["start", spec.container])
            wait_healthy(
                spec,
                credentials={
                    "access_key_id": os.environ.get("VS_POC_ACCESS_KEY_ID", ""),
                    "secret_access_key": os.environ.get("VS_POC_SECRET_ACCESS_KEY", ""),
                },
            )
    else:
        writer.record("F05", stage="service-stop", expected="deny", actual="not-run", notes="no owned container")

    run_id = os.environ.get("VS_POC_RUN_ID", "faults")
    observations.append(_f05_table_missing(writer, run_id))
    observations.append(_f05_index_missing(writer, run_id))
    observations.append(_f05_pagination(writer))
    return {"observations": observations}


def f06(writer: EvidenceWriter) -> dict[str, Any]:
    """F06：身份缺失、域键冒充与身份域限制。"""
    cases: list[dict[str, Any]] = []
    identities = [
        ("missing-subject", authz.Principal("anonymous", "", (), ())),
        ("domain-key", authz.Principal("bob", "bob", "", ("retail-stewards",))),
        ("namespace-restricted", authz.Principal("bob", "bob", "", ("retail-stewards",))),
    ]
    for label, principal in identities:
        namespace_id = "retail" if label == "domain-key" else DOMAINS["R"]
        namespaces = [DOMAINS["L"]] if label == "namespace-restricted" else None
        probe = authz.Probe()
        result = authz.decision_once(
            principal,
            "R",
            namespaces=namespaces,
            probe=probe,
            namespace_id=namespace_id,
        )
        cases.append({"case": label, **result})
        writer.record(
            "F06",
            subject=principal.alias,
            domain="R",
            stage=label,
            expected="deny at entry or prefilter",
            actual="allow" if result["allowed"] else "deny",
            reject_layer=result["reject_layer"],
            probe_calls=result["probe_calls"],
            notes=f"target={namespace_id}",
        )
    return {"cases": cases, "ok": all(not item["allowed"] for item in cases)}


def f07(writer: EvidenceWriter) -> dict[str, Any]:
    """F07：跨域角色保留在内部，但决策与探针只使用目标域。"""
    results: list[dict[str, Any]] = []
    for domain in ("R", "L"):
        profile = authz.resolve_roles(next(item for item in authz.PRINCIPALS if item.alias == "multi"), DOMAINS[domain])
        roles = [dict(item) for item in profile.resource_roles]
        probe = authz.Probe()
        decision = authz.decision_once(
            next(item for item in authz.PRINCIPALS if item.alias == "multi"),
            domain,
            probe=probe,
        )
        expected = DOMAINS[domain]
        results.append(
            {
                "domain": domain,
                "internal_roles": roles,
                "decision": decision["allowed"],
                "probe_calls": probe.calls,
                "ok": probe.calls == ([expected] if decision["allowed"] else []),
            }
        )
        writer.record(
            "F07",
            subject="multi",
            domain=domain,
            stage="isolation",
            expected="probe only target UUID when allowed",
            actual=str(probe.calls),
            probe_calls=len(probe.calls),
            readback={"internal_roles": roles},
        )
    return {"results": results, "ok": all(item["ok"] for item in results)}


def run(writer: EvidenceWriter, output: Path, spec: BackendSpec | None = None) -> dict[str, Any]:
    revocation = f01(writer, output)
    overlapping = f02_f03(writer)
    policies = f04(writer)
    failures = f05(writer, spec)
    identity = f06(writer)
    isolation = f07(writer)
    return {
        "F01": revocation,
        "F02-F03": overlapping,
        "F04": policies,
        "F05": failures,
        "F06": identity,
        "F07": isolation,
    }
