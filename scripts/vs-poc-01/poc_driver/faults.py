# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""F01–F07：撤权传播、故障注入与跨域隔离证据。

首次观测与稳定结果分开记录；任何失败只记证据，不伪造通过。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import authz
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


def _second_process_decision(alias: str, domain: str, output: Path) -> dict[str, Any]:
    """用新进程立即请求，避免同进程状态影响首次结果。"""
    run_py = Path(__file__).resolve().parents[1] / "run.py"
    command = [
        sys.executable,
        str(run_py),
        "decision",
        "--backend",
        os.environ.get("VS_POC_BACKEND", "A"),
        "--run-id",
        os.environ.get("VS_POC_RUN_ID", "second-process"),
        "--output",
        str(output),
        "--subject",
        alias,
        "--domain",
        domain,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return {"allowed": False, "reject_layer": f"subprocess-error:{result.returncode}"}
    # 原生 structlog 也写 stdout，只解析最后一行 JSON。
    for line in reversed(result.stdout.splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    return {"allowed": False, "reject_layer": "subprocess-no-json"}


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
    """删除唯一组授权：首次决策、第二进程与收敛过程分别取证。"""
    item = build_grant_item(BOB)
    key = {"PK": item["PK"], "SK": item["SK"]}
    instance = _rrm_dao()
    instance.put(item, auto_timestamp=False)
    try:
        before = _decision("bob", "R")
        instance.delete(key)  # 删除确认后立即计时
        started = time.monotonic()
        first = _decision("bob", "R")
        second = _second_process_decision("bob", "R", output)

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
        _restore(BOB)
    converged = stable >= STABLE_SAMPLES
    first_allowed = first["allowed"] or second["allowed"]
    writer.record(
        "F01",
        subject="bob",
        domain="R",
        stage="revocation",
        expected="first decision may be stale; stable deny required",
        actual=(
            f"first_allowed={first_allowed}; second_allowed={second['allowed']}; "
            f"converged={converged}; samples={len(samples)}"
        ),
        first_decision=first,
        stable_decision=samples[-1] if samples else {},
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


def f05(writer: EvidenceWriter, spec: BackendSpec | None) -> dict[str, Any]:
    """F05：停服与缺表；缺索引与分页中断单独标记未验证。"""
    observations: list[dict[str, Any]] = []
    if spec is not None:
        _docker(["stop", spec.container])
        try:
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                decision = _decision("admin", "R")
            emf_lines = [line for line in stdout.getvalue().splitlines() if line.startswith("{") and '"_aws"' in line]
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
                emf_lines=len(emf_lines),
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

    for case in ("index-missing", "pagination-mid-failure"):
        writer.record(
            "F05",
            stage=case,
            expected="deny; no partial result",
            actual="not-verified",
            notes="requires dedicated fault harness; not simulated",
        )
        observations.append({"case": case, "allowed": None, "layer": "not-verified"})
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
