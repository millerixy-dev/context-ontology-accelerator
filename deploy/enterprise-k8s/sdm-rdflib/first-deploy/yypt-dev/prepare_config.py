"""Generate private dev infrastructure configuration without overwriting existing credentials."""

import argparse
import json
import os
import re
import secrets
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--admin-user", required=True)
parser.add_argument("--admin-email", required=True)
args = parser.parse_args()
if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", args.admin_user):
    parser.error("admin-user must be a portable lowercase identifier")
if not re.fullmatch(r"[^\s=]+@[^\s=]+", args.admin_email):
    parser.error("admin-email must be an email without whitespace")

out = args.output.expanduser().resolve()
out.mkdir(parents=True, exist_ok=True, mode=0o700)
os.chmod(out, 0o700)


def write(name, content):
    """Write new files privately, keeping operator edits on reruns."""
    path = out / name
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.exists():
        with path.open("x") as stream:
            os.chmod(path, 0o600)
            stream.write(content)


write(
    "infra.env",
    "\n".join(
        [
            "POSTGRES_PASSWORD=" + secrets.token_urlsafe(32),
            "KEYCLOAK_ADMIN_PASSWORD=" + secrets.token_urlsafe(32),
            "COA_BOOTSTRAP_USERNAME=" + args.admin_user,
            "COA_BOOTSTRAP_EMAIL=" + args.admin_email,
            "COA_BOOTSTRAP_PASSWORD=" + secrets.token_urlsafe(24),
        ]
    )
    + "\n",
)
# ExtendDB's dev distribution accepts its documented signature fixture only.
existing = out / "infra.env"
if existing.exists():
    values = dict(line.split("=", 1) for line in existing.read_text().splitlines() if "=" in line)
    if (values["COA_BOOTSTRAP_USERNAME"], values["COA_BOOTSTRAP_EMAIL"]) != (args.admin_user, args.admin_email):
        raise SystemExit("Existing bootstrap identity differs; use a separate configuration directory")
access = "AKIAIOSFODNN7EXAMPLE"
secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
aws = f"AWS_ACCESS_KEY_ID={access}\nAWS_SECRET_ACCESS_KEY={secret}\n"
for name in ("engine-storage", "reader-storage", "scan-storage", "table-admin"):
    write(name + ".env", aws)
write("auth.env", f"COA_AUTH_ACCESS_KEY_ID={access}\nCOA_AUTH_SECRET_ACCESS_KEY={secret}\n")
write(
    "s3.json",
    json.dumps(
        {
            "identities": [
                {
                    "name": "coa-dev",
                    "credentials": [{"accessKey": access, "secretKey": secret}],
                    "actions": ["Admin", "Read", "Write", "List", "Tagging"],
                }
            ]
        },
        indent=2,
    ),
)
write(
    "common.env",
    """AWS_REGION=us-east-1
DYNAMODB_REGION=us-east-1
AWS_DEFAULT_REGION=us-east-1
AWS_EC2_METADATA_DISABLED=true
AWS_ENDPOINT_URL_DYNAMODB=http://coa-extenddb:18080
AWS_ENDPOINT_URL_S3=http://coa-seaweedfs:8333
DYNAMODB_TABLE=coa-ontology
SOURCES_TABLE=coa-sources
BUCKET_NAME=coa-artifacts
ONTOLOGY_ARTIFACTS_BUCKET=coa-artifacts
""",
)
write(
    "query.env",
    """AUTH_BACKEND=coa-extenddb:18080
OIDC_BACKEND=coa-keycloak:8080
COA_AUTH_REGION=us-east-1
COA_AUTH_ROLES_TABLE=coa-roles
COA_AUTH_RRM_TABLE=coa-rrm
COA_AUTH_OIDC_BINDING_TABLE=coa-oidc-bindings
SCL_MCPX_SQL_NAMESPACES=
""",
)
route = Path(__file__).resolve().parents[2]
scan = (route / "full/scan-config.example.env").read_text()
scan = scan.replace("https://replace-with-approved-sqs-endpoint", "http://coa-sdm-sqs:8342")
scan += "SOURCES_TABLE=coa-sources\nCOA_AUTH_OIDC_BINDING_TABLE=coa-oidc-bindings\n"
write("scan.env", scan)
issuer = "http://127.0.0.1:8081/realms/coa"
write(
    "oidc.json",
    json.dumps(
        {
            "version": 1,
            "issuers": [
                {
                    "issuer": issuer,
                    "jwks_uri": issuer + "/protocol/openid-connect/certs",
                    "clients": ["coa-local-web", "coa-local-mcp"],
                    "audience": "coa-local-api",
                }
            ],
        }
    ),
)
write(
    "trust.json",
    json.dumps(
        {
            "version": 1,
            "principals": {
                args.admin_user: {
                    "user_id": args.admin_user,
                    "email": args.admin_email,
                    "email_verified": True,
                    "enabled": True,
                }
            },
            "groups": {},
        }
    ),
)
write("runtime-config.json", (route / "full/runtime-config.example.json").read_text())
print(f"Private development configuration prepared in {out}; existing files preserved.")
