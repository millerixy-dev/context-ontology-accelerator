"""Initialize isolated yypt-dev infrastructure without resetting existing data."""

import json
import os
from datetime import UTC, datetime
from importlib.resources import files

import boto3
import requests
from botocore.exceptions import ClientError


def table_specs():
    """Match CDK/native schemas, including source and authorization indexes."""
    pair = ("PK", "SK")
    return {
        "DYNAMODB_TABLE": (pair, []),
        "ROLES_TABLE": (pair, []),
        "RESOURCE_ROLE_MAPPINGS_TABLE": (
            pair,
            [
                ("PrincipalIndex", ("principalKey", "resourceRoleKey"), "ALL"),
                ("NamespaceGrantsIndex", ("namespaceKey", "principalRoleKey"), "ALL"),
            ],
        ),
        "NAMESPACES_TABLE": (pair, [("NameByIndex", ("name",), "ALL")]),
        "SOURCES_TABLE": (
            pair,
            [
                ("ByNamespace", ("namespaceId", "createdAt"), "ALL"),
                ("BySourceType", ("namespaceId", "sourceTypeCreatedAt"), "ALL"),
                ("ByName", ("namespaceId", "name"), "KEYS_ONLY"),
            ],
        ),
        "SOURCE_SCAN_JOBS_TABLE": (pair, [("ByNamespace", ("namespaceId",), "ALL")]),
        "SDM_SCAN_JOBS_TABLE": (pair, [("ByNamespace", ("namespaceId",), "ALL")]),
        "SDM_CONNECTOR_CATALOGS_TABLE": (("catalogName",), []),
        "IDEMPOTENCY_TABLE": (("PK",), []),
        "DATAZONE_ASSETS_TABLE": (("assetId",), []),
        "COA_AUTH_OIDC_BINDING_TABLE": (pair, []),
    }


def keys(names):
    """Build the DynamoDB HASH/RANGE key layout."""
    return [{"AttributeName": name, "KeyType": kind} for name, kind in zip(names, ("HASH", "RANGE"), strict=False)]


def ensure_tables(client):
    """Create absent tables; reject incompatible existing schemas."""
    names = [os.environ[var] for var in table_specs()]
    if len(names) != len(set(names)):
        raise ValueError("All control, authorization and scan tables must be distinct")
    for variable, (primary, indexes) in table_specs().items():
        name = os.environ[variable]
        attributes = set(primary)
        for _, fields, _ in indexes:
            attributes.update(fields)
        spec = dict(
            TableName=name,
            KeySchema=keys(primary),
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in sorted(attributes)],
            BillingMode="PAY_PER_REQUEST",
        )
        if indexes:
            spec["GlobalSecondaryIndexes"] = [
                {"IndexName": n, "KeySchema": keys(fields), "Projection": {"ProjectionType": projection}}
                for n, fields, projection in indexes
            ]
        try:
            client.create_table(**spec)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceInUseException":
                raise
        client.get_waiter("table_exists").wait(TableName=name, WaiterConfig={"Delay": 1, "MaxAttempts": 60})
        actual = client.describe_table(TableName=name)["Table"]
        if actual["KeySchema"] != spec["KeySchema"]:
            raise ValueError(f"Incompatible primary key: {name}")
        actual_attrs = {a["AttributeName"]: a["AttributeType"] for a in actual["AttributeDefinitions"]}
        if any(actual_attrs.get(a) != "S" for a in attributes):
            raise ValueError(f"Incompatible attribute type: {name}")
        actual_indexes = {i["IndexName"]: i for i in actual.get("GlobalSecondaryIndexes", [])}
        for expected in spec.get("GlobalSecondaryIndexes", []):
            found = actual_indexes.get(expected["IndexName"], {})
            if found.get("KeySchema") != expected["KeySchema"] or found.get("Projection") != expected["Projection"]:
                raise ValueError(f"Incompatible index: {name}/{expected['IndexName']}")
        if variable in {"NAMESPACES_TABLE", "IDEMPOTENCY_TABLE"}:
            ttl = client.describe_time_to_live(TableName=name)["TimeToLiveDescription"]
            if ttl.get("TimeToLiveStatus") in {"ENABLED", "ENABLING"}:
                if ttl.get("AttributeName") != "ttl":
                    raise ValueError(f"Incompatible TTL attribute: {name}")
            else:
                client.update_time_to_live(
                    TableName=name, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"}
                )
        print(f"table ready: {name}", flush=True)


def put_once(table, item):
    """Seed without overwriting administrator changes."""
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def ensure_keycloak():
    """Create a realm and clients, and bootstrap one user without rotating existing passwords."""
    base = os.environ["KEYCLOAK_INTERNAL_URL"].rstrip("/")
    realm = "coa"
    session = requests.Session()
    session.trust_env = False
    token_response = session.post(
        base + "/realms/master/protocol/openid-connect/token",
        data={
            "client_id": "admin-cli",
            "grant_type": "password",
            "username": "admin",
            "password": os.environ["KEYCLOAK_ADMIN_PASSWORD"],
        },
        timeout=30,
    )
    token_response.raise_for_status()
    session.headers["Authorization"] = "Bearer " + token_response.json()["access_token"]

    def ensure(path, payload, query=None):
        result = session.get(base + "/admin/" + path, params=query, timeout=30)
        if result.status_code == 404 or (query and not result.json()):
            response = session.post(
                base + "/admin/" + ("realms" if path == "realms/coa" else path), json=payload, timeout=30
            )
            response.raise_for_status()
            result = session.get(base + "/admin/" + path, params=query, timeout=30)
        result.raise_for_status()
        return result.json()

    ensure("realms/coa", {"realm": realm, "enabled": True})
    for client in ("coa-local-web", "coa-local-mcp"):
        ensure(
            "realms/coa/clients",
            {
                "clientId": client,
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": True,
                "standardFlowEnabled": True,
                "directAccessGrantsEnabled": True,
                "redirectUris": ["http://127.0.0.1:8080/authenticate/", "http://127.0.0.1:8080/*"],
                "webOrigins": ["http://127.0.0.1:8080"],
                "attributes": {
                    "pkce.code.challenge.method": "S256",
                    "post.logout.redirect.uris": "http://127.0.0.1:8080/*",
                },
                "protocolMappers": [
                    {
                        "name": "coa-api-audience",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-audience-mapper",
                        "config": {"included.custom.audience": "coa-local-api", "access.token.claim": "true"},
                    }
                ],
            },
            {"clientId": client},
        )
    username = os.environ["COA_BOOTSTRAP_USERNAME"]
    email = os.environ["COA_BOOTSTRAP_EMAIL"]
    users = ensure(
        "realms/coa/users",
        {
            "username": username,
            "firstName": "COA",
            "lastName": "Administrator",
            "email": email,
            "emailVerified": True,
            "enabled": True,
            "credentials": [{"type": "password", "value": os.environ["COA_BOOTSTRAP_PASSWORD"], "temporary": False}],
        },
        {"username": username, "exact": "true"},
    )
    if len(users) != 1 or users[0]["email"] != email or not users[0]["enabled"]:
        raise ValueError("Existing Keycloak bootstrap user conflicts with requested identity")
    user = users[0]
    if not user.get("firstName") or not user.get("lastName"):
        response = session.put(
            base + "/admin/realms/coa/users/" + user["id"],
            json={
                **user,
                "firstName": user.get("firstName") or "COA",
                "lastName": user.get("lastName") or "Administrator",
            },
            timeout=30,
        )
        response.raise_for_status()
    return user["id"]


def seed_authorization(resource, subject):
    """Install native built-in policies and bind only the explicitly configured administrator."""
    from coa_mcp.local_auth.fixtures import GrantSpec, build_grant_item, build_policy_items

    role_table = resource.Table(os.environ["ROLES_TABLE"])
    for item in build_policy_items(files("coa_authorization").joinpath("seed")):
        put_once(role_table, item)
    grant = build_grant_item(
        GrantSpec("User", os.environ["COA_BOOTSTRAP_EMAIL"], "platform-admin", "Platform", "GLOBAL")
    )
    grant["grantedBy"] = "yypt-dev-bootstrap"
    grant["grantedAt"] = datetime.now(UTC).isoformat()
    put_once(resource.Table(os.environ["RESOURCE_ROLE_MAPPINGS_TABLE"]), grant)
    table = resource.Table(os.environ["COA_AUTH_OIDC_BINDING_TABLE"])
    item = {
        "PK": "http://127.0.0.1:8081/realms/coa",
        "SK": subject,
        "principal_id": os.environ["COA_BOOTSTRAP_USERNAME"],
        "bound_by": "yypt-dev-bootstrap",
        "createdAt": datetime.now(UTC).isoformat(),
    }
    existing = table.get_item(Key={"PK": item["PK"], "SK": item["SK"]}, ConsistentRead=True).get("Item")
    if existing and existing["principal_id"] != item["principal_id"]:
        raise ValueError("OIDC subject is already bound to another principal")
    put_once(table, item)


def main():
    """Run only after stateful infrastructure is ready."""
    options = dict(endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"], region_name=os.environ["AWS_REGION"])
    ensure_tables(boto3.client("dynamodb", **options))
    s3 = boto3.client("s3", endpoint_url=os.environ["AWS_ENDPOINT_URL_S3"], region_name=os.environ["AWS_REGION"])
    for bucket in {os.environ["BUCKET_NAME"], os.environ["ONTOLOGY_ARTIFACTS_BUCKET"]}:
        try:
            s3.head_bucket(Bucket=bucket)
        except ClientError as exc:
            if str(exc.response["Error"]["Code"]) not in {"404", "NoSuchBucket", "NotFound"}:
                raise
            s3.create_bucket(Bucket=bucket)
    seed_authorization(boto3.resource("dynamodb", **options), ensure_keycloak())
    print(json.dumps({"ok": True, "realm": "coa", "administrator": os.environ["COA_BOOTSTRAP_USERNAME"]}))


if __name__ == "__main__":
    main()
