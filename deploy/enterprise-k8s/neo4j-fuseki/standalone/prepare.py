"""Generate a new standalone installation's private inputs once, outside the checkout."""

import argparse
import json
import os
import secrets
import string
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[4]
DEPLOY = REPO_ROOT / "deploy" / "macos"
ENGINE = DEPLOY / "vs-onto-engine-local"
SLOTS = DEPLOY / "vs01" / "fuseki"
NAMESPACE = "coa-standalone"
REALM = "coa-local-test"
ORIGIN = "http://127.0.0.1:5173"
EMAIL = "operator@coa.example"


def password():
    """Generate an independent password safe for Shiro and database configuration."""
    return secrets.token_hex(24)


def client(name, redirect, origin):
    """Configure a public client with one exact callback and PKCE."""
    return {
        "clientId": name,
        "enabled": True,
        "publicClient": True,
        "standardFlowEnabled": True,
        "directAccessGrantsEnabled": False,
        "redirectUris": [redirect],
        "webOrigins": [origin],
        "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": origin + "/"},
        "protocolMappers": [
            {
                "name": "groups",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-group-membership-mapper",
                "config": {
                    "full.group.path": "false",
                    "id.token.claim": "true",
                    "access.token.claim": "true",
                    "claim.name": "groups",
                },
            },
            {
                "name": "access-token-use",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-hardcoded-claim-mapper",
                "config": {
                    "claim.name": "coa_token_use",
                    "claim.value": "access",
                    "jsonType.label": "String",
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            },
            {
                "name": "api-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {
                    "included.custom.audience": "coa-local-api",
                    "id.token.claim": "true" if name == "coa-native-web" else "false",
                    "access.token.claim": "true",
                },
            },
        ],
    }


def inputs():
    """Build a consistent set of private credentials and first-run configuration."""
    resources = []

    def add(name, data, kind="Secret"):
        resources.append(
            {
                "apiVersion": "v1",
                "kind": kind,
                "metadata": {"name": name, "namespace": NAMESPACE},
                "stringData" if kind == "Secret" else "data": data,
            }
        )

    key = "AKIA" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(16))
    secret = secrets.token_hex(20)
    add("coa-storage", {"AWS_ACCESS_KEY_ID": key, "AWS_SECRET_ACCESS_KEY": secret})
    add(
        "coa-s3-identities",
        {
            "s3.json": json.dumps(
                {
                    "identities": [
                        {
                            "name": "coa",
                            "credentials": [{"accessKey": key, "secretKey": secret}],
                            "actions": ["Admin", "Read", "Write", "List", "Tagging"],
                        }
                    ]
                }
            )
        },
    )

    writer, reader = password(), password()
    add("coa-model-writer", {"FUSEKI_DEPLOY_PASSWORD": writer})
    add(
        "coa-query-reader",
        {
            "COA_AUTH_ACCESS_KEY_ID": key,
            "COA_AUTH_SECRET_ACCESS_KEY": secret,
            "COA_VS01_READER_PASSWORD": reader,
        },
    )
    for name, folder, read, write in [
        ("model", ENGINE / "fuseki", password(), writer),
        ("s2", SLOTS, reader, password()),
    ]:
        shiro = (folder / "shiro.ini").read_text()
        shiro = shiro.replace("$" + "{COA_READER_PASSWORD}", read).replace("$" + "{COA_DEPLOY_PASSWORD}", write)
        if "$" + "{" in shiro:
            raise ValueError("unresolved Shiro variable")
        add("coa-fuseki-" + name, {"shiro.ini": shiro})
    add(
        "coa-fuseki-datasets",
        {
            "model.ttl": (ENGINE / "fuseki/coa.ttl").read_text(),
            "online.ttl": (SLOTS / "coa-online.ttl").read_text(),
            "candidate.ttl": (SLOTS / "coa-deploy.ttl").read_text(),
        },
        "ConfigMap",
    )
    add("coa-neo4j", {"NEO4J_AUTH": "neo4j/" + password()})

    domain = str(uuid4())
    add("coa-first-run", {"COA_INITIAL_DOMAIN": domain, "COA_INITIAL_ADMIN": EMAIL}, "ConfigMap")
    pg_reader = password()
    add("coa-postgres", {"password": password(), "reader": pg_reader})
    jdbc = json.loads((ENGINE / "jdbc-credentials.example.json").read_text())
    jdbc["secrets"][0].update(username="pc_reader", password=pg_reader, tags={"coa:namespace": domain})
    add("coa-jdbc", {"jdbc-credentials.json": json.dumps(jdbc)})
    sql = {file.name: file.read_text() for file in (ENGINE / "postgres/init").glob("*.sql")}
    if not {"01_schema.sql", "02_seed.sql"} <= sql.keys():
        raise ValueError("missing JDBC schema or seed data")
    sql["03_reader.sql"] = (
        "\\getenv reader_password READER_PASSWORD\n"
        "CREATE ROLE pc_reader LOGIN PASSWORD :'reader_password';\n"
        "GRANT USAGE ON SCHEMA public TO pc_reader;\n"
        "GRANT SELECT ON ALL TABLES IN SCHEMA public TO pc_reader;\n"
    )
    add("coa-jdbc-schema", sql, "ConfigMap")

    add("coa-keycloak-db", {"password": password()})
    add("coa-keycloak-admin", {"password": password()})
    realm = {
        "realm": REALM,
        "enabled": True,
        "registrationAllowed": False,
        "editUsernameAllowed": False,
        "sslRequired": "none",
        "clients": [
            client("coa-native-web", ORIGIN + "/authenticate/", ORIGIN),
            client("coa-local-web", "http://127.0.0.1:8901/callback", "http://127.0.0.1:8901"),
            client("coa-local-mcp", "http://127.0.0.1:8902/callback", "http://127.0.0.1:8902"),
        ],
        "users": [
            {
                "username": "coa-operator",
                "email": EMAIL,
                "emailVerified": True,
                "enabled": True,
                "firstName": "COA",
                "lastName": "Operator",
                "credentials": [{"type": "password", "value": password(), "temporary": True}],
            }
        ],
    }
    add("coa-keycloak-realm", {REALM + "-realm.json": json.dumps(realm)})
    return {"apiVersion": "v1", "kind": "List", "items": resources}


def main():
    """Create a private file without overwriting an existing installation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    path = parser.parse_args().output.resolve()
    if path.is_relative_to(REPO_ROOT):
        parser.error("choose a private location outside the checkout")
    data = json.dumps(inputs(), indent=2)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
        stream.write(data + "\n")
    print(f"Created {path} (private, do not commit or regenerate on upgrade)")


if __name__ == "__main__":
    main()
