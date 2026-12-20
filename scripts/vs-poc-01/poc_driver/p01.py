# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P01：建表、七条策略与八条授权初始化，独立读回和索引分页。"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any

from .config import BUILT_IN_ROLES, DOMAINS, ROLES_TABLE, RRM_TABLE, SEED_DIR
from .evidence import EvidenceWriter
from .fixtures import build_all_grants, build_policy_items
from .native import dao
from .runtime import baseline_root
from .tables import count_items, ensure_tables, gsi_projection, independent_client, query_all


def _target() -> list[str]:
    return [os.environ.get("AWS_ENDPOINT_URL_DYNAMODB", "")]


def initialize(writer: EvidenceWriter) -> dict[str, Any]:
    """创建表并用原生 DAO 写入策略与授权；重复调用不产生新记录。"""
    client = independent_client()
    statuses = ensure_tables(client)
    roles_dao = dao(os.environ.get("ROLES_TABLE_NAME", ROLES_TABLE))
    rrm_dao = dao(os.environ.get("RRM_TABLE_NAME", RRM_TABLE))

    policies = build_policy_items()
    grants = build_all_grants()
    for item in policies:
        roles_dao.put(item, auto_timestamp=False)
    for item in grants:
        rrm_dao.put(item, auto_timestamp=False)

    result = {
        "tables": statuses,
        "policies": len(policies),
        "grants": len(grants),
    }
    writer.record(
        "P01",
        stage="initialize",
        expected="2 tables; 7 policies; 8 grants",
        actual=f"{len(statuses)} tables; {len(policies)} policies; {len(grants)} grants",
        outbound_targets=_target(),
    )
    return result


def verify(writer: EvidenceWriter) -> dict[str, Any]:
    """独立客户端核对表结构、投影、记录数和策略内容。"""
    client = independent_client()
    roles_name = os.environ.get("ROLES_TABLE_NAME", ROLES_TABLE)
    rrm_name = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
    ensure_tables(client)
    projections = {
        index: gsi_projection(client, rrm_name, index) for index in ("PrincipalIndex", "NamespaceGrantsIndex")
    }
    rrm_items = client.scan(TableName=rrm_name)["Items"]
    fixture_count = sum(1 for item in rrm_items if not str(item.get("PK", {}).get("S", "")).startswith("POC-TEST#"))
    counts = {"Roles": count_items(client, roles_name), "RRM": fixture_count}

    stored = client.scan(TableName=roles_name)["Items"]
    seed = {
        f"ROLE#{role_id}": (baseline_root() / SEED_DIR / filename).read_text(encoding="utf-8")
        for role_id, _, filename in BUILT_IN_ROLES
    }

    def as_text(value: Any) -> str:
        """独立客户端返回低层 AttributeValue，需解包后比较。"""
        if isinstance(value, dict):
            return str(value.get("S", ""))
        return str(value or "")

    policy_matches = {
        key: any(as_text(item.get("SK")) == key and as_text(item.get("cedarPolicy")) == text for item in stored)
        for key, text in seed.items()
    }

    result = {
        "projections": projections,
        "counts": counts,
        "policy_matches": policy_matches,
    }
    expected_projections = all(value == "ALL" for value in projections.values())
    expected_counts = counts["Roles"] == 7 and counts["RRM"] == 8
    expected_policies = all(policy_matches.values())
    writer.record(
        "P01",
        stage="verify",
        expected="ALL projections; 7/8 items; 7 policies match seed",
        actual=f"projections={expected_projections}; counts={expected_counts}; policies={expected_policies}",
        readback=result,
        outbound_targets=_target(),
    )
    return result


def pagination(writer: EvidenceWriter, *, page_size: int = 2) -> dict[str, Any]:
    """从主体和域两个方向小页遍历，核对无重复、无遗漏。"""
    client = independent_client()
    rrm_name = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
    grants = build_all_grants()
    principal_counts = Counter(item["principalKey"] for item in grants)
    namespace_counts = Counter(item["namespaceKey"] for item in grants)

    results: list[dict[str, Any]] = []
    for key, expected in principal_counts.items():
        items, pages = query_all(
            client,
            table_name=rrm_name,
            index_name="PrincipalIndex",
            key_name="principalKey",
            key_value=key,
            page_size=page_size,
        )
        unique = {item["PK"]["S"] + "#" + item["SK"]["S"] for item in items}
        results.append(
            {
                "index": "PrincipalIndex",
                "key": key,
                "expected": expected,
                "actual": len(items),
                "pages": pages,
                "unique": len(unique) == len(items),
                "ok": len(items) == expected and len(unique) == len(items),
            }
        )
    for key, expected in namespace_counts.items():
        items, pages = query_all(
            client,
            table_name=rrm_name,
            index_name="NamespaceGrantsIndex",
            key_name="namespaceKey",
            key_value=key,
            page_size=page_size,
        )
        unique = {item["PK"]["S"] + "#" + item["SK"]["S"] for item in items}
        results.append(
            {
                "index": "NamespaceGrantsIndex",
                "key": key,
                "expected": expected,
                "actual": len(items),
                "pages": pages,
                "unique": len(unique) == len(items),
                "ok": len(items) == expected and len(unique) == len(items),
            }
        )

    ok = all(entry["ok"] for entry in results)
    writer.record(
        "P01",
        stage="pagination",
        expected="all principal/namespace pages complete and unique",
        actual="complete" if ok else "mismatch",
        readback=results,
        outbound_targets=_target(),
    )
    return {"ok": ok, "queries": results, "domains": DOMAINS}


def bidirectional(writer: EvidenceWriter) -> dict[str, Any]:
    """独立客户端与原生 DAO 双向写入读回；测试键与授权夹具隔离。"""
    client = independent_client()
    table = os.environ.get("RRM_TABLE_NAME", RRM_TABLE)
    instance = dao(table)

    independent_key = {"PK": "POC-TEST#independent-write", "SK": "ROLE#poc-version"}
    client.put_item(
        TableName=table,
        Item={
            "PK": {"S": independent_key["PK"]},
            "SK": {"S": independent_key["SK"]},
            "principalKey": {"S": "POC-TEST#principal-independent"},
            "marker": {"S": "independent"},
        },
    )
    via_dao = instance.get(independent_key, consistent_read=True)

    dao_key = {"PK": "POC-TEST#dao-write", "SK": "ROLE#poc-version"}
    instance.put(
        {
            **dao_key,
            "principalKey": "POC-TEST#principal-dao",
            "marker": "dao",
        },
        auto_timestamp=False,
    )
    via_client = client.get_item(
        TableName=table,
        Key={"PK": {"S": dao_key["PK"]}, "SK": {"S": dao_key["SK"]}},
        ConsistentRead=True,
    )["Item"]

    ok = via_dao.get("marker") == "independent" and via_client.get("marker", {}).get("S") == "dao"
    writer.record(
        "P01",
        stage="bidirectional",
        expected="independent write readable by DAO and DAO write readable by independent client",
        actual="ok" if ok else "mismatch",
        readback={"via_dao": via_dao.get("marker"), "via_client": via_client.get("marker", {})},
        outbound_targets=_target(),
    )
    return {"ok": ok, "via_dao": via_dao.get("marker"), "via_client": via_client.get("marker")}


def run(writer: EvidenceWriter) -> dict[str, Any]:
    """执行 P01 全部阶段。"""
    initialize(writer)
    verified = verify(writer)
    paged = pagination(writer)
    cross = bidirectional(writer)
    repeated = verify(writer)
    return {
        "verify": verified,
        "pagination": paged,
        "bidirectional": cross,
        "after_repeat": repeated,
        "ok": paged["ok"]
        and cross["ok"]
        and all(value == "ALL" for value in verified["projections"].values())
        and all(value == "ALL" for value in repeated["projections"].values())
        and all(verified["policy_matches"].values())
        and verified["counts"] == {"Roles": 7, "RRM": 8}
        and repeated["counts"] == verified["counts"],
    }
