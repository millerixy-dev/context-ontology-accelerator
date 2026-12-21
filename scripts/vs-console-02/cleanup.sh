#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# VS-CONSOLE-02 environment cleanup: removes ONLY the rows and directories this
# slice owns. Shared containers, realm users, bindings, policies, grants,
# volumes and the VS-CONSOLE-01 fixture table are never touched.

set -euo pipefail
cd "$(dirname "$0")/../.."

ENDPOINT="http://127.0.0.1:18080"
REGION="us-east-1"
TABLE="coa-console-02-namespaces"
ROLES_TABLE="coa-poc-roles"
RETAIL_UUID="11111111-1111-4111-8111-111111111111"
LOGISTICS_UUID="22222222-2222-4222-8222-222222222222"
ROLES=("namespace-owner" "data-steward" "data-analyst" "namespace-maintainer")

uv run python - "$ENDPOINT" "$REGION" "$TABLE" "$ROLES_TABLE" "$RETAIL_UUID" "$LOGISTICS_UUID" "${ROLES[@]}" <<'PY'
import sys

import boto3

endpoint, region, table, roles_table, retail, logistics, *roles = sys.argv[1:]
client = boto3.client(
    "dynamodb",
    region_name=region,
    endpoint_url=endpoint,
    aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
    aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
)

deleted = 0
last_key = None
while True:
    kwargs = {"TableName": table, "ConsistentRead": True}
    if last_key:
        kwargs["ExclusiveStartKey"] = last_key
    result = client.scan(**kwargs)
    for item in result.get("Items", []):
        client.delete_item(TableName=table, Key={"PK": item["PK"], "SK": item["SK"]})
        deleted += 1
    last_key = result.get("LastEvaluatedKey")
    if not last_key:
        break
print(f"namespaces table {table}: deleted {deleted} rows (table itself kept)")

# Orphan role copies and owner bindings left by acceptance-created namespaces:
# every non-fixture NS#<uuid> partition in Roles and every
# Namespace::<uuid>#... binding in RRM belongs to this slice (the fixture
# domains and the shared Platform::GLOBAL grants stay untouched).
FIXTURE_UUIDS = {retail, logistics}
orphans = 0
last_key = None
while True:
    kwargs = {"TableName": roles_table, "ConsistentRead": True}
    if last_key:
        kwargs["ExclusiveStartKey"] = last_key
    result = client.scan(**kwargs)
    for item in result.get("Items", []):
        pk = list(item["PK"].values())[0]
        if pk.startswith("NS#") and pk[3:] not in FIXTURE_UUIDS:
            client.delete_item(TableName=roles_table, Key={"PK": item["PK"], "SK": item["SK"]})
            orphans += 1
    last_key = result.get("LastEvaluatedKey")
    if not last_key:
        break
rrm_table = "coa-poc-resource-role-mappings"
last_key = None
while True:
    kwargs = {"TableName": rrm_table, "ConsistentRead": True}
    if last_key:
        kwargs["ExclusiveStartKey"] = last_key
    result = client.scan(**kwargs)
    for item in result.get("Items", []):
        pk = list(item["PK"].values())[0]
        if pk.startswith("Namespace::") and pk.split("#")[0].split("::", 1)[1] not in FIXTURE_UUIDS:
            client.delete_item(TableName=rrm_table, Key={"PK": item["PK"], "SK": item["SK"]})
            orphans += 1
    last_key = result.get("LastEvaluatedKey")
    if not last_key:
        break
# The isolated T1-T6 verification keys of verify_extenddb.py.
last_key = None
while True:
    kwargs = {"TableName": rrm_table, "ConsistentRead": True}
    if last_key:
        kwargs["ExclusiveStartKey"] = last_key
    result = client.scan(**kwargs)
    for item in result.get("Items", []):
        pk = list(item["PK"].values())[0]
        if pk.startswith("VSCONSOLE02-VERIFY#"):
            client.delete_item(TableName=rrm_table, Key={"PK": item["PK"], "SK": item["SK"]})
            orphans += 1
    last_key = result.get("LastEvaluatedKey")
    if not last_key:
        break
last_key = None
while True:
    kwargs = {"TableName": roles_table, "ConsistentRead": True}
    if last_key:
        kwargs["ExclusiveStartKey"] = last_key
    result = client.scan(**kwargs)
    for item in result.get("Items", []):
        pk = list(item["PK"].values())[0]
        if pk.startswith("VSCONSOLE02-VERIFY#"):
            client.delete_item(TableName=roles_table, Key={"PK": item["PK"], "SK": item["SK"]})
            orphans += 1
    last_key = result.get("LastEvaluatedKey")
    if not last_key:
        break
print(
    f"roles/rrm: deleted {orphans} orphan rows (acceptance-namespace copies, "
    "bindings and VERIFY keys; fixture domains, templates, GLOBAL policies and "
    "platform grants kept)"
)

removed = 0
for ns_id in (retail, logistics):
    for role in roles:
        client.delete_item(TableName=roles_table, Key={"PK": {"S": f"NS#{ns_id}"}, "SK": {"S": f"ROLE#{role}"}})
        removed += 1
print(f"roles table {roles_table}: deleted {removed} console-02 fixture copies (templates and other partitions kept)")
PY

rm -rf scripts/vs-console-02/acceptance/state scripts/vs-console-02/acceptance/out
echo "state and out directories removed; shared containers/users/bindings/policies/grants untouched"
