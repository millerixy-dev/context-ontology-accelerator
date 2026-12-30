"""Create the standalone COA schema and initial access once. Never restore revoked grants."""

import contextlib
import os
import sys
from datetime import UTC, datetime
from importlib.resources import files

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError

ENV = os.environ
MARKER = {"PK": "BOOTSTRAP#standalone-v1", "SK": "COMPLETE"}
ROLES = [
    ("platform-admin", "Platform Admin", "global_admin"),
    ("platform-viewer", "Platform Viewer", "global_viewer"),
    ("namespace-owner", "Namespace Owner", "namespace_owner"),
    ("namespace-maintainer", "Namespace Maintainer", "namespace_maintainer"),
    ("data-steward", "Data Steward", "namespace_data_steward"),
    ("data-analyst", "Data Analyst", "namespace_data_analyst"),
    ("default", "Default", "default"),
]


def keys(*names):
    """Describe a string partition key and optional sort key."""
    return [{"AttributeName": name, "KeyType": kind} for name, kind in zip(names, ["HASH", "RANGE"], strict=False)]


def index(name, *attributes, projection="ALL"):
    """Define one global secondary index."""
    return {"IndexName": name, "KeySchema": keys(*attributes), "Projection": {"ProjectionType": projection}}


def tables():
    """Return table settings and schemas shared with the native handlers."""
    return {
        "ROLES_TABLE": (keys("PK", "SK"), []),
        "RESOURCE_ROLE_MAPPINGS_TABLE": (
            keys("PK", "SK"),
            [
                index("PrincipalIndex", "principalKey", "resourceRoleKey"),
                index("NamespaceGrantsIndex", "namespaceKey", "principalRoleKey"),
            ],
        ),
        "NAMESPACES_TABLE": (keys("PK", "SK"), [index("NameByIndex", "name")]),
        "DYNAMODB_TABLE": (keys("PK", "SK"), []),
        "IDEMPOTENCY_TABLE": (keys("PK"), []),
        "SOURCES_TABLE": (
            keys("PK", "SK"),
            [
                index("ByNamespace", "namespaceId", "createdAt"),
                index("BySourceType", "namespaceId", "sourceTypeCreatedAt"),
                index("ByName", "namespaceId", "name", projection="KEYS_ONLY"),
            ],
        ),
        "SOURCE_SCAN_JOBS_TABLE": (keys("PK", "SK"), [index("ByNamespace", "namespaceId")]),
        "DATAZONE_ASSETS_TABLE": (keys("assetId"), []),
        "COA_AUTH_OIDC_BINDING_TABLE": (keys("PK", "SK"), []),
    }


def ensure_table(db, setting, primary, indexes):
    """Create an absent table and reject incompatible schemas."""
    name = ENV[setting]
    attributes = {k["AttributeName"] for k in primary}
    for idx in indexes:
        attributes.update(k["AttributeName"] for k in idx["KeySchema"])
    with contextlib.suppress(db.exceptions.ResourceInUseException):
        db.create_table(
            TableName=name,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=primary,
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in sorted(attributes)],
            **({"GlobalSecondaryIndexes": indexes} if indexes else {}),
        )
    db.get_waiter("table_exists").wait(TableName=name, WaiterConfig={"Delay": 1, "MaxAttempts": 45})
    actual = db.describe_table(TableName=name)["Table"]
    found = {idx["IndexName"]: idx for idx in actual.get("GlobalSecondaryIndexes", [])}
    if actual["KeySchema"] != primary or any(a["AttributeType"] != "S" for a in actual["AttributeDefinitions"]):
        raise RuntimeError(f"{name}: incompatible key definition")
    for idx in indexes:
        entry = found.get(idx["IndexName"], {})
        if (
            entry.get("KeySchema") != idx["KeySchema"]
            or entry.get("IndexStatus") != "ACTIVE"
            or entry.get("Projection", {}).get("ProjectionType") != idx["Projection"]["ProjectionType"]
        ):
            raise RuntimeError(f"{name}: missing, inactive or incompatible index {idx['IndexName']}")
    if setting in {"NAMESPACES_TABLE", "IDEMPOTENCY_TABLE"}:
        ttl = db.describe_time_to_live(TableName=name)["TimeToLiveDescription"]
        if ttl["TimeToLiveStatus"] == "DISABLED":
            db.update_time_to_live(TableName=name, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"})
        elif ttl.get("AttributeName") != "ttl":
            raise RuntimeError(f"{name}: incompatible TTL")


def seed_items():
    """Yield the initial grants, policies, namespace and completion marker."""
    now = datetime.now(UTC).isoformat()
    domain = ENV["COA_INITIAL_DOMAIN"]
    user = ENV["COA_INITIAL_ADMIN"]
    for role, title, policy in ROLES:
        scope = "NAMESPACE" if policy.startswith("namespace_") else "GLOBAL"
        yield (
            "ROLES_TABLE",
            {
                "PK": "NAMESPACE_TEMPLATE" if scope == "NAMESPACE" else "GLOBAL",
                "SK": f"ROLE#{role}",
                "name": title,
                "description": title,
                "isBuiltIn": "true",
                "scope": scope,
                "cedarPolicy": files("coa_authorization").joinpath("seed", policy + ".cedar").read_text(),
                "createdAt": now,
                "updatedAt": now,
            },
        )
    yield (
        "NAMESPACES_TABLE",
        {
            "PK": "NS#" + domain,
            "SK": "METADATA",
            "namespaceId": domain,
            "name": "insurance",
            "displayName": "Insurance",
            "status": "ACTIVE",
            "language": "en",
            "dataZoneProjectId": domain,
            "createdAt": now,
            "updatedAt": now,
        },
    )
    for resource, identifier, role in [
        ("Platform", "GLOBAL", "platform-admin"),
        ("Namespace", domain, "namespace-owner"),
    ]:
        prefix = f"{resource}::{identifier}"
        yield (
            "RESOURCE_ROLE_MAPPINGS_TABLE",
            {
                "PK": f"{prefix}#User::{user}",
                "SK": "ROLE#" + role,
                "resourceType": resource,
                "resourceId": identifier,
                "principalType": "User",
                "principalId": user,
                "role": role,
                "principalKey": f"User::{user}",
                "resourceRoleKey": f"{prefix}#ROLE#{role}",
                "namespaceKey": "NS#" + identifier,
                "principalRoleKey": f"User::{user}#ROLE#{role}",
                "grantedBy": "coa-initialize",
                "grantedAt": now,
            },
        )
    yield "ROLES_TABLE", {**MARKER, "createdAt": now, "domain": domain}


def serialize(item):
    """Convert a row for the low-level DynamoDB client."""
    return {k: TypeSerializer().serialize(v) for k, v in item.items()}


def main(check):
    """Initialize storage or perform only the read-only startup check."""
    db = boto3.client("dynamodb", endpoint_url=ENV["AWS_ENDPOINT_URL_DYNAMODB"])
    s3 = boto3.client("s3", endpoint_url=ENV["AWS_ENDPOINT_URL_S3"], config=Config(s3={"addressing_style": "path"}))
    bucket = ENV["ONTOLOGY_ARTIFACTS_BUCKET"]
    if not check:
        for setting, (primary, indexes) in tables().items():
            ensure_table(db, setting, primary, indexes)
        try:
            s3.head_bucket(Bucket=bucket)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            s3.create_bucket(Bucket=bucket)
    s3.head_bucket(Bucket=bucket)
    marker = db.get_item(TableName=ENV["ROLES_TABLE"], Key=serialize(MARKER), ConsistentRead=True).get("Item")
    if marker:
        if not check and marker["domain"]["S"] != ENV["COA_INITIAL_DOMAIN"]:
            raise RuntimeError("existing installation has a different initial namespace")
        print("Storage ready. Existing authorizations unchanged.")
        return
    if check:
        raise RuntimeError("waiting for coa-initialize")
    db.transact_write_items(
        TransactItems=[
            {
                "Put": {
                    "TableName": ENV[table],
                    "Item": serialize(row),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
            for table, row in seed_items()
        ]
    )
    print("Created initial namespace and Cedar roles")


if __name__ == "__main__":
    main("--check" in sys.argv)
