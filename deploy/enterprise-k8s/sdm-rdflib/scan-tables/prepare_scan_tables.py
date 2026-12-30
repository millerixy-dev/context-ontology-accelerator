"""Provision and validate only the two SDM-specific tables."""

import os
from contextlib import suppress
from typing import Any

import boto3
from botocore.config import Config

jobs = os.environ["SDM_SCAN_JOBS_TABLE"]
catalogs = os.environ["SDM_CONNECTOR_CATALOGS_TABLE"]
if len({jobs, catalogs, os.environ["SOURCE_SCAN_JOBS_TABLE"]}) != 3:
    raise SystemExit("SDM scan jobs, generic scan jobs and connector catalogs must use distinct tables")

ddb = boto3.client(
    "dynamodb",
    endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
    region_name=os.environ["AWS_REGION"],
    config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 2}),
)
index_key = {"AttributeName": "namespaceId", "KeyType": "HASH"}
jobs_index = {"IndexName": "ByNamespace", "KeySchema": [index_key], "Projection": {"ProjectionType": "ALL"}}
for name, names, indexes in ((jobs, ("PK", "SK"), [jobs_index]), (catalogs, ("catalogName",), [])):
    keys = [
        {"AttributeName": attribute, "KeyType": kind} for attribute, kind in zip(names, ("HASH", "RANGE"), strict=False)
    ]
    attributes = set(names)
    if indexes:
        attributes.add("namespaceId")
    with suppress(ddb.exceptions.ResourceInUseException):
        ddb.create_table(
            TableName=name,
            KeySchema=keys,
            AttributeDefinitions=[
                {"AttributeName": attribute, "AttributeType": "S"} for attribute in sorted(attributes)
            ],
            BillingMode="PAY_PER_REQUEST",
            **({"GlobalSecondaryIndexes": indexes} if indexes else {}),
        )
    ddb.get_waiter("table_exists").wait(TableName=name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
    actual = ddb.describe_table(TableName=name)["Table"]
    defined = {attribute["AttributeName"]: attribute["AttributeType"] for attribute in actual["AttributeDefinitions"]}
    if actual["KeySchema"] != keys or any(defined.get(attribute) != "S" for attribute in attributes):
        raise SystemExit(f"Incompatible key schema for {name}")
    if indexes:
        index: dict[str, Any] = next(
            (entry for entry in actual.get("GlobalSecondaryIndexes", []) if entry["IndexName"] == "ByNamespace"), {}
        )
        if (
            index.get("KeySchema") != [index_key]
            or index.get("Projection", {}).get("ProjectionType") != "ALL"
            or index.get("IndexStatus") != "ACTIVE"
        ):
            raise SystemExit(f"{name} does not have an active, compatible ByNamespace index")
    print(f"SDM table ready: {name}")
