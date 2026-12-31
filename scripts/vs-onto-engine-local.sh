#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Usage: vs-onto-engine-local.sh <command> [args]
#
#   up [--vector]      start SeaweedFS + Fuseki (single TDB2), seed shiro.ini,
#                      create the demo bucket; the neptune adapter, the
#                      invoke_model-compatible embed server, the PutEvents
#                      endpoint and the VKG consumers run as compose services
#                      (same project, ports 8182/8183/8334-8336).
#                      --vector additionally starts OpenSearch (docker profile).
#   down               stop the compose stack; volumes are KEPT (persistent
#                      TDB2 + object data).
#   status             compose ps + endpoint health probes
#   env                print the Engine-side environment for this stack
#   authz-seed         create the native-shaped authorization tables on
#                      ExtendDB (roles/rrm+GSIs/namespaces) and the Keycloak
#                      fixtures (users, group, code+PKCE client), then verify
#                      the PrincipalIndex GSI read-back
#   authz-env          print the entry-side environment (native authorizer +
#                      native API proxy + idempotency + grants table)
#   jdbc-credentials   generate deploy/macos/vs-onto-engine-local/jdbc-credentials.json
#                      (gitignored, mode 600) whose entries carry the
#                      coa:namespace binding tag for the acceptance namespace
#                      (vs-jdbc-source-local task 1.3)
#   engine             run the native ontology Engine FastAPI on 127.0.0.1:8001
#                      (foreground; Ctrl-C stops it)
#   entry              run the ApiGatewayEventAdapter on 127.0.0.1:8337
#                      (foreground; Ctrl-C stops it)
#   secrets            run the Secrets Manager compat endpoint on 127.0.0.1:8339
#                      (foreground; Ctrl-C stops it; one GetSecretValue
#                      self-check at startup)
#   datazone           run the DataZone asset compat endpoint on 127.0.0.1:8340
#                      (foreground; Ctrl-C stops it; assets persist on ExtendDB)
#   data-catalog       run the data catalog endpoint on 127.0.0.1:8341 — the
#                      engine's native GET /api/v1/catalogs/{id} contract
#                      (foreground; Ctrl-C stops it; approved tables only)
#   scan-worker        run the local scan worker (foreground; Ctrl-C stops it):
#                      polls the scan-jobs table and drives the native
#                      discovery + enrichment handlers in the state machine's
#                      status order (vs-jdbc-source-local task 4.1/4.2)
#   sdm-entry          run the dedicated SDM connector entry (VS-SDM-01) on
#                      127.0.0.1:8345 with its Lambda/Athena management
#                      compat endpoint on 127.0.0.1:8343 (foreground; Ctrl-C
#                      stops it). Sources its scan jobs from the dedicated
#                      vs-onto-012-sdm-scan-jobs table (vs-ontology-012 4.2)
#   sdm-worker         run the dedicated SDM scan worker (VS-SDM-02) against
#                      the same dedicated table (foreground; Ctrl-C stops it;
#                      refuses to start when the generic table is shared)
#   secrets-cases      task 2.2: native check_secret_namespace_binding verdicts
#                      against the compat endpoint (bound/unbound/unknown)
#   api-cases          task 1.3 acceptance cases through the entry
#   ...-cases          the Phase-2 case suites (dynamo/storage/events/vector)
#
# Ports are dedicated to this change and never overlap earlier rounds:
#   3035 Fuseki (dataset coa), 8333 SeaweedFS S3, 9333 master,
#   8182 neptune adapter, 8183 embed server, 8334 eventbridge, 8335 vkg
#   consumer, 8336 native vkg, 9200 OpenSearch (profile), 8001 Engine,
#   8337 ApiGatewayEventAdapter entry, 8339 secrets compat, 8340 datazone
#   compat, 8341 data catalog, 15432 jdbc-postgres (vs-jdbc-source-local),
#   8343 SDM Lambda/Athena management compat, 8345 dedicated SDM entry
#   (vs-ontology-012).
# 3031-3034 and 18080 belong to vs-onto01 / vs-console01 and are untouched.
#
# Credentials live in deploy/macos/vs-onto-engine-local/.env (gitignored, generated
# on first run). Object-store credentials are demo-only (SeaweedFS ships with
# auth disabled locally). The Engine and the entry authenticate to ExtendDB
# with the shared AKIAIOSFODNN7EXAMPLE fixture pair, which SeaweedFS accepts
# as-is (any key works while its IAM layer is off).
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="$REPO_ROOT/deploy/macos/vs-onto-engine-local"
COMPOSE_FILE="$DEPLOY_DIR/compose.yaml"
TEMPLATE="$DEPLOY_DIR/fuseki/shiro.ini"
ENV_FILE="$DEPLOY_DIR/.env"
FUSEKI_IMAGE="openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"

PROJECT="coa-vs-onto-engine-local"
STATE_DIR="${COA_VS_ONTO_ENGINE_STATE:-$HOME/.coa-vs-onto-engine-local}"
FUSEKI_PORT="${VS_ONTO_ENGINE_FUSEKI_PORT:-3035}"
S3_PORT="${VS_ONTO_ENGINE_S3_PORT:-8333}"
S3_BUCKET="${VS_ONTO_ENGINE_S3_BUCKET:-coa-ontology-artifacts-local}"
ADAPTER_PORT="${VS_ONTO_ENGINE_ADAPTER_PORT:-8182}"
EMBED_PORT="${VS_ONTO_ENGINE_EMBED_PORT:-8183}"
ENGINE_PORT="${VS_ONTO_ENGINE_ENGINE_PORT:-8001}"
ENTRY_PORT="${VS_ONTO_ENGINE_ENTRY_PORT:-8337}"
PG_PORT="${VS_ONTO_ENGINE_PG_PORT:-15432}"
SECRETS_PORT="${VS_ONTO_ENGINE_SECRETS_PORT:-8339}"
DATAZONE_PORT="${VS_ONTO_ENGINE_DATAZONE_PORT:-8340}"
CATALOG_PORT="${VS_ONTO_ENGINE_CATALOG_PORT:-8341}"
SQS_PORT="${VS_ONTO_ENGINE_SQS_PORT:-8342}"
SDM_MANAGEMENT_PORT="${VS_ONTO_ENGINE_SDM_MANAGEMENT_PORT:-8343}"
SDM_ENTRY_PORT="${VS_ONTO_ENGINE_SDM_ENTRY_PORT:-8345}"
PYTHON="${VS_ONTO_ENGINE_PYTHON:-$REPO_ROOT/.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON=python3

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
note() { printf '      %s\n' "$*"; }

[ -f "$COMPOSE_FILE" ] || fail "compose file not found: $COMPOSE_FILE"
[ -f "$TEMPLATE" ] || fail "shiro template not found: $TEMPLATE"

if [ ! -f "$ENV_FILE" ]; then
  note "no $ENV_FILE; generating random credentials (gitignored)"
  mkdir -p "$DEPLOY_DIR"
  READER="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  DEPLOY_PW="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  TEST_PW="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  PG_PW="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  [ "$READER" != "$DEPLOY_PW" ] || fail "generated identical passwords; rerun"
  umask 177
  printf 'COA_READER_PASSWORD=%s\nCOA_DEPLOY_PASSWORD=%s\nCOA_ONTO_LOCAL_TEST_PASSWORD=%s\nCOA_JDBC_PG_PASSWORD=%s\n' \
    "$READER" "$DEPLOY_PW" "$TEST_PW" "$PG_PW" > "$ENV_FILE"
  umask 022
fi

set -a
# shellcheck disable=SC1090 # path is fixed and operator-owned
. "$ENV_FILE"
set +a
[ -n "${COA_READER_PASSWORD:-}" ] || fail "COA_READER_PASSWORD is empty in $ENV_FILE"
[ -n "${COA_DEPLOY_PASSWORD:-}" ] || fail "COA_DEPLOY_PASSWORD is empty in $ENV_FILE"
if [ -z "${COA_ONTO_LOCAL_TEST_PASSWORD:-}" ]; then
  note "adding COA_ONTO_LOCAL_TEST_PASSWORD to $ENV_FILE (pre-existing file)"
  umask 177
  printf 'COA_ONTO_LOCAL_TEST_PASSWORD=%s\n' \
    "$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)" >> "$ENV_FILE"
  umask 022
  set -a; . "$ENV_FILE"; set +a
fi
if [ -z "${COA_JDBC_PG_PASSWORD:-}" ]; then
  note "adding COA_JDBC_PG_PASSWORD to $ENV_FILE (pre-existing file)"
  umask 177
  printf 'COA_JDBC_PG_PASSWORD=%s\n' \
    "$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)" >> "$ENV_FILE"
  umask 022
  set -a; . "$ENV_FILE"; set +a
fi

RENDER_DIR="$STATE_DIR"
mkdir -p "$RENDER_DIR" || fail "cannot create $RENDER_DIR"
RENDERED="$RENDER_DIR/shiro.ini"

render_shiro() {
  sed \
    -e "s|\${COA_READER_PASSWORD}|$COA_READER_PASSWORD|g" \
    -e "s|\${COA_DEPLOY_PASSWORD}|$COA_DEPLOY_PASSWORD|g" \
    "$TEMPLATE" > "$RENDERED.tmp" || fail "rendering shiro.ini failed"
  if grep -q '\${COA_' "$RENDERED.tmp"; then
    rm -f "$RENDERED.tmp"
    fail "rendered shiro.ini still contains placeholders"
  fi
  chmod 600 "$RENDERED.tmp"
  mv "$RENDERED.tmp" "$RENDERED"
}

compose() {
  docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

seed_shiro() {
  local volume="${PROJECT}_fuseki-coa"
  docker volume create "$volume" >/dev/null 2>&1 || fail "cannot create volume $volume"
  docker run --rm --user 1000:1000 \
    -v "$volume:/fuseki" \
    -v "$RENDERED:/seed/shiro.ini:ro" \
    --entrypoint sh \
    "$FUSEKI_IMAGE" \
    -c 'cp /seed/shiro.ini /fuseki/shiro.ini && chmod 640 /fuseki/shiro.ini' \
    || fail "seeding shiro.ini into $volume failed"
}

create_bucket() {
  # SeaweedFS starts master -> volume -> S3; wait until the S3 API answers.
  local ready=0
  for _ in $(seq 1 30); do
    if curl --noproxy '*' --silent --max-time 2 --output /dev/null "http://127.0.0.1:$S3_PORT/" 2>/dev/null; then
      ready=1; break
    fi
    sleep 1
  done
  [ "$ready" = "1" ] || fail "SeaweedFS S3 API on 127.0.0.1:$S3_PORT did not become ready"
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost' HTTP_PROXY= HTTPS_PROXY= \
    "$PYTHON" - "$S3_PORT" "$S3_BUCKET" <<'PYCODE'
import sys
import boto3
from botocore.config import Config
port, bucket = sys.argv[1], sys.argv[2]
s3 = boto3.client(
    "s3",
    region_name="us-east-1",
    endpoint_url=f"http://127.0.0.1:{port}",
    aws_access_key_id="demo",
    aws_secret_access_key="demo",
    config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2}),
)
try:
    s3.create_bucket(Bucket=bucket)
    print(f"bucket {bucket} created")
except s3.exceptions.BucketAlreadyExists:
    print(f"bucket {bucket} exists (BucketAlreadyExists)")
except s3.exceptions.BucketAlreadyOwnedByYou:
    print(f"bucket {bucket} exists (BucketAlreadyOwnedByYou)")
PYCODE
  [ $? -eq 0 ] || fail "bucket setup failed"
}

wait_postgres() {
  # vs-jdbc-source-local task 1.2: the acceptance database is only usable once
  # the init scripts have run on first boot; pg_isready passes after that.
  local ready=0
  for _ in $(seq 1 30); do
    if compose exec -T jdbc-postgres pg_isready -U pc_app -d pc_insurance >/dev/null 2>&1; then
      ready=1; break
    fi
    sleep 1
  done
  [ "$ready" = "1" ] || fail "jdbc-postgres on 127.0.0.1:$PG_PORT did not become ready"
}

cmd_up() {
  local vector="" rdf=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --vector) vector="--profile vector" ;;
      --rdf) rdf="--profile route-a" ;;
      *) fail "usage: vs-onto-engine-local.sh up [--vector] [--rdf]" ;;
    esac
    shift
  done
  # Docker Compose requires profiles before the subcommand.
  compose $vector $rdf up -d || fail "compose up failed"
  if [ -n "$rdf" ]; then
    render_shiro
    seed_shiro
    compose restart fuseki || fail "fuseki restart failed"
    note "up: route A fuseki=127.0.0.1:$FUSEKI_PORT neptune-adapter=127.0.0.1:$ADAPTER_PORT"
  else
    # Reconcile a previously running route A stack without deleting either volume.
    compose stop neptune-adapter fuseki || fail "cannot stop previous route A services"
    note "up: route B (no Fuseki or Neptune adapter)"
  fi
  create_bucket
  wait_postgres
  note "up: seaweedfs-s3=127.0.0.1:$S3_PORT bucket=$S3_BUCKET"
  note "up: jdbc-postgres=127.0.0.1:$PG_PORT db=pc_insurance"
}

cmd_down() {
  compose down || fail "compose down failed"
  note "containers stopped; volumes kept (persistent TDB2 + objects survive)"
}

cmd_status() {
  compose ps
  for url in \
    "http://127.0.0.1:$FUSEKI_PORT/\$/ping" \
    "http://127.0.0.1:$EMBED_PORT/ping"; do
    code="$(curl --noproxy '*' --silent --output /dev/null --max-time 3 --write-out '%{http_code}' "$url" 2>/dev/null || echo unreachable)"
    note "probe $url -> $code"
  done
  # The adapter only maps POST /sparql and GSP paths; a 404 proves it is serving.
  code="$(curl --noproxy '*' --silent --output /dev/null --max-time 3 --write-out '%{http_code}' "http://127.0.0.1:$ADAPTER_PORT/ping" 2>/dev/null || echo unreachable)"
  note "probe http://127.0.0.1:$ADAPTER_PORT/ping -> $code (404 expected: only mapped paths exist)"
  if compose exec -T jdbc-postgres pg_isready -U pc_app -d pc_insurance >/dev/null 2>&1; then
    note "probe jdbc-postgres 127.0.0.1:$PG_PORT -> ready (db pc_insurance)"
  else
    note "probe jdbc-postgres 127.0.0.1:$PG_PORT -> not ready"
  fi
}

cmd_jdbc_credentials() {
  # vs-jdbc-source-local task 1.3: generate the local credentials file that the
  # Secrets Manager compat endpoint (group 2) serves. Gitignored; each entry
  # binds to the acceptance namespace via the native binding tag. The password
  # is the COA_JDBC_PG_PASSWORD from .env — the same secret the jdbc-postgres
  # container was initialized with. The second entry deliberately carries a
  # wrong password so task 4.3's auth-failure case can prove the scan marks
  # the job FAILED (it is a fixture value, not a real credential). The third
  # entry carries the real password under a distinct ARN because the native
  # create route allows one secret per host/port/engine per namespace — the
  # unreachable-host case must not collide with the healthy sources' secret.
  local file="$DEPLOY_DIR/jdbc-credentials.json"
  local ns="${VS_ONTO_ENGINE_JDBC_NAMESPACE:-33333333-3333-4333-8333-333333333333}"
  [ -n "${COA_JDBC_PG_PASSWORD:-}" ] || fail "COA_JDBC_PG_PASSWORD missing in $ENV_FILE"
  COA_JDBC_PG_PASSWORD="$COA_JDBC_PG_PASSWORD" \
  COA_JDBC_CREDENTIALS_FILE="$file" \
  COA_JDBC_NAMESPACE="$ns" \
    "$PYTHON" - <<'PYCODE'
import json
import os

doc = {
    "version": 1,
    "secrets": [
        {
            "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01",
            "username": "pc_app",
            "password": os.environ["COA_JDBC_PG_PASSWORD"],
            "tags": {"coa:namespace": os.environ["COA_JDBC_NAMESPACE"]},
        },
        {
            "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-badpass-L0cal01",
            "username": "pc_app",
            "password": "vsjdbc-auth-failure-fixture-not-a-real-password",
            "tags": {"coa:namespace": os.environ["COA_JDBC_NAMESPACE"]},
        },
        {
            "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-unreach-L0cal01",
            "username": "pc_app",
            "password": os.environ["COA_JDBC_PG_PASSWORD"],
            "tags": {"coa:namespace": os.environ["COA_JDBC_NAMESPACE"]},
        },
    ],
}
with open(os.environ["COA_JDBC_CREDENTIALS_FILE"], "w") as f:
    json.dump(doc, f, indent=2)
    f.write("\n")
PYCODE
  [ $? -eq 0 ] || fail "writing $file failed"
  chmod 600 "$file"
  local perms
  perms="$(stat -f '%Lp' "$file" 2>/dev/null || stat -c '%a' "$file" 2>/dev/null)"
  [ "$perms" = "600" ] || fail "$file has mode $perms; refusing (must be 600)"
  note "jdbc-credentials: wrote $file (mode 600)"
  note "jdbc-credentials: entry bound to namespace $ns via tag coa:namespace"
}

cmd_env() {
  cat <<EOF
AWS_ENDPOINT_URL_DYNAMODB=http://127.0.0.1:18080
DYNAMODB_TABLE=vs-onto-engine-local-ontology
IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency
DYNAMODB_REGION=us-east-1
AWS_DEFAULT_REGION=us-east-1
AWS_REGION=us-east-1
AWS_ACCESS_KEY_ID=demo
AWS_SECRET_ACCESS_KEY=demo
AWS_EC2_METADATA_DISABLED=true
ONTOLOGY_ARTIFACTS_BUCKET=$S3_BUCKET
AWS_ENDPOINT_URL_S3=http://127.0.0.1:$S3_PORT
AWS_ENDPOINT_URL_BEDROCK_RUNTIME=http://127.0.0.1:$EMBED_PORT
AWS_ENDPOINT_URL_EVENTBRIDGE=http://127.0.0.1:8334
BEDROCK_EMBED_MODEL_ID=local.demo-embed-v1
BEDROCK_EMBED_DIMENSIONS=1024
WORKBENCH_BACKEND=opensearch_neptune
NDB_ENDPOINT=http://127.0.0.1:$ADAPTER_PORT
NDB_IAM_AUTH=false
NDB_REGION=us-east-1
OSS_ENDPOINT=http://127.0.0.1:9200
OSS_REGION=us-east-1
OSS_DIMENSIONS=1024
NO_PROXY=127.0.0.1,localhost
no_proxy=127.0.0.1,localhost
EOF
  # vs-ontology-012 route B: the reader processes resolve the engine's ACTIVE
  # row from the same table and release root (see the TTL_DEPLOY_ENV gate).
  if [ "${VS_ONTO_ENGINE_TTL_DEPLOY:-0}" = "1" ]; then
    cat <<EOF
COA_TTL_RELEASE_ROOT=$STATE_DIR/ttl-releases
COA_TTL_READER_VERIFY_URLS=$TTL_READER_VERIFY_URLS
SDM_BINDING_MANIFEST=$TTL_BINDING_MANIFEST
EOF
  fi
  # vs-ontology-016: the Explorer backend follows its own gate, so a caller that
  # sources this env reaches the same reader the engine process serves.
  if [ "${VS_ONTO_ENGINE_EXPLORER:-0}" = "1" ]; then
    cat <<EOF
COA_EXPLORER_BACKEND=active_ttl
EOF
  fi
}

# ExtendDB fixture pair; the native clients use it for every phase-2 endpoint
# (SeaweedFS accepts any key while its IAM layer is off locally).
# AWS_ENDPOINT_URL_DYNAMODB is included unconditionally: without it the native
# clients silently hit real AWS DynamoDB and fail auth there.
EXTENDDB_ENV=(
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost'
  HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy=
  AWS_EC2_METADATA_DISABLED=true
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1
  AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE
  AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY
  AWS_ENDPOINT_URL_DYNAMODB="${VS_ONTO_ENGINE_DDB_ENDPOINT:-http://127.0.0.1:18080}"
)

# vs-jdbc-source-local task 2.2: attach to any process that calls Secrets
# Manager or STS (the entry once SourceRoutes is on, the scan worker). The
# boto3 service-level endpoint env vars redirect those clients; credentials
# come from the generated, gitignored file the compat endpoint serves.
SECRETS_ENV=(
  AWS_ENDPOINT_URL_SECRETS_MANAGER="http://127.0.0.1:$SECRETS_PORT"
  AWS_ENDPOINT_URL_STS="http://127.0.0.1:$SECRETS_PORT"
  JDBC_CREDENTIALS_FILE="$DEPLOY_DIR/jdbc-credentials.json"
)

# vs-jdbc-source-local task 4.4: attach to any process that reads native table
# records through a boto3 datazone client (the scan worker's metadata_writer
# step; the sources handler's table routes). The assets themselves persist on
# ExtendDB (DATAZONE_ASSETS_TABLE), served by the `datazone` endpoint process.
DATAZONE_ENV=(
  AWS_ENDPOINT_URL_DATAZONE="http://127.0.0.1:$DATAZONE_PORT"
  SMUS_DOMAIN_ID="${VS_ONTO_ENGINE_DATAZONE_DOMAIN:-coa-local-domain}"
)

# vs-native-namespace-identity control-plane group (its task 2.1): OFF by
# default — without VS_ONTO_ENGINE_CP_ROUTES=1 the entry is the ontology-only
# assembly. When enabled it binds the native namespace/roles/grants routes,
# and the entry process serves the stateless DataZone/SSM compat listener on
# 8338 that native namespace creation needs (AWS_ENDPOINT_URL_DATAZONE/SSM).
if [ "${VS_ONTO_ENGINE_CP_ROUTES:-}" = "1" ]; then
  CP_ENV=(
    CONTROL_PLANE_ROUTES=1
    ALLOWED_ORIGIN="${VS_ONTO_ENGINE_CP_ORIGIN:-http://127.0.0.1:5173}"
    NAMESPACES_TABLE=vs-onto-engine-local-namespaces
    ROLES_TABLE=vs-onto-engine-local-roles
    RESOURCE_ROLE_MAPPINGS_TABLE=vs-onto-engine-local-rrm
    IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency
    DATAZONE_DOMAIN_ID="${VS_ONTO_ENGINE_DATAZONE_DOMAIN:-coa-local-domain}"
    PROJECT_ACCESS_ROLE_ARN_SSM="/coa-local/namespace/project-access-role-arn"
    NNI_PROJECT_ACCESS_ROLE_ARN="arn:aws:iam::000000000000:role/coa-local-project-access"
    RESOURCE_PREFIX="${VS_ONTO_ENGINE_RESOURCE_PREFIX:-vs-onto-engine-local-}"
    AWS_ENDPOINT_URL_DATAZONE="http://127.0.0.1:8338"
    AWS_ENDPOINT_URL_SSM="http://127.0.0.1:8338"
    NNI_COMPAT_PORT=8338
  )
else
  CP_ENV=()
fi

# vs-jdbc-source-local sources group (task 3.2): OFF by default — without
# VS_ONTO_ENGINE_SOURCES_ROUTES=1 the entry never binds the native sources
# templates. When enabled it passes the sources handler's module-level env
# (its tables and bucket live on the same ExtendDB/SeaweedFS as the rest of
# the assembly). SCAN_QUEUE_URL stays unset, so scan enqueues are record-only
# until the scan worker task lands; Secrets Manager/STS pointing rides on the
# SECRETS_ENV block below and must be running before sources calls. The
# datazone client env (task 4.4) points asset reads/writes AND the namespace
# flow's project ops at the dedicated 8340 endpoint — with CP_ROUTES also on
# this entry value wins (env processes the last assignment), SSM stays 8338.
# SMUS_DOMAIN_ID backs the table routes' reader (ListTables/GetTable read
# assets through a datazone client keyed by the same domain id the worker
# writes under).
if [ "${VS_ONTO_ENGINE_SOURCES_ROUTES:-}" = "1" ]; then
  SOURCES_ENV=(
    SOURCES_ROUTES=1
    SOURCES_TABLE=vs-onto-engine-local-sources
    SOURCE_SCAN_JOBS_TABLE=vs-onto-engine-local-source-scan-jobs
    NAMESPACES_TABLE=vs-onto-engine-local-namespaces
    IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency
    BUCKET_NAME="$S3_BUCKET"
    RESOURCE_PREFIX="${VS_ONTO_ENGINE_RESOURCE_PREFIX:-vs-onto-engine-local-}"
    SMUS_DOMAIN_ID="${VS_ONTO_ENGINE_DATAZONE_DOMAIN:-coa-local-domain}"
    AWS_ENDPOINT_URL_DATAZONE="http://127.0.0.1:$DATAZONE_PORT"
  )
else
  SOURCES_ENV=()
fi

# vs-ontology-012 (4.1): OFF by default — without VS_ONTO_ENGINE_SDM_DISPATCH=1
# the entry binds the plain native sources group. When enabled the same
# sources templates dispatch through the SDM routing wrapper, which forwards
# CUSTOM_CONNECTOR operations (create bodies carrying
# customConnectorConfiguration; per-source operations on rows stored as
# CUSTOM_CONNECTOR) to the dedicated SDM entry and leaves every other source
# on the native path. The wrapper imports the SDM connector package, so the
# entry PYTHONPATH gains deploy/shared/sdm-connector; SDM_DISPATCH_ENTRY names that
# entry's base URL (the sdm-entry command's 8345 listener). With the entry
# unreachable the wrapper answers 502 — it never falls back to the native
# handler, whose generic scan-job table would strand SDM jobs.
SDM_DISPATCH_ENTRY_URL="${VS_ONTO_ENGINE_SDM_ENTRY:-http://127.0.0.1:$SDM_ENTRY_PORT}"
if [ "${VS_ONTO_ENGINE_SDM_DISPATCH:-0}" = "1" ]; then
  SDM_DISPATCH_ENV=(
    SDM_DISPATCH=1
    SDM_DISPATCH_ENTRY="$SDM_DISPATCH_ENTRY_URL"
    PYTHONPATH="$DEPLOY_DIR/os_compat:$REPO_ROOT/deploy/shared/sdm-connector"
  )
else
  SDM_DISPATCH_ENV=()
fi

# vs-jdbc-source-local data catalog group (task 5.3): OFF by default — without
# VS_ONTO_ENGINE_DATA_CATALOG=1 the engine command stays byte-for-byte the
# native assembly and catalog reads use the native DATA_CATALOG_URL default.
# When enabled the engine's induction reads approved tables from the `catalog`
# endpoint (which must be running); CATALOG_SOURCE keeps its native `http`
# default, so only the URL is injected.
if [ "${VS_ONTO_ENGINE_DATA_CATALOG:-}" = "1" ]; then
  CATALOG_ENV=(
    DATA_CATALOG_URL="http://127.0.0.1:$CATALOG_PORT"
  )
else
  CATALOG_ENV=()
fi

# vs-jdbc-bulk-review: OFF by default — without VS_ONTO_ENGINE_BULK_REVIEW=1 the
# entry keeps REVIEW_QUEUE_URL unset (native 500 on Approve/Reject source). When
# enabled the entry publishes to a loopback SQS-compatible queue on 8342, and
# the bulk-review-worker command runs the UNMODIFIED native bulk review handler.
BULK_REVIEW_QUEUE_URL="http://127.0.0.1:$SQS_PORT/000000000000/vs-onto-engine-local-bulk-review"
BULK_REVIEW_SQS_ENDPOINT="http://127.0.0.1:$SQS_PORT"
if [ "${VS_ONTO_ENGINE_BULK_REVIEW:-0}" = "1" ]; then
  BULK_REVIEW_ENV=(
    REVIEW_QUEUE_URL="$BULK_REVIEW_QUEUE_URL"
    AWS_ENDPOINT_URL_SQS="$BULK_REVIEW_SQS_ENDPOINT"
  )
else
  BULK_REVIEW_ENV=()
fi

# vs-ontology-012 route B: OFF by default — without VS_ONTO_ENGINE_TTL_DEPLOY=1
# the engine keeps its graph deployment backend and every reader keeps its
# pre-012 discovery source. When enabled the engine runs without a graph store
# (WORKBENCH_BACKEND=ttl_only: induction and versions serve from TTL release
# artifacts, graph calls fail loudly), commits releases under the stack's TTL
# release root and its readers resolve the ACTIVE row per request
# (COA_TTL_RELEASE_ROOT, the same DYNAMODB_TABLE as the engine). The builder
# imports the SDM connector package, so the entry PYTHONPATH gains
# deploy/shared/sdm-connector; SDM_BINDING_MANIFEST must point at the namespace's
# reviewed binding manifest, produced by the SDM acceptance flow. The reader
# verify URLs name the loopback sql_serve and MCP deploy-verify endpoints.
TTL_READER_VERIFY_URLS="${VS_ONTO_ENGINE_TTL_READERS:-http://127.0.0.1:18892,http://127.0.0.1:8000}"
TTL_BINDING_MANIFEST="${VS_ONTO_ENGINE_SDM_BINDING_MANIFEST:-$STATE_DIR/sdm-binding-manifest.json}"
if [ "${VS_ONTO_ENGINE_TTL_DEPLOY:-0}" = "1" ]; then
  TTL_DEPLOY_ENV=(
    ONTOLOGY_DEPLOY_BACKEND=ttl
    WORKBENCH_BACKEND=ttl_only
    COA_TTL_RELEASE_ROOT="$STATE_DIR/ttl-releases"
    COA_TTL_MANIFEST_BUILDER=sdm_connector.ttl_release_builder:build_engine_release
    COA_TTL_READER_VERIFY_URLS="$TTL_READER_VERIFY_URLS"
    SDM_BINDING_MANIFEST="$TTL_BINDING_MANIFEST"
    PYTHONPATH="$DEPLOY_DIR/os_compat:$REPO_ROOT/deploy/shared/sdm-connector"
  )
else
  TTL_DEPLOY_ENV=()
fi

# vs-ontology-016: OFF by default — without VS_ONTO_ENGINE_EXPLORER=1 the engine
# answers every /graph read from its configured backend, so a route B stack keeps
# refusing them. When enabled the engine serves the Explorer's list, search and
# overview reads from the namespace's ACTIVE TTL release: read-only, one verified
# snapshot per request, no graph store constructed, writes still refusing and the
# process still reporting itself graph-less. It needs the route B deployment
# above; the engine refuses to start on any other combination.
if [ "${VS_ONTO_ENGINE_EXPLORER:-0}" = "1" ]; then
  [ "${VS_ONTO_ENGINE_TTL_DEPLOY:-0}" = "1" ] ||
    fail "VS_ONTO_ENGINE_EXPLORER=1 needs VS_ONTO_ENGINE_TTL_DEPLOY=1"
  EXPLORER_ENV=(COA_EXPLORER_BACKEND=active_ttl)
else
  EXPLORER_ENV=()
fi

# vs-ontology-012 (4.2): the dedicated SDM scan-task table and connector
# catalog table are separate from the generic assembly's (task-table
# isolation is re-checked at sdm-worker startup), and every Lambda/Athena
# SDK call from the SDM entry, its worker and the driver points at the
# dedicated entry's in-process management endpoint — never at AWS.
SDM_REGISTRY_FILE="${VS_ONTO_ENGINE_SDM_REGISTRY:-/tmp/onto012/sdm-registry.json}"
SDM_MANIFEST_FILE="${VS_ONTO_ENGINE_SDM_MANIFEST:-/tmp/onto012/manifest.json}"
SDM_CREDENTIALS_FILE="${VS_ONTO_ENGINE_SDM_CREDENTIALS:-$HOME/.config/coa/regression/sdm/credentials.env}"
SDM_ENV=(
  RESOURCE_PREFIX="${VS_ONTO_ENGINE_RESOURCE_PREFIX:-vs-onto-engine-local-}"
  SOURCES_TABLE=vs-onto-engine-local-sources
  SOURCE_SCAN_JOBS_TABLE=vs-onto-012-sdm-scan-jobs
  GENERIC_SOURCE_SCAN_JOBS_TABLE=vs-onto-engine-local-source-scan-jobs
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces
  IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency
  BUCKET_NAME="$S3_BUCKET"
  SMUS_DOMAIN_ID="${VS_ONTO_ENGINE_DATAZONE_DOMAIN:-coa-local-domain}"
  SDM_CONNECTOR_REGISTRY="$SDM_REGISTRY_FILE"
  SDM_CONNECTOR_CATALOGS_TABLE=vs-onto-012-sdm-connector-catalogs
  SDM_VERSION_MANIFEST="$SDM_MANIFEST_FILE"
  AWS_ENDPOINT_URL_LAMBDA="http://127.0.0.1:$SDM_MANAGEMENT_PORT"
  AWS_ENDPOINT_URL_ATHENA="http://127.0.0.1:$SDM_MANAGEMENT_PORT"
  AWS_ENDPOINT_URL_DATAZONE="http://127.0.0.1:$DATAZONE_PORT"
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT"
)

cmd_authz_seed() {
  # tasks 1.3/1.4 configuration step: native authorization tables on ExtendDB
  # + Keycloak fixtures, verified via PrincipalIndex read-back.
  env "${EXTENDDB_ENV[@]}" \
  COA_KEYCLOAK_BASE="http://127.0.0.1:8081" \
  COA_VS_ONTO_DDB_ENDPOINT="${VS_ONTO_ENGINE_DDB_ENDPOINT:-http://127.0.0.1:18080}" \
  COA_ONTO_LOCAL_TEST_PASSWORD="$COA_ONTO_LOCAL_TEST_PASSWORD" \
  COA_VS_ONTO_ENGINE_STATE="$STATE_DIR" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/seed_authz.py"
}

cmd_cp_seed() {
  # vs-native-namespace-identity task 1.2: on top of authz-seed, verify the
  # native role layout, upsert the initial platform-admin grant and create the
  # coa-native-web Keycloak client + three dedicated users. Roles/namespaces/
  # grants beyond the admin bootstrap stay native-UI-created.
  env "${EXTENDDB_ENV[@]}" \
  COA_KEYCLOAK_BASE="http://127.0.0.1:8081" \
  COA_NNI_WEB_ORIGIN="${COA_NNI_WEB_ORIGIN:-http://127.0.0.1:5173}" \
  COA_NNI_TEST_PASSWORD="${COA_NNI_TEST_PASSWORD:-$COA_ONTO_LOCAL_TEST_PASSWORD}" \
  uv run python "$REPO_ROOT/scripts/vs-native-namespace-identity/seed_control_plane.py"
}

cmd_authz_env() {
  # The entry process needs the authorizer's native env (issuer/JWKS, role
  # tables, namespaces table) AND the proxy's native env (engine endpoint,
  # idempotency, grants table). Values mirror the native Lambda configuration
  # in infra/lib/stacks/services/api-stack.ts.
  cat <<EOF
JWKS_ISSUER=http://127.0.0.1:8081/realms/coa-local-test
JWKS_URI=http://127.0.0.1:8081/realms/coa-local-test/protocol/openid-connect/certs
CLIENT_ID=coa-local-api
GROUP_CLAIM_NAME=groups
AWS_REGION=us-east-1
AWS_DEFAULT_REGION=us-east-1
AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE
AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY
AWS_EC2_METADATA_DISABLED=true
AWS_ENDPOINT_URL_DYNAMODB=http://127.0.0.1:18080
RESOURCE_ROLE_MAPPINGS_TABLE_NAME=vs-onto-engine-local-rrm
ROLES_TABLE_NAME=vs-onto-engine-local-roles
NAMESPACES_TABLE_NAME=vs-onto-engine-local-namespaces
RRM_TABLE_NAME=vs-onto-engine-local-rrm
IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency
ONTOLOGY_ENGINE_ENDPOINT=http://127.0.0.1:$ENGINE_PORT
API_ENTRY_HOST=127.0.0.1
API_ENTRY_PORT=$ENTRY_PORT
LOG_LEVEL=INFO
NO_PROXY=127.0.0.1,localhost
no_proxy=127.0.0.1,localhost
EOF
}

cmd_engine() {
  # The native Engine FastAPI exactly as the ECS task runs it (uvicorn,
  # opensearch_neptune backend), pointed at this stack's compatible services.
  # Fails fast at startup when a dependency is missing (build_stores runs on
  # import), matching the native readiness behavior.
  # vs-console-induce-prefix-reuse: VS_ONTO_ENGINE_PREFIX_BINDING=1 serves the
  # same native app through ontology_prefix_bootstrap.py, which injects the
  # dispatch/accept prefix guards into the native modules BEFORE the app is
  # imported, then runs uvicorn on it. Without the flag the native command is
  # unchanged (the bootstrap module is never imported).
  local prefix_binding_env=()
  local engine_target=(uvicorn coa_ontology.main:app --host 127.0.0.1 --port "$ENGINE_PORT")
  if [ "${VS_ONTO_ENGINE_PREFIX_BINDING:-0}" = "1" ]; then
    prefix_binding_env=(ENGINE_PORT="$ENGINE_PORT" UVICORN_LOG_LEVEL=INFO)
    engine_target=(python "$DEPLOY_DIR/ontology_prefix_bootstrap.py")
  fi
  env "${EXTENDDB_ENV[@]}" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  DYNAMODB_REGION=us-east-1 \
  ONTOLOGY_ARTIFACTS_BUCKET="$S3_BUCKET" \
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT" \
  AWS_ENDPOINT_URL_BEDROCK_RUNTIME="http://127.0.0.1:$EMBED_PORT" \
  AWS_ENDPOINT_URL_EVENTBRIDGE="http://127.0.0.1:8334" \
  BEDROCK_EMBED_MODEL_ID=local.demo-embed-v1 \
  BEDROCK_EMBED_DIMENSIONS=1024 \
  WORKBENCH_BACKEND=opensearch_neptune \
  NDB_ENDPOINT="http://127.0.0.1:$ADAPTER_PORT" \
  NDB_IAM_AUTH=false \
  NDB_REGION=us-east-1 \
  NDB_TIMEOUT=30 \
  OSS_ENDPOINT="http://127.0.0.1:9200" \
  OSS_REGION=us-east-1 \
  OSS_DIMENSIONS=1024 \
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces \
  INDUCE_OUTPUT_DIR="$STATE_DIR/engine-output" \
  PYTHONPATH="$DEPLOY_DIR/os_compat" \
  OSS_INSECURE=true \
  LOG_LEVEL=INFO \
  ${CATALOG_ENV[@]:+"${CATALOG_ENV[@]}"} \
  ${prefix_binding_env[@]:+"${prefix_binding_env[@]}"} \
  ${TTL_DEPLOY_ENV[@]:+"${TTL_DEPLOY_ENV[@]}"} \
  ${EXPLORER_ENV[@]:+"${EXPLORER_ENV[@]}"} \
  uv run "${engine_target[@]}"
}

cmd_entry() {
  # The ApiGatewayEventAdapter: local HTTP -> native authorizer + proxy
  # handlers (same process) -> Engine. Foreground on purpose: Ctrl-C is the
  # operator's stop, no daemon to clean up.
  # vs-native-namespace-identity: pass VS_ONTO_ENGINE_CP_ROUTES=1 to also bind
  # the native control-plane route group (namespaces/roles/grants/principals)
  # and the in-process DataZone/SSM compat listener. Without it the entry is
  # byte-for-byte the ontology-only assembly.
  # vs-jdbc-source-local: pass VS_ONTO_ENGINE_SOURCES_ROUTES=1 to also bind
  # the native sources route group (data sources). Credentials resolution on
  # the create path needs the secrets endpoint started first (secrets).
  # vs-jdbc-credential-alias: VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1 enables blank
  # or short JDBC credential completion from the local credentials file.
  # vs-jdbc-bulk-review: VS_ONTO_ENGINE_BULK_REVIEW=1 points the native bulk
  # review enqueue at the loopback SQS-compatible endpoint (sqs command).
  # vs-local-inducible-source-projection: VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1
  # projects fully table-reviewed PENDING_REVIEW database sources as APPROVED
  # in the sources LIST response (read-only; needs SOURCES_ROUTES=1).
  # vs-console-induce-prefix-reuse: VS_ONTO_ENGINE_PREFIX_BINDING=1 also binds
  # the ontology-prefix route group (GET/PUT namespace prefix confirmation +
  # the induce-dialog read) and passes the engine table for the pre-confirm
  # checks. The same flag must be set when starting `engine`, whose bootstrap
  # then injects the engine-side guards — the entry cannot see the engine's
  # process env, so the script couples the two halves by construction.
  # vs-ontology-012 (4.1): pass VS_ONTO_ENGINE_SDM_DISPATCH=1 to route
  # CUSTOM_CONNECTOR source operations to the dedicated SDM entry (start
  # `sdm-entry` first; the wrapper relays Authorization and answers 502
  # without native fallback when it is down).
  local credential_alias_env=()
  if [ "${VS_ONTO_ENGINE_CREDENTIAL_ALIAS:-0}" = "1" ]; then
    credential_alias_env=(CREDENTIAL_ALIAS=1)
  fi
  local inducible_projection_env=()
  if [ "${VS_ONTO_ENGINE_INDUCIBLE_PROJECTION:-0}" = "1" ]; then
    inducible_projection_env=(INDUCIBLE_PROJECTION=1)
  fi
  local prefix_routes_env=()
  if [ "${VS_ONTO_ENGINE_PREFIX_BINDING:-0}" = "1" ]; then
    prefix_routes_env=(
      ONTOLOGY_PREFIX_ROUTES=1
      NAMESPACES_TABLE=vs-onto-engine-local-namespaces
      DYNAMODB_TABLE=vs-onto-engine-local-ontology
    )
  fi
  env "${EXTENDDB_ENV[@]}" \
  JWKS_ISSUER="http://127.0.0.1:8081/realms/coa-local-test" \
  JWKS_URI="http://127.0.0.1:8081/realms/coa-local-test/protocol/openid-connect/certs" \
  CLIENT_ID=coa-local-api \
  GROUP_CLAIM_NAME=groups \
  RESOURCE_ROLE_MAPPINGS_TABLE_NAME=vs-onto-engine-local-rrm \
  ROLES_TABLE_NAME=vs-onto-engine-local-roles \
  NAMESPACES_TABLE_NAME=vs-onto-engine-local-namespaces \
  RRM_TABLE_NAME=vs-onto-engine-local-rrm \
  IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency \
  ONTOLOGY_ENGINE_ENDPOINT="http://127.0.0.1:$ENGINE_PORT" \
  API_ENTRY_HOST=127.0.0.1 \
  API_ENTRY_PORT="$ENTRY_PORT" \
  ALLOWED_ORIGIN="${VS_ONTO_ENGINE_ORIGIN:-http://127.0.0.1:5173}" \
  ROLES_CACHE_TTL_SECONDS="${VS_ONTO_ENGINE_ROLES_CACHE_TTL:-1}" \
  LOG_LEVEL=INFO \
  ${CP_ENV[@]:+"${CP_ENV[@]}"} \
  ${SECRETS_ENV[@]:+"${SECRETS_ENV[@]}"} \
  ${SOURCES_ENV[@]:+"${SOURCES_ENV[@]}"} \
  ${credential_alias_env[@]:+"${credential_alias_env[@]}"} \
  ${inducible_projection_env[@]:+"${inducible_projection_env[@]}"} \
  ${prefix_routes_env[@]:+"${prefix_routes_env[@]}"} \
  ${BULK_REVIEW_ENV[@]:+"${BULK_REVIEW_ENV[@]}"} \
  ${SDM_DISPATCH_ENV[@]:+"${SDM_DISPATCH_ENV[@]}"} \
  uv run python "$DEPLOY_DIR/api_entry.py"
}

cmd_secrets() {
  # vs-jdbc-source-local task 2.2: serve the Secrets Manager compat endpoint
  # (foreground; Ctrl-C stops it). One wire-level GetSecretValue self-check
  # runs at startup and the process exits non-zero when it fails.
  local file="$DEPLOY_DIR/jdbc-credentials.json"
  [ -f "$file" ] || fail "$file missing; run: vs-onto-engine-local.sh jdbc-credentials"
  env "${EXTENDDB_ENV[@]}" \
  "${SECRETS_ENV[@]}" \
  SECRETS_ENDPOINT_HOST=127.0.0.1 \
  SECRETS_ENDPOINT_PORT="$SECRETS_PORT" \
  uv run python "$DEPLOY_DIR/secrets_endpoint.py"
}

cmd_secrets_cases() {
  # vs-jdbc-source-local task 2.2: spawn the compat endpoint on an ephemeral
  # port and assert the native binding verdicts (bound/unbound/unknown ARN/
  # no-secret) plus the STS-resolved deployment account.
  env "${EXTENDDB_ENV[@]}" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_secrets_binding.py"
}

cmd_datazone() {
  # vs-jdbc-source-local task 4.4: serve the DataZone asset compat endpoint
  # (foreground; Ctrl-C stops it). ensure_table + one wire self-check run at
  # startup; the process exits non-zero when the self-check fails. The sources
  # entry and the scan worker point their datazone clients here via
  # AWS_ENDPOINT_URL_DATAZONE (see SOURCES_ENV / DATAZONE_ENV).
  env "${EXTENDDB_ENV[@]}" \
  DATAZONE_ENDPOINT_HOST=127.0.0.1 \
  DATAZONE_ENDPOINT_PORT="$DATAZONE_PORT" \
  DATAZONE_ASSETS_TABLE=vs-onto-engine-local-datazone-assets \
  uv run python "$DEPLOY_DIR/datazone_endpoint.py"
}

cmd_data_catalog() {
  # vs-jdbc-source-local task 5.2/5.3: serve the engine's native catalog
  # contract, GET /api/v1/catalogs/{datasourceId} (foreground; Ctrl-C stops
  # it). Approved tables come through the native asset reader pointed at the
  # `datazone` endpoint and the sources table lives on ExtendDB, so both must
  # be running; the startup self-check exits non-zero when either is
  # unreachable. Only tables whose review status is APPROVED are delivered.
  env "${EXTENDDB_ENV[@]}" \
  "${DATAZONE_ENV[@]}" \
  SOURCES_TABLE=vs-onto-engine-local-sources \
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces \
  DATA_CATALOG_HOST=127.0.0.1 \
  DATA_CATALOG_PORT="$CATALOG_PORT" \
  LOG_LEVEL=INFO \
  uv run python "$DEPLOY_DIR/data_catalog_endpoint.py"
}

cmd_scan_worker() {
  # vs-jdbc-source-local tasks 4.1/4.2: the local scan worker replacing SQS +
  # Step Functions (foreground; Ctrl-C stops it). Polls the scan-jobs table
  # and drives the UNMODIFIED native handlers: the pg8000/scramp overlay is
  # the same driver set the native sources Lambda installs from
  # packages/sources/requirements.txt (the dialects import them lazily per
  # engine). Requires: compose up (ExtendDB + jdbc-postgres), secrets, and
  # datazone running; RESCAN_REVIEW_NEEDED and friends ride the env block.
  env "${EXTENDDB_ENV[@]}" \
  "${SECRETS_ENV[@]}" \
  "${DATAZONE_ENV[@]}" \
  RESOURCE_PREFIX="${VS_ONTO_ENGINE_RESOURCE_PREFIX:-vs-onto-engine-local-}" \
  SOURCES_TABLE=vs-onto-engine-local-sources \
  SOURCE_SCAN_JOBS_TABLE=vs-onto-engine-local-source-scan-jobs \
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces \
  LOG_LEVEL=INFO \
  uv run --with "pg8000>=1.31.5" --with "scramp<1.5" python "$DEPLOY_DIR/scan_worker.py"
}

cmd_sdm_entry() {
  # vs-ontology-012 (4.1): the dedicated SDM connector entry (VS-SDM-01)
  # behind the console's dispatch (foreground; Ctrl-C stops it). Serves the
  # sources templates through the trusted-binding guard AFTER the same native
  # authorizer the generic entry runs, and hosts the Lambda/Athena management
  # compat endpoint in-process; its scan jobs land in the dedicated table
  # named by SDM_ENV. Requires: compose up (ExtendDB), datazone, secrets,
  # Keycloak, the engine, and the trusted registry file.
  [ -f "$SDM_REGISTRY_FILE" ] || fail "trusted registry missing: $SDM_REGISTRY_FILE"
  [ -f "$SDM_CREDENTIALS_FILE" ] || fail "SDM credentials file missing: $SDM_CREDENTIALS_FILE"
  # 013 域验证在创建/更新时做真实读，需要元数据凭据；与 worker 同源装配。
  SDM_CREDENTIAL_SDM_METADATA="$(sed -n 's/^SDM_METADATA_BEARER=//p' "$SDM_CREDENTIALS_FILE" | tr -d '"' | sed 's/^Bearer //')" \
  SDM_CREDENTIAL_SDM_QUERY="$(sed -n 's/^SDM_QUERY_BEARER=//p' "$SDM_CREDENTIALS_FILE" | tr -d '"' | sed 's/^Bearer //')" \
  SCAN_QUEUE_URL="http://127.0.0.1:$SQS_PORT/000000000000/vs-onto-engine-local-scan" \
  AWS_ENDPOINT_URL_SQS="http://127.0.0.1:$SQS_PORT" \
  env "${EXTENDDB_ENV[@]}" \
  "${BULK_REVIEW_ENV[@]}" \
  "${SECRETS_ENV[@]}" \
  "${SDM_ENV[@]}" \
  JWKS_ISSUER="http://127.0.0.1:8081/realms/coa-local-test" \
  JWKS_URI="http://127.0.0.1:8081/realms/coa-local-test/protocol/openid-connect/certs" \
  CLIENT_ID=coa-local-api \
  GROUP_CLAIM_NAME=groups \
  RESOURCE_ROLE_MAPPINGS_TABLE_NAME=vs-onto-engine-local-rrm \
  ROLES_TABLE_NAME=vs-onto-engine-local-roles \
  NAMESPACES_TABLE_NAME=vs-onto-engine-local-namespaces \
  RRM_TABLE_NAME=vs-onto-engine-local-rrm \
  ONTOLOGY_ENGINE_ENDPOINT="http://127.0.0.1:$ENGINE_PORT" \
  API_ENTRY_HOST=127.0.0.1 \
  API_ENTRY_PORT="$SDM_ENTRY_PORT" \
  ALLOWED_ORIGIN="${VS_ONTO_ENGINE_ORIGIN:-http://127.0.0.1:5173}" \
  SDM_MANAGEMENT_PORT="$SDM_MANAGEMENT_PORT" \
  LOG_LEVEL=INFO \
  PYTHONPATH="$DEPLOY_DIR/os_compat:$REPO_ROOT/deploy/shared/sdm-connector" \
  uv run python "$REPO_ROOT/deploy/shared/sdm-connector/sdm_connector/entry.py"
}

cmd_sdm_worker() {
  # vs-ontology-012 (4.2): the dedicated SDM scan worker (VS-SDM-02, EP2)
  # consuming ONLY the dedicated scan-task table, with the in-process SDM
  # connector registered at startup (foreground; Ctrl-C stops it; SIGTERM
  # drains the in-flight job). Refuses to start when the generic table is
  # shared or missing. Discovery reads the real SDM metadata endpoint with
  # the metadata bearer from the credentials file; zero business rows are
  # read at scan time.
  [ -f "$SDM_REGISTRY_FILE" ] || fail "trusted registry missing: $SDM_REGISTRY_FILE"
  [ -f "$SDM_CREDENTIALS_FILE" ] || fail "SDM credentials file missing: $SDM_CREDENTIALS_FILE"
  SDM_CREDENTIAL_SDM_METADATA="$(sed -n 's/^SDM_METADATA_BEARER=//p' "$SDM_CREDENTIALS_FILE" | tr -d '"' | sed 's/^Bearer //')" \
  SDM_CREDENTIAL_SDM_QUERY="$(sed -n 's/^SDM_QUERY_BEARER=//p' "$SDM_CREDENTIALS_FILE" | tr -d '"' | sed 's/^Bearer //')" \
  env "${EXTENDDB_ENV[@]}" \
  "${SDM_ENV[@]}" \
  LOG_LEVEL=INFO \
  PYTHONPATH="$DEPLOY_DIR/os_compat:$REPO_ROOT/deploy/shared/sdm-connector" \
  uv run --with "pg8000>=1.31.5" --with "scramp<1.5" python "$REPO_ROOT/deploy/shared/sdm-connector/sdm_connector/worker_entry.py"
}

cmd_sqs() {
  # vs-jdbc-bulk-review: serve the loopback SQS-compatible queue on 8342
  # (foreground; Ctrl-C stops it). No AWS SQS is contacted.
  env "${EXTENDDB_ENV[@]}" \
  SQS_ENDPOINT_HOST=127.0.0.1 \
  SQS_ENDPOINT_PORT="$SQS_PORT" \
  uv run python "$DEPLOY_DIR/sqs_endpoint.py"
}

cmd_bulk_review_worker() {
  # vs-jdbc-bulk-review: poll the loopback SQS-compatible queue and call the
  # UNMODIFIED native bulk review handler (foreground; Ctrl-C stops it).
  # Requires: compose up, secrets, datazone, sqs and an entry with
  # VS_ONTO_ENGINE_BULK_REVIEW=1.
  env "${EXTENDDB_ENV[@]}" \
  "${SECRETS_ENV[@]}" \
  "${DATAZONE_ENV[@]}" \
  REVIEW_QUEUE_URL="$BULK_REVIEW_QUEUE_URL" \
  AWS_ENDPOINT_URL_SQS="$BULK_REVIEW_SQS_ENDPOINT" \
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT" \
  BUCKET_NAME="$S3_BUCKET" \
  RESOURCE_PREFIX="${VS_ONTO_ENGINE_RESOURCE_PREFIX:-vs-onto-engine-local-}" \
  SOURCES_TABLE=vs-onto-engine-local-sources \
  SOURCE_SCAN_JOBS_TABLE="${VS_ONTO_ENGINE_SOURCE_SCAN_JOBS_TABLE:-vs-onto-engine-local-source-scan-jobs}" \
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces \
  SMUS_DOMAIN_ID="${VS_ONTO_ENGINE_DATAZONE_DOMAIN:-coa-local-domain}" \
  LOG_LEVEL=INFO \
  uv run python "$DEPLOY_DIR/bulk_review_worker.py"
}

cmd_sources_cases() {
  # vs-jdbc-source-local tasks 3.1/3.3: route-group matrix (each gate
  # combination spawns its own entry process) and unauthorized-access cases,
  # with real Keycloak logins and ExtendDB tables behind them.
  env "${EXTENDDB_ENV[@]}" \
  COA_KEYCLOAK_BASE="http://127.0.0.1:8081" \
  COA_ONTO_LOCAL_TEST_PASSWORD="$COA_ONTO_LOCAL_TEST_PASSWORD" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_sources_api.py"
}

cmd_api_cases() {
  # task 1.3: path/event/context/principal/status/conflict/receipt cases plus
  # deny paths (unauthorized, cross-domain, archived domain, dependency
  # outage) and the write-receipt replay, through the real entry process.
  env "${EXTENDDB_ENV[@]}" \
  COA_KEYCLOAK_BASE="http://127.0.0.1:8081" \
  COA_ONTO_LOCAL_TEST_PASSWORD="$COA_ONTO_LOCAL_TEST_PASSWORD" \
  COA_VS_ONTO_ENGINE_STATE="$STATE_DIR" \
  ENTRY_URL="http://127.0.0.1:$ENTRY_PORT" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency \
  DYNAMODB_REGION=us-east-1 \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_api_entry.py"
}

e2e_env() {
  env "${EXTENDDB_ENV[@]}" \
  COA_KEYCLOAK_BASE="http://127.0.0.1:8081" \
  COA_ONTO_LOCAL_TEST_PASSWORD="$COA_ONTO_LOCAL_TEST_PASSWORD" \
  COA_VS_ONTO_ENGINE_STATE="$STATE_DIR" \
  ENTRY_URL="http://127.0.0.1:$ENTRY_PORT" \
  VS_ONTO_ENGINE_S3_BUCKET="$S3_BUCKET" \
  VS_ONTO_ENGINE_S3_ENDPOINT="http://127.0.0.1:$S3_PORT" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency \
  DYNAMODB_REGION=us-east-1
}

cmd_e2e_aba() { e2e_env; uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_e2e.py" aba; }
cmd_e2e_failures() { e2e_env; uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_e2e.py" failures; }
cmd_e2e_rebuild() { e2e_env; uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_e2e.py" rebuild; }

cmd_aws_audit() {
  # task 3.1: prove the running chain reaches no AWS-managed endpoint
  # (process env audit + live connection window on engine+entry PIDs).
  env "${EXTENDDB_ENV[@]}" \
  COA_VS_ONTO_ENGINE_STATE="$STATE_DIR" \
  VS_ONTO_ENGINE_S3_BUCKET="$S3_BUCKET" \
  VS_ONTO_ENGINE_S3_ENDPOINT="http://127.0.0.1:$S3_PORT" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/audit_no_aws.py"
}

cmd_dynamo_cases() {
  # tasks 2.1 + 2.6: native registry ops against ExtendDB, dedicated tables.
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost' \
  HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= \
  AWS_EC2_METADATA_DISABLED=true \
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 \
  AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
  AWS_ENDPOINT_URL_DYNAMODB="${VS_ONTO_ENGINE_DDB_ENDPOINT:-http://127.0.0.1:18080}" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  IDEMPOTENCY_TABLE=vs-onto-engine-local-idempotency \
  DYNAMODB_REGION=us-east-1 \
  ONTOLOGY_ARTIFACTS_BUCKET="$S3_BUCKET" \
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_dynamo.py"
}

cmd_storage_cases() {
  # tasks 2.2 + 2.3: native storage.py + deploy graph transport cases.
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost' \
  HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= \
  AWS_EC2_METADATA_DISABLED=true \
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 \
  AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT" \
  ONTOLOGY_ARTIFACTS_BUCKET="$S3_BUCKET" \
  AWS_ENDPOINT_URL_DYNAMODB="${VS_ONTO_ENGINE_DDB_ENDPOINT:-http://127.0.0.1:18080}" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  DYNAMODB_REGION=us-east-1 \
  NDB_ENDPOINT="http://127.0.0.1:$ADAPTER_PORT" \
  NDB_IAM_AUTH=false \
  NDB_REGION=us-east-1 \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_storage.py"
}

cmd_events_cases() {
  # task 2.5: native notify step -> PutEvents adapter -> consumer -> VKG reload.
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost' \
  HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= \
  AWS_EC2_METADATA_DISABLED=true \
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 \
  AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
  AWS_ENDPOINT_URL_DYNAMODB="${VS_ONTO_ENGINE_DDB_ENDPOINT:-http://127.0.0.1:18080}" \
  DYNAMODB_TABLE=vs-onto-engine-local-ontology \
  DYNAMODB_REGION=us-east-1 \
  ONTOLOGY_ARTIFACTS_BUCKET="$S3_BUCKET" \
  AWS_ENDPOINT_URL_S3="http://127.0.0.1:$S3_PORT" \
  AWS_ENDPOINT_URL_EVENTBRIDGE="http://127.0.0.1:8334" \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_events.py"
}

cmd_vector_cases() {
  # task 2.4: native OpenSearchVectorStore + BedrockEmbeddingClient contracts.
  # The os_compat sitecustomize adapts the AOSS client transport to the plain-
  # HTTP self-hosted OpenSearch (native sources stay untouched).
  PYTHONPATH="$REPO_ROOT/deploy/macos/vs-onto-engine-local/os_compat${PYTHONPATH:+:$PYTHONPATH}" \
  OSS_INSECURE=true \
  NO_PROXY='127.0.0.1,localhost' no_proxy='127.0.0.1,localhost' \
  HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= \
  AWS_EC2_METADATA_DISABLED=true \
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 \
  AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
  OSS_ENDPOINT="http://127.0.0.1:9200" \
  OSS_REGION=us-east-1 \
  OSS_DIMENSIONS=1024 \
  AWS_ENDPOINT_URL_BEDROCK_RUNTIME="http://127.0.0.1:$EMBED_PORT" \
  BEDROCK_EMBED_DIMENSIONS=1024 \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_vector.py"
}

cmd_sources_ddb_cases() {
  # vs-jdbc-source-local task 1.1: native sources DAO + scan_run fence smoke on
  # ExtendDB; provisions vs-onto-engine-local-sources/-source-scan-jobs first.
  env "${EXTENDDB_ENV[@]}" \
  SOURCES_TABLE=vs-onto-engine-local-sources \
  SOURCE_SCAN_JOBS_TABLE=vs-onto-engine-local-source-scan-jobs \
  NAMESPACES_TABLE=vs-onto-engine-local-namespaces \
  DYNAMODB_REGION=us-east-1 \
  uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_sources_ddb.py"
}

case "${1:-}" in
  prepare)
    # Used by the macOS supervisor: prepare files without starting containers.
    [ -f "$DEPLOY_DIR/jdbc-credentials.json" ] || cmd_jdbc_credentials
    note "private development configuration ready"
    ;;
  bootstrap)
    # Storage-only initialization; does not seed or re-grant authorization.
    create_bucket
    wait_postgres
    ;;
  up) shift; cmd_up "$@" ;;
  down) cmd_down ;;
  native-vkg-cases) uv run python "$REPO_ROOT/scripts/vs-onto-engine-local/case_native_vkg.py" "${@:2}" ;;
  status) cmd_status ;;
  env) cmd_env ;;
  authz-seed) cmd_authz_seed ;;
  cp-seed) cmd_cp_seed ;;
  authz-env) cmd_authz_env ;;
  jdbc-credentials) cmd_jdbc_credentials ;;
  secrets) cmd_secrets ;;
  secrets-cases) cmd_secrets_cases ;;
  datazone) cmd_datazone ;;
  data-catalog) cmd_data_catalog ;;
  sqs) cmd_sqs ;;
  scan-worker) cmd_scan_worker ;;
  sdm-entry) cmd_sdm_entry ;;
  sdm-worker) cmd_sdm_worker ;;
  bulk-review-worker) cmd_bulk_review_worker ;;
  sources-cases) cmd_sources_cases ;;
  engine) cmd_engine ;;
  entry) cmd_entry ;;
  api-cases) cmd_api_cases ;;
  e2e-aba) cmd_e2e_aba ;;
  e2e-failures) cmd_e2e_failures ;;
  e2e-rebuild) cmd_e2e_rebuild ;;
  aws-audit) cmd_aws_audit ;;
  dynamo-cases) cmd_dynamo_cases ;;
  storage-cases) cmd_storage_cases ;;
  events-cases) cmd_events_cases ;;
  vector-cases) cmd_vector_cases ;;
  sources-ddb-cases) cmd_sources_ddb_cases ;;
  *) fail "usage: vs-onto-engine-local.sh <up [--vector]|down|status|env|authz-seed|cp-seed|authz-env|engine|entry|api-cases|dynamo-cases|storage-cases|events-cases|vector-cases|sources-ddb-cases|secrets-cases|datazone|data-catalog|sqs|scan-worker|sdm-entry|sdm-worker|bulk-review-worker|sources-cases>" ;;
esac
