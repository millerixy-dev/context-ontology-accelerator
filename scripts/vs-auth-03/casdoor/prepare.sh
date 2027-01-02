#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Start the isolated local Casdoor for VS-AUTH-03 acceptance.
# Loopback-only: the published port binds 127.0.0.1 and the database stays on
# a private container network. Every secret reaches the containers through an
# environment variable; the rendered init data and the generated key material
# live in a 0700 state directory outside the repository.

set -euo pipefail

IMAGE="${COA_VSAUTH03_CASDOOR_IMAGE:-casbin/casdoor:latest}"
DB_IMAGE="${COA_VSAUTH03_DB_IMAGE:-postgres:16}"
CONTAINER="coa-vs-auth03-casdoor"
DB_CONTAINER="coa-vs-auth03-casdoor-db"
NETWORK="coa-vs-auth03-net"
PORT="18443"
ISSUER="https://127.0.0.1:${PORT}"
AUDIENCE="https://coa.local/api"
STATE="${COA_VSAUTH03_STATE:-${HOME}/.coa-vs-auth03-casdoor}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

: "${COA_VSAUTH03_ADMIN_PASSWORD:?set COA_VSAUTH03_ADMIN_PASSWORD (admin bootstrap)}"
: "${COA_VSAUTH03_TEST_PASSWORD:?set COA_VSAUTH03_TEST_PASSWORD (init data user)}"
: "${COA_VSAUTH03_DB_PASSWORD:?set COA_VSAUTH03_DB_PASSWORD (database bootstrap)}"

if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "$CONTAINER is already running on 127.0.0.1:$PORT" >&2
  exit 0
fi
if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "$CONTAINER exists in a stopped state; run cleanup.sh first" >&2
  exit 1
fi

mkdir -p "$STATE"
chmod 700 "$STATE"

if [[ ! -f "$STATE/ca.pem" || ! -f "$STATE/server.pem" || ! -f "$STATE/token-cert.pem" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 30 \
    -subj "/CN=COA VS-AUTH-03 local CA" -keyout "$STATE/ca-key.pem" -out "$STATE/ca.pem" >/dev/null 2>&1
  openssl req -newkey rsa:2048 -nodes -sha256 \
    -subj "/CN=127.0.0.1" -keyout "$STATE/server-key.pem" -out "$STATE/server.csr" >/dev/null 2>&1
  printf 'subjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=CA:FALSE\n' >"$STATE/server.ext"
  openssl x509 -req -in "$STATE/server.csr" -CA "$STATE/ca.pem" -CAkey "$STATE/ca-key.pem" -CAcreateserial \
    -days 30 -sha256 -extfile "$STATE/server.ext" -out "$STATE/server.pem" >/dev/null 2>&1
  openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 30 \
    -subj "/CN=coa-casdoor-local" -keyout "$STATE/token-key.pem" -out "$STATE/token-cert.pem" >/dev/null 2>&1
fi

python3 - "$SCRIPT_DIR/init_data.template.json" "$STATE" <<'PY'
import json
import os
import pathlib
import sys

template = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
state = pathlib.Path(sys.argv[2])
template["certs"][0]["certificate"] = (state / "token-cert.pem").read_text(encoding="utf-8")
template["certs"][0]["privateKey"] = (state / "token-key.pem").read_text(encoding="utf-8")
template["users"][0]["password"] = os.environ["COA_VSAUTH03_TEST_PASSWORD"]
(state / "init_data.json").write_text(json.dumps(template, indent=1), encoding="utf-8")
PY
chmod 600 "$STATE/init_data.json"

python3 - "$STATE" "$ISSUER" "$AUDIENCE" <<'PY'
import json
import pathlib
import sys

state, issuer, audience = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
config = {
    "version": 1,
    "issuers": [
        {
            "issuer": issuer,
            "jwks_uri": f"{issuer}/.well-known/jwks",
            "clients": ["coa-casdoor-web", "coa-casdoor-mcp"],
            "audience": audience,
            "token_use_claim": "tokenType",
            "token_use_value": "access-token",
            "ca_bundle": str(state / "ca.pem"),
        }
    ],
}
(state / "oidc.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
PY

docker network inspect "$NETWORK" >/dev/null 2>&1 || docker network create "$NETWORK" >/dev/null

if ! docker ps --format '{{.Names}}' | grep -qx "$DB_CONTAINER"; then
  docker rm -f "$DB_CONTAINER" >/dev/null 2>&1 || true
  docker run -d --name "$DB_CONTAINER" --network "$NETWORK" \
    -e POSTGRES_USER=casdoor \
    -e POSTGRES_PASSWORD="${COA_VSAUTH03_DB_PASSWORD}" \
    -e POSTGRES_DB=casdoor \
    "$DB_IMAGE" >/dev/null
fi
for _ in $(seq 1 60); do
  if docker exec "$DB_CONTAINER" pg_isready -U casdoor -d casdoor >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

docker run -d --name "$CONTAINER" --network "$NETWORK" \
  -p "127.0.0.1:${PORT}:8443" \
  -e dbName=casdoor \
  -e driverName=postgres \
  -e dataSourceName="user=casdoor password=${COA_VSAUTH03_DB_PASSWORD} host=${DB_CONTAINER} port=5432 dbname=casdoor sslmode=disable" \
  -e origin="$ISSUER" \
  -e initAdminPassword="${COA_VSAUTH03_ADMIN_PASSWORD}" \
  -e initDataFile=/init_data.json \
  -v "${SCRIPT_DIR}/app.conf:/conf/app.conf:ro" \
  -v "${STATE}/init_data.json:/init_data.json:ro" \
  -v "${STATE}/server.pem:/certs/server.pem:ro" \
  -v "${STATE}/server-key.pem:/certs/server-key.pem:ro" \
  "$IMAGE" >/dev/null

echo "waiting for issuer metadata on 127.0.0.1:${PORT} ..."
for _ in $(seq 1 90); do
  if curl -fsS --cacert "$STATE/ca.pem" "$ISSUER/.well-known/openid-configuration" 2>/dev/null \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["issuer"]=="'"$ISSUER"'"; assert d["jwks_uri"].endswith("/.well-known/jwks")' 2>/dev/null \
      && curl -fsS --cacert "$STATE/ca.pem" "$ISSUER/.well-known/jwks" 2>/dev/null \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); assert any(k.get("kid")=="cert-coa-local" for k in d["keys"])' 2>/dev/null; then
    echo "issuer:    $ISSUER"
    echo "jwks:      $ISSUER/.well-known/jwks"
    echo "clients:   coa-casdoor-web (http://127.0.0.1:5173/authenticate/), coa-casdoor-mcp (http://127.0.0.1:8902/callback)"
    echo "audience:  $AUDIENCE (RFC 8707 resource)"
    echo "token use: tokenType=access-token"
    echo "ca bundle: $STATE/ca.pem"
    echo "oidc.json: $STATE/oidc.json"
    echo "ready"
    exit 0
  fi
  sleep 2
done
echo "casdoor did not become ready in time; inspect: docker logs $CONTAINER" >&2
exit 1
