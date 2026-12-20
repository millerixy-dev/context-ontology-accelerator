# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""固定配置：基线、依赖、后端、表与主体别名。

所有常量与 docs/architecture/authorization/vs-poc-01.md 的验证边界一致。镜像摘要在
backends.py 中单独固定，便于按平台更新。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

EXPECTED_COMMIT = "9318d98a744f125ad339e912a6de4ccf9a632987"
EXPECTED_PYTHON = (3, 12)
EXPECTED_VERSIONS: dict[str, str] = {
    "boto3": "1.43.117",
    "botocore": "1.43.117",
    "cedarpy": "4.8.3",
}

DRIVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DRIVER_ROOT.parents[1]
DEFAULT_BASELINE = DRIVER_ROOT.parents[2] / "vs-poc-01-baseline"

ROLES_TABLE = "coa-poc-roles"
RRM_TABLE = "coa-poc-resource-role-mappings"
AWS_REGION = "us-east-1"

RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
DOMAINS = {"R": RETAIL, "L": LOGISTICS}

# 七份内置策略：roleId、分区键、seed 文件。与基线 authnz-stack.ts 一致。
BUILT_IN_ROLES: tuple[tuple[str, str, str], ...] = (
    ("default", "GLOBAL", "default.cedar"),
    ("platform-admin", "GLOBAL", "global_admin.cedar"),
    ("platform-viewer", "GLOBAL", "global_viewer.cedar"),
    ("namespace-owner", "NAMESPACE_TEMPLATE", "namespace_owner.cedar"),
    ("data-steward", "NAMESPACE_TEMPLATE", "namespace_data_steward.cedar"),
    ("data-analyst", "NAMESPACE_TEMPLATE", "namespace_data_analyst.cedar"),
    ("namespace-maintainer", "NAMESPACE_TEMPLATE", "namespace_maintainer.cedar"),
)
SEED_DIR = "libs/common/src/coa_authorization/seed"

# 夹具固定时间，避免重复初始化产生不同 grantedAt。
GRANTED_AT = "2026-12-20T00:00:00Z"


@dataclass(frozen=True)
class Principal:
    """受控身份夹具。roles 直接传给 CallerIdentity.roles（原生组声明字段）。"""

    alias: str
    user_id: str
    email: str = ""
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class GrantSpec:
    """一条授权夹具：主体类型、主体 ID、角色、目标资源。"""

    principal_type: str
    principal_id: str
    role: str
    resource_type: str
    resource_id: str


PRINCIPALS: tuple[Principal, ...] = (
    Principal("admin", "admin"),
    Principal("eve", "eve"),
    Principal("alice", "alice", email="alice@example.com"),
    Principal("bob", "bob", roles=("retail-stewards",)),
    Principal("carol", "carol"),
    Principal("david", "david"),
    Principal("frank", "frank"),
    Principal("multi", "multi"),
)

GRANTS: tuple[GrantSpec, ...] = (
    GrantSpec("User", "admin", "platform-admin", "Platform", "GLOBAL"),
    GrantSpec("User", "eve", "platform-viewer", "Platform", "GLOBAL"),
    GrantSpec("User", "alice@example.com", "namespace-owner", "Namespace", RETAIL),
    GrantSpec("Group", "retail-stewards", "data-steward", "Namespace", RETAIL),
    GrantSpec("User", "carol", "data-analyst", "Namespace", RETAIL),
    GrantSpec("User", "david", "data-steward", "Namespace", LOGISTICS),
    GrantSpec("User", "multi", "namespace-maintainer", "Namespace", RETAIL),
    GrantSpec("User", "multi", "data-analyst", "Namespace", LOGISTICS),
)

# 双域 viewOntology 期望，键为 (主体别名, 域别名)。
EXPECTED_VIEW_ONTOLOGY: dict[tuple[str, str], bool] = {
    ("admin", "R"): True,
    ("admin", "L"): True,
    ("eve", "R"): True,
    ("eve", "L"): True,
    ("alice", "R"): True,
    ("alice", "L"): False,
    ("bob", "R"): True,
    ("bob", "L"): False,
    ("carol", "R"): False,
    ("carol", "L"): False,
    ("david", "R"): False,
    ("david", "L"): True,
    ("frank", "R"): False,
    ("frank", "L"): False,
    ("multi", "R"): True,
    ("multi", "L"): False,
}
