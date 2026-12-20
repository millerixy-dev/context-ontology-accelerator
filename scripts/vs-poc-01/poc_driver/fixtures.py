# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""授权夹具：主体键编码、13 个必填字段和七条内置策略。"""

from __future__ import annotations

from typing import Any

from .config import BUILT_IN_ROLES, GRANTED_AT, GRANTS, SEED_DIR
from .runtime import baseline_root, native_import

REQUIRED_FIELDS = (
    "PK",
    "SK",
    "resourceType",
    "resourceId",
    "principalType",
    "principalId",
    "role",
    "principalKey",
    "resourceRoleKey",
    "namespaceKey",
    "principalRoleKey",
    "grantedBy",
    "grantedAt",
)


def _encode(value: str) -> str:
    """复用原生主体键编码，不在驱动中另写一份。"""
    return native_import("coa_common").sanitize_principal_key(value)


def build_grant_item(grant: Any) -> dict[str, Any]:
    """按原生 create_handler 的字段布局构造一条授权记录。"""
    encoded = _encode(grant.principal_id)
    platform = grant.resource_type == "Platform"
    resource_part = f"{grant.resource_type}::{grant.resource_id}"
    namespace_key = "NS#GLOBAL" if platform else f"NS#{grant.resource_id}"
    return {
        "PK": f"{resource_part}#{grant.principal_type}::{encoded}",
        "SK": f"ROLE#{grant.role}",
        "resourceType": grant.resource_type,
        "resourceId": grant.resource_id,
        "principalType": grant.principal_type,
        "principalId": grant.principal_id,
        "role": grant.role,
        "principalKey": f"{grant.principal_type}::{encoded}",
        "resourceRoleKey": f"{resource_part}#ROLE#{grant.role}",
        "namespaceKey": namespace_key,
        "principalRoleKey": f"{grant.principal_type}::{encoded}#ROLE#{grant.role}",
        "grantedBy": "poc-operator",
        "grantedAt": GRANTED_AT,
    }


def validate_grant_item(item: dict[str, Any]) -> list[str]:
    """核对 13 个必填字段，并用原生模型复核；缺少字段时不写入。"""
    errors = [f"missing:{name}" for name in REQUIRED_FIELDS if name not in item]
    errors.extend(
        f"empty:{name}" for name in REQUIRED_FIELDS if name in item and isinstance(item[name], str) and not item[name]
    )
    if errors:
        return errors
    model = native_import("coa_common.authnz_types").ResourceRoleMapping
    try:
        model.model_validate(item)
    except Exception as exc:  # pydantic 校验错误包含字段信息，安全写入证据
        errors.append(f"model_invalid:{type(exc).__name__}")
    return errors


def build_all_grants() -> list[dict[str, Any]]:
    """构造全部夹具记录；任一校验失败即中止。"""
    items = [build_grant_item(grant) for grant in GRANTS]
    failures = [(item["PK"], validate_grant_item(item)) for item in items]
    bad = [(pk, errors) for pk, errors in failures if errors]
    if bad:
        raise ValueError(f"夹具校验失败: {bad}")
    return items


def build_policy_items() -> list[dict[str, Any]]:
    """从冻结基线读取七份 seed 策略，生成 Roles 记录。"""
    root = baseline_root()
    items: list[dict[str, Any]] = []
    for role_id, partition, filename in BUILT_IN_ROLES:
        policy = (root / SEED_DIR / filename).read_text(encoding="utf-8")
        items.append(
            {
                "PK": partition,
                "SK": f"ROLE#{role_id}",
                "name": role_id,
                "description": f"seed {filename}",
                "isBuiltIn": True,
                "cedarPolicy": policy,
                "scope": "GLOBAL" if partition == "GLOBAL" else "NAMESPACE",
                "createdAt": GRANTED_AT,
                "updatedAt": GRANTED_AT,
            }
        )
    return items
