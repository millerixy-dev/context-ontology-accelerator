# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P02–P05：原生角色解析、策略加载、Cedar 与 MCP 组合路径。"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any

from .config import DOMAINS, EXPECTED_VIEW_ONTOLOGY, PRINCIPALS, Principal
from .evidence import EvidenceWriter
from .native import dao
from .runtime import native_import


@dataclass
class Probe:
    """发现探针：只在获准时收到目标 UUID，记录全部调用。"""

    calls: list[str] = field(default_factory=list)

    def discover(self, namespace_id: str) -> None:
        self.calls.append(namespace_id)


def caller(principal: Principal, *, namespaces: list[str] | None = None) -> Any:
    """构造原生 CallerIdentity；roles 即有效组，email 为已核验邮箱。"""
    cls = native_import("coa_mcp.auth.claims").CallerIdentity
    return cls(
        user_id=principal.user_id,
        agent_id=None,
        namespaces=namespaces or [],
        roles=list(principal.roles),
        raw_claims={},
        email=principal.email,
    )


def resolve_roles(principal: Principal, namespace_id: str) -> Any:
    """调用原生 resolve_profile，返回全部域的角色而不预先裁剪。"""
    function = native_import("coa_serve.role_resolver").resolve_profile
    return function(
        user_id=principal.user_id,
        groups=list(principal.roles),
        namespace=namespace_id,
        email=principal.email,
    )


def load_policies(global_roles: list[str], resource_roles: list[dict[str, str]]) -> str:
    """从 Roles 表加载默认与各角色策略。"""
    function = native_import("coa_authorization.policy_loader").load_policies_for_roles
    return function(
        role_ids=["default", *global_roles, *(item.get("role", "") for item in resource_roles if item.get("role"))],
        table_name=os.environ.get("ROLES_TABLE_NAME", ""),
        region=os.environ.get("AWS_REGION", "us-east-1"),
        dao=dao(os.environ.get("ROLES_TABLE_NAME", "")),
    )


def cedar_decision(
    policies: str,
    principal: Principal,
    namespace_id: str,
    action: str = "viewOntology",
    *,
    context: dict[str, str] | None = None,
) -> bool:
    """用原生 evaluate 决策；资源 id 与 namespace 属性同为请求 UUID。"""
    evaluate = native_import("coa_authorization.policy_evaluator").evaluate
    profile = resolve_roles(principal, namespace_id)
    result = evaluate(
        policies=policies,
        user_id=principal.user_id,
        action=action,
        resource_type="Namespace",
        resource_id=namespace_id,
        global_roles=list(profile.global_roles),
        resource_roles=[dict(item) for item in profile.resource_roles],
        resource_attrs={"namespace": namespace_id},
        context=context,
    )
    return bool(result.allowed)


def classify_rejection(message: str) -> str:
    """按原生错误消息区分拒绝层，避免把服务故障误记为 Cedar 拒绝。"""
    if "no grants" in message:
        return "empty-grant"
    if "does not have access" in message:
        return "namespace-prefilter"
    if "503" in message or "temporarily unavailable" in message:
        return "service-unavailable"
    return "cedar-denied"


def decision_once(
    principal: Principal,
    domain: str,
    *,
    namespaces: list[str] | None = None,
    action: str = "viewOntology",
    probe: Probe | None = None,
    namespace_id: str | None = None,
) -> dict[str, Any]:
    """单次原生组合决策；返回允许结果、拒绝层与探针次数。"""
    module = native_import("coa_mcp.auth.grant_resolver")
    resolve_grant = module.resolve_grant
    grant_error = module.GrantResolutionError
    namespace_id = namespace_id or DOMAINS[domain]
    reject_layer = ""
    error_type = ""
    allowed = False
    visibility: dict[str, bool] = {}
    try:
        profile = asyncio.run(
            resolve_grant(
                caller(principal, namespaces=namespaces),
                namespace_id,
                cedar_action=action,
            )
        )
        allowed = True
        visibility = dict(profile.schema_visibility)
        if allowed and probe is not None:
            probe.discover(namespace_id)
    except grant_error as exc:
        error_type = type(exc).__name__
        reject_layer = classify_rejection(str(exc))
    except Exception as exc:
        error_type = type(exc).__name__
        reject_layer = f"error:{error_type}"
    return {
        "allowed": allowed,
        "reject_layer": reject_layer,
        "probe_calls": len(probe.calls) if probe is not None else 0,
        "visibility": visibility,
        "error_type": error_type,
    }


def p02_p03(writer: EvidenceWriter) -> dict[str, Any]:
    """P02/P03：多域角色解析与运行时策略读取。"""
    observations: list[dict[str, Any]] = []
    for principal in PRINCIPALS:
        for domain, namespace_id in DOMAINS.items():
            profile = resolve_roles(principal, namespace_id)
            policies = load_policies(list(profile.global_roles), list(profile.resource_roles))
            observation = {
                "subject": principal.alias,
                "domain": domain,
                "global_roles": list(profile.global_roles),
                "resource_roles": [dict(item) for item in profile.resource_roles],
                "policies_nonempty": bool(policies.strip()),
            }
            observations.append(observation)
            writer.record(
                "P02",
                subject=principal.alias,
                domain=domain,
                stage="role-resolution",
                expected="roles resolved from table",
                actual=f"global={len(profile.global_roles)} resource={len(profile.resource_roles)}",
                readback=observation,
            )
            writer.record(
                "P03",
                subject=principal.alias,
                domain=domain,
                stage="policy-load",
                expected="non-empty policy text from Roles table",
                actual="non-empty" if observation["policies_nonempty"] else "empty",
                visibility={"policies_nonempty": observation["policies_nonempty"]},
            )

    alice = next(item for item in observations if item["subject"] == "alice" and item["domain"] == "R")
    bob = next(item for item in observations if item["subject"] == "bob" and item["domain"] == "R")
    email_match = any(
        item["role"] == "namespace-owner" and item["resourceUID"] == DOMAINS["R"] for item in alice["resource_roles"]
    )
    group_match = any(
        item["role"] == "data-steward" and item["resourceUID"] == DOMAINS["R"] for item in bob["resource_roles"]
    )
    ok = (
        email_match
        and group_match
        and all(item["policies_nonempty"] for item in observations)
        and any("platform-admin" in item["global_roles"] for item in observations if item["subject"] == "admin")
        and any(
            item["role"] == "data-analyst" and item["resourceUID"] == DOMAINS["L"]
            for item in next(item for item in observations if item["subject"] == "multi" and item["domain"] == "L")[
                "resource_roles"
            ]
        )
    )
    return {"ok": ok, "observations": observations}


def p04(writer: EvidenceWriter) -> dict[str, Any]:
    """P04：16 个组合的真实 Cedar 决策与附加动作用例。"""
    results: list[dict[str, Any]] = []
    for principal in PRINCIPALS:
        for domain, namespace_id in DOMAINS.items():
            profile = resolve_roles(principal, namespace_id)
            policies = load_policies(list(profile.global_roles), list(profile.resource_roles))
            allowed = cedar_decision(policies, principal, namespace_id)
            expected = EXPECTED_VIEW_ONTOLOGY[(principal.alias, domain)]
            results.append(
                {
                    "subject": principal.alias,
                    "domain": domain,
                    "action": "viewOntology",
                    "expected": expected,
                    "actual": allowed,
                    "ok": allowed == expected,
                }
            )
            writer.record(
                "P04",
                subject=principal.alias,
                domain=domain,
                action="viewOntology",
                stage="cedar",
                expected="allow" if expected else "deny",
                actual="allow" if allowed else "deny",
            )

    carol = next(item for item in PRINCIPALS if item.alias == "carol")
    eve = next(item for item in PRINCIPALS if item.alias == "eve")
    carol_profile = resolve_roles(carol, DOMAINS["R"])
    carol_policies = load_policies(list(carol_profile.global_roles), list(carol_profile.resource_roles))
    carol_query = cedar_decision(carol_policies, carol, DOMAINS["R"], action="query")
    eve_profile = resolve_roles(eve, DOMAINS["R"])
    eve_policies = load_policies(list(eve_profile.global_roles), list(eve_profile.resource_roles))
    eve_manage = cedar_decision(
        eve_policies,
        eve,
        DOMAINS["R"],
        action="manageOntology",
        context={"namespaceStatus": "ACTIVE"},
    )
    writer.record(
        "P04",
        subject="carol",
        domain="R",
        action="query",
        stage="cedar",
        expected="allow",
        actual="allow" if carol_query else "deny",
    )
    writer.record(
        "P04",
        subject="eve",
        domain="R",
        action="manageOntology",
        stage="cedar",
        expected="deny",
        actual="allow" if eve_manage else "deny",
    )
    ok = all(item["ok"] for item in results) and carol_query and not eve_manage
    return {"ok": ok, "results": results, "carol_query": carol_query, "eve_manage": eve_manage}


def p05(writer: EvidenceWriter) -> dict[str, Any]:
    """P05：工具动作映射与原生 resolve_grant 组合路径。"""
    module = native_import("coa_mcp.auth.grant_resolver")
    mapping = module.TOOL_CEDAR_ACTION
    action = mapping.get("describe_schema", "")
    writer.record(
        "P05",
        stage="tool-mapping",
        expected="describe_schema -> viewOntology",
        actual=f"describe_schema -> {action}",
    )
    resolve_grant = module.resolve_grant
    grant_error = module.GrantResolutionError
    results: list[dict[str, Any]] = []
    for principal in PRINCIPALS:
        for domain, namespace_id in DOMAINS.items():
            probe = Probe()
            reject_layer = ""
            allowed = False
            visibility: dict[str, bool] = {}
            try:
                profile = asyncio.run(
                    resolve_grant(
                        caller(principal),
                        namespace_id,
                        cedar_action=action,
                    )
                )
                allowed = True
                visibility = dict(profile.schema_visibility)
                if allowed:
                    probe.discover(namespace_id)
            except grant_error as exc:
                message = str(exc)
                reject_layer = classify_rejection(message)
            except Exception as exc:  # 依赖或读取失败单独记录
                reject_layer = f"error:{type(exc).__name__}"

            expected = EXPECTED_VIEW_ONTOLOGY[(principal.alias, domain)]
            probe_ok = probe.calls == ([namespace_id] if expected else [])
            result = {
                "subject": principal.alias,
                "domain": domain,
                "expected": expected,
                "actual": allowed,
                "reject_layer": reject_layer,
                "probe_calls": len(probe.calls),
                "visibility": visibility,
                "ok": allowed == expected and probe_ok,
            }
            results.append(result)
            writer.record(
                "P05",
                subject=principal.alias,
                domain=domain,
                action=action,
                stage="combo",
                expected="allow" if expected else "deny",
                actual="allow" if allowed else "deny",
                reject_layer=reject_layer,
                probe_calls=len(probe.calls),
                visibility=visibility,
            )

    reject_layers = {item["subject"]: item["reject_layer"] for item in results}
    distinct = reject_layers.get("frank") == "empty-grant" and reject_layers.get("multi") == "cedar-denied"
    ok = action == "viewOntology" and all(item["ok"] for item in results) and distinct
    return {"ok": ok, "action": action, "results": results, "reject_layers": reject_layers}


def run(writer: EvidenceWriter) -> dict[str, Any]:
    roles = p02_p03(writer)
    cedar = p04(writer)
    combo = p05(writer)
    return {
        "roles": roles,
        "cedar": cedar,
        "combo": combo,
        "ok": roles["ok"] and cedar["ok"] and combo["ok"],
    }
