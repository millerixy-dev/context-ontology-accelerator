# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ExtendDB storage evidence for namespaces created through the native UI.

Reads the manifest written by the Playwright N03 test
(``ui-namespaces.json``), asserts the native storage shape for each namespace,
and writes one JSONL record per namespace to the evidence directory. Run
after the browser suite:

    .venv/bin/python scripts/vs-native-namespace-identity/verify_ui_namespaces.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config

HOME = Path.home()
MANIFEST = HOME / ".coa-vs-native-namespace-identity/evidence/ui-namespaces.json"
EVIDENCE = HOME / ".coa-vs-native-namespace-identity/evidence/ui-namespaces-db.jsonl"

DDB_ENDPOINT = os.getenv("COA_NNI_DDB_ENDPOINT", "http://127.0.0.1:18080")
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
REGION = "us-east-1"

NAMESPACES_TABLE = os.getenv("COA_NNI_NAMESPACES_TABLE", "vs-onto-engine-local-namespaces")
ROLES_TABLE = os.getenv("COA_NNI_ROLES_TABLE", "vs-onto-engine-local-roles")
RRM_TABLE = os.getenv("COA_NNI_RRM_TABLE", "vs-onto-engine-local-rrm")

DOMAIN_ROLES = ("namespace-owner", "namespace-maintainer", "data-steward", "data-analyst")


def _resource():
    return boto3.resource(
        "dynamodb",
        region_name=REGION,
        endpoint_url=DDB_ENDPOINT,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
        config=Config(retries={"max_attempts": 2}, read_timeout=10, connect_timeout=5),
    )


def _verify(tables, key: str, ns: dict) -> tuple[bool, dict]:
    namespace_id = ns["id"]
    name = ns["name"]
    owner = ns["owner"]

    metadata = tables[NAMESPACES_TABLE].get_item(Key={"PK": f"NS#{namespace_id}", "SK": "METADATA"}).get("Item") or {}
    reservation = (
        tables[NAMESPACES_TABLE].get_item(Key={"PK": f"NS_NAME#{name}", "SK": "RESERVATION"}).get("Item") or {}
    )
    roles_rows = tables[ROLES_TABLE].query(KeyConditionExpression=Key("PK").eq(f"NS#{namespace_id}")).get("Items", [])
    role_ids = {row["SK"].removeprefix("ROLE#") for row in roles_rows}
    rrm_rows = (
        tables[RRM_TABLE]
        .query(
            IndexName="PrincipalIndex",
            KeyConditionExpression=Key("principalKey").eq(f"User::{owner}"),
        )
        .get("Items", [])
    )

    checks = {
        "metadata_present": bool(metadata),
        "metadata_status_active": metadata.get("status") == "ACTIVE",
        "metadata_name_matches": metadata.get("name") == name,
        "metadata_owner_matches": metadata.get("owner") == owner,
        "metadata_language_matches": metadata.get("language") == ns["language"],
        "compat_project_id_is_uuid": metadata.get("dataZoneProjectId") == namespace_id,
        "reservation_present": bool(reservation),
        "reservation_confirmed": reservation.get("status") == "CONFIRMED",
        "reservation_namespace_matches": reservation.get("namespaceId") == namespace_id,
        "domain_roles_complete": role_ids == set(DOMAIN_ROLES),
        "owner_grant_present": any(
            row.get("resourceRoleKey") == f"Namespace::{namespace_id}#ROLE#namespace-owner" for row in rrm_rows
        ),
    }
    detail = {
        "metadata": {k: metadata.get(k) for k in ("status", "name", "owner", "language", "dataZoneProjectId")},
        "reservation": {k: reservation.get(k) for k in ("status", "namespaceId")},
        "domain_roles": sorted(role_ids),
        "owner_grants": sorted(
            row.get("resourceRoleKey", "")
            for row in rrm_rows
            if row.get("resourceRoleKey", "").startswith(f"Namespace::{namespace_id}#")
        ),
    }
    return all(checks.values()), {key: {"checks": checks, "detail": detail}}


def main() -> int:
    manifest = json.loads(MANIFEST.read_text())
    resource = _resource()
    tables = {name: resource.Table(name) for name in (NAMESPACES_TABLE, ROLES_TABLE, RRM_TABLE)}

    failures: list[str] = []
    evidence_rows: list[dict] = []
    for key in ("alpha", "beta"):
        ns = manifest[key]
        ok, report = _verify(tables, key, ns)
        evidence_rows.append({"namespace": key, "name": ns["name"], "id": ns["id"], "ok": ok, **report})
        if not ok:
            failures.append(key)

    EVIDENCE.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in evidence_rows))
    for row in evidence_rows:
        print(f"[{'pass' if row['ok'] else 'FAIL'}] {row['namespace']} {row['name']} ({row['id']})")
        for check, value in row[row["namespace"]]["checks"].items():
            if not value:
                print(f"  missing: {check}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
