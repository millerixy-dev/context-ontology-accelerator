#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Start the isolated local Keycloak for VS-AUTH-02 acceptance.
# Loopback-only: the published port binds 127.0.0.1; nothing outside this
# machine can reach the realm. Credentials are injected through environment
# variables and never written to disk or logs.

set -euo pipefail

IMAGE="quay.io/keycloak/keycloak:26.4.7"
CONTAINER="coa-vs-auth02-keycloak"
PORT="8081"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

: "${COA_VSAUTH02_ADMIN_PASSWORD:?set COA_VSAUTH02_ADMIN_PASSWORD (admin bootstrap)}"
: "${COA_VSAUTH02_TEST_PASSWORD:?set COA_VSAUTH02_TEST_PASSWORD (realm import)}"

if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "$CONTAINER is already running on 127.0.0.1:$PORT" >&2
  exit 0
fi
if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "$CONTAINER exists in a stopped state; run cleanup.sh first" >&2
  exit 1
fi

docker run -d --name "$CONTAINER" \
  -p "127.0.0.1:${PORT}:8080" \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin \
  -e KC_BOOTSTRAP_ADMIN_PASSWORD="${COA_VSAUTH02_ADMIN_PASSWORD}" \
  -e KC_HTTP_ENABLED=true \
  -e COA_VSAUTH02_TEST_PASSWORD="${COA_VSAUTH02_TEST_PASSWORD}" \
  -v "${SCRIPT_DIR}/realm-coa-local-test.json:/opt/keycloak/data/import/realm.json:ro" \
  "$IMAGE" start-dev --import-realm --health-enabled=false >/dev/null

echo "waiting for issuer metadata on 127.0.0.1:${PORT} ..."
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${PORT}/realms/coa-local-test/.well-known/openid-configuration" \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["issuer"].endswith("/realms/coa-local-test"); assert d["jwks_uri"].endswith("/protocol/openid-connect/certs")' 2>/dev/null; then
    echo "issuer:  http://127.0.0.1:${PORT}/realms/coa-local-test"
    echo "jwks:    http://127.0.0.1:${PORT}/realms/coa-local-test/protocol/openid-connect/certs"
    echo "ready"
    exit 0
  fi
  sleep 2
done
echo "keycloak did not become ready in time; inspect: docker logs $CONTAINER" >&2
exit 1
