#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Verify the optional Neo4j LPG service for VS01 (task 1.4).
#
# Checks: image digest and platform, base start does not pull Neo4j, profile start
# gives an authenticated Bolt connection, HTTP/admin and telemetry stay off, the
# volume survives stop, and what Community can and cannot do about read-only access.
#
# Read-only: it never writes to a dataset beyond one temporary probe node and a
# temporary user, both removed before exit. It does not stop other projects'
# containers and does not touch port 3030.
#
# Usage: ./scripts/vs01-verify-neo4j.sh
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="$REPO_ROOT/deploy/macos/vs01"
PROJECT="${VS01_PROJECT:-coa-vs01-retail}"
COMPOSE_FILE="$DEPLOY_DIR/compose.yaml"
DIGEST="sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f"

# Loaded only to reach the container; values are never echoed.
[ -f "$DEPLOY_DIR/.env" ] || { echo "FAIL: $DEPLOY_DIR/.env missing; copy .env.example and fill it in"; exit 1; }
set -a
# shellcheck disable=SC1091
. "$DEPLOY_DIR/.env"
set +a
NEO4J_USER="${NEO4J_AUTH%%/*}"
NEO4J_PW="${NEO4J_AUTH#*/}"
CONTAINER="$PROJECT-neo4j-1"

pass=0
fail=0
ok()   { printf '  ok   %s\n' "$1"; pass=$((pass + 1)); }
bad()  { printf '  FAIL %s\n' "$1"; fail=$((fail + 1)); }
note() { printf '  note %s\n' "$1"; }

cypher() { docker exec "$CONTAINER" cypher-shell -u "$NEO4J_USER" -p "$NEO4J_PW" "$@" 2>&1; }

echo "== 1. image identity =="
image_ref="${VS01_NEO4J_IMAGE:-neo4j:5.26.35-community@$DIGEST}"
if docker image inspect "$image_ref" >/dev/null 2>&1; then
  got="$(docker image inspect "$image_ref" --format '{{index .RepoDigests 0}}' 2>/dev/null)"
  case "$got" in
    *"$DIGEST") ok "image resolves with the locked digest ($got)" ;;
    *) bad "digest mismatch: $got" ;;
  esac
  arch="$(docker image inspect "$image_ref" --format '{{.Os}}/{{.Architecture}}' 2>/dev/null)"
  [ "$arch" = "linux/arm64" ] && ok "platform $arch" || note "platform is $arch (host is arm64; expect emulated runs)"
  ver="$(docker run --rm --entrypoint sh "$image_ref" -c 'neo4j version' 2>/dev/null | head -1)"
  [ "$ver" = "neo4j 5.26.35" ] && ok "$ver" || bad "unexpected version: $ver"
else
  bad "image $image_ref not present locally"
fi

echo
echo "== 2. base start must not pull Neo4j =="
base_services="$(docker compose -f "$COMPOSE_FILE" config --services 2>/dev/null | sort | tr '\n' ' ')"
case "$base_services" in
  *neo4j*) bad "base config already includes neo4j: $base_services" ;;
  *) ok "base services: $base_services" ;;
esac
lpg_services="$(docker compose -f "$COMPOSE_FILE" --profile lpg config --services 2>/dev/null | sort | tr '\n' ' ')"
case "$lpg_services" in
  *neo4j*) ok "profile lpg adds neo4j: $lpg_services" ;;
  *) bad "profile lpg does not add neo4j" ;;
esac

echo
echo "== 3. start with the profile and authenticate =="
docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE" --profile lpg up -d neo4j >/dev/null 2>&1
for _ in $(seq 1 90); do
  [ "$(docker inspect "$CONTAINER" --format '{{.State.Health.Status}}' 2>/dev/null)" = "healthy" ] && break
  sleep 1
done
[ "$(docker inspect "$CONTAINER" --format '{{.State.Health.Status}}' 2>/dev/null)" = "healthy" ] \
  && ok "container healthy" || bad "container not healthy"

cypher 'RETURN 1 AS ok' | grep -qx '1' && ok "authenticated Bolt query returns 1" || bad "authenticated query failed"
out="$(docker exec "$CONTAINER" cypher-shell -u "$NEO4J_USER" -p "wrong-password-vs01" 'RETURN 1' 2>&1)"
case "$out" in
  *unauthorized*) ok "wrong password rejected" ;;
  *) bad "wrong password was not rejected: $out" ;;
esac

echo
echo "== 4. no admin surface, no telemetry =="
conf="$(docker exec "$CONTAINER" sh -c 'cat /var/lib/neo4j/conf/neo4j.conf' 2>/dev/null)"
[ "$(printf '%s\n' "$conf" | grep -c '^server.http.enabled=false')" = "1" ] \
  && ok "server.http.enabled=false" || bad "HTTP connector not disabled"
[ "$(printf '%s\n' "$conf" | grep -c '^dbms.usage_report.enabled=false')" = "1" ] \
  && ok "dbms.usage_report.enabled=false" || bad "usage report not disabled"
docker logs "$CONTAINER" 2>&1 | grep -qi "Anonymous Usage Data" \
  && bad "telemetry still announced in the log" || ok "no telemetry announcement in the log"
ports="$(docker port "$CONTAINER" 2>/dev/null)"
case "$ports" in
  7687*/tcp\ -\>\ 127.0.0.1:7687*) ok "Bolt published on 127.0.0.1 only" ;;
  *) bad "unexpected port mapping: $ports" ;;
esac

echo
echo "== 5. volume survives stop =="
cypher 'CREATE (:Vs01Probe {id: "volume-probe"})' >/dev/null 2>&1
docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE" --profile lpg stop neo4j >/dev/null 2>&1
docker volume ls --format '{{.Name}}' | grep -qx "${PROJECT}_neo4j-data" \
  && ok "volume ${PROJECT}_neo4j-data still present after stop" || bad "volume disappeared after stop"
docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE" --profile lpg up -d neo4j >/dev/null 2>&1
for _ in $(seq 1 90); do
  [ "$(docker inspect "$CONTAINER" --format '{{.State.Health.Status}}' 2>/dev/null)" = "healthy" ] && break
  sleep 1
done
survived="$(cypher 'MATCH (p:Vs01Probe {id: "volume-probe"}) RETURN count(*) AS n' | tail -1)"
[ "$survived" = "1" ] && ok "probe node survived the restart (persistence proven)" \
  || bad "probe node lost after restart (got '$survived')"
cypher 'MATCH (p:Vs01Probe) DELETE p' >/dev/null 2>&1

echo
echo "== 6. what Community can and cannot do about read-only access =="
# These are capability probes, not failures: design says Community cannot prove an
# independent read-only identity, and the results below are the evidence for 6.4.
# Capture the text first: with `set -o pipefail`, `if cypher ... | grep -q` would fail
# whenever cypher-shell exits non-zero, which is exactly the "unsupported" case.
out="$(cypher -d system 'CREATE ROLE vs01_probe_role')"
case "$out" in
  *Unsupported*) note "CREATE ROLE unsupported -> no role model in Community" ;;
  *) bad "CREATE ROLE unexpectedly succeeded: $out" ;;
esac
out="$(cypher -d system 'GRANT READ {*} ON GRAPH * TO vs01_probe_role')"
case "$out" in
  *Unsupported*) note "GRANT READ unsupported -> no privilege model in Community" ;;
  *) bad "GRANT READ unexpectedly succeeded: $out" ;;
esac
out="$(cypher -d system 'CREATE DATABASE vs01_probe_db')"
case "$out" in
  *Unsupported*) note "CREATE DATABASE unsupported -> single database only, no per-database isolation" ;;
  *) bad "CREATE DATABASE unexpectedly succeeded: $out" ;;
esac
# An independent user can be created, but it is not read-only: prove it writes.
cypher -d system 'CREATE USER vs01_probe_user SET PASSWORD "vs01-probe-local-pw" CHANGE NOT REQUIRED' >/dev/null 2>&1
wrote="$(docker exec "$CONTAINER" cypher-shell -u vs01_probe_user -p "vs01-probe-local-pw" \
  'CREATE (:Vs01Probe {id: "user-write-probe"}) RETURN count(*) AS n' 2>&1 | tail -1)"
if [ "$wrote" = "1" ]; then
  note "independent user CAN write -> Community cannot produce a read-only identity"
else
  bad "expected the independent user to be able to write; got '$wrote'"
fi
cypher 'MATCH (p:Vs01Probe) DELETE p' >/dev/null 2>&1
cypher -d system 'DROP USER vs01_probe_user' >/dev/null 2>&1

echo
echo "== 7. cleanup =="
left="$(cypher 'MATCH (p:Vs01Probe) RETURN count(*) AS n' | tail -1)"
[ "$left" = "0" ] && ok "no probe nodes left" || bad "$left probe nodes left"
users="$(cypher -d system 'SHOW USERS YIELD user' | tail -n +2 | tr -d '"' | tr '\n' ' ')"
[ "$users" = "neo4j " ] && ok "only the admin user remains" || bad "unexpected users: $users"

echo
echo "== summary =="
printf '  %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ] || exit 1
