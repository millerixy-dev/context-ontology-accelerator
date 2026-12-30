#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Usage: vs01-verify-slots.sh
#
# Checks the task 1.3 acceptance points for the two VS01 Fuseki slots
# (openspec/changes/vs01-neo4j-model-discovery):
#
#   - two isolated slots, different volume paths, both healthy
#   - host ports bound to 127.0.0.1 only, and 3030 untouched
#   - default graph union disabled, and the default graph is actually empty
#   - the online slot rejects writes and management calls
#   - the candidate slot accepts writes from the deploy identity only
#
# It reads credentials from deploy/macos/vs01/.env and never prints them. It writes one
# throwaway named graph into the candidate slot and deletes it afterwards, so a slot
# that already holds a deployed release is not disturbed: the probe graph URI is
# unique to this script.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="$REPO_ROOT/deploy/macos/vs01"
PROJECT="${VS01_PROJECT:-coa-vs01-retail}"
PORT_A="${VS01_SLOT_A_PORT:-3031}"
PORT_B="${VS01_SLOT_B_PORT:-3032}"
CONTAINER_A="$PROJECT-fuseki-a-1"
CONTAINER_B="$PROJECT-fuseki-b-1"
PROBE_GRAPH="http://coa.local/vs01-verify-probe"

failures=0
ok() { printf 'OK    %s\n' "$*"; }
bad() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
note() { printf '      %s\n' "$*"; }

set -a
# shellcheck disable=SC1091 # operator-owned file, path fixed
. "$DEPLOY_DIR/.env"
set +a

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

echo "VS01 slot verification"
echo "Project: $PROJECT  A: 127.0.0.1:$PORT_A  B: 127.0.0.1:$PORT_B"
echo

for c in "$CONTAINER_A" "$CONTAINER_B"; do
  if ! docker inspect "$c" >/dev/null 2>&1; then
    bad "container $c not found; run ./scripts/vs01-slots.sh up first"
    exit 1
  fi
done

# --- 1. both slots healthy -----------------------------------------------------------
for c in "$CONTAINER_A" "$CONTAINER_B"; do
  h="$(docker inspect "$c" --format '{{.State.Health.Status}}' 2>/dev/null)"
  if [ "$h" = "healthy" ]; then
    ok "$c healthy"
  else
    bad "$c health is ${h:-unknown}"
  fi
done

# --- 2. volumes differ ---------------------------------------------------------------
vol_a="$(docker inspect "$CONTAINER_A" --format '{{range .Mounts}}{{if eq .Destination "/fuseki"}}{{.Name}}{{end}}{{end}}' 2>/dev/null)"
vol_b="$(docker inspect "$CONTAINER_B" --format '{{range .Mounts}}{{if eq .Destination "/fuseki"}}{{.Name}}{{end}}{{end}}' 2>/dev/null)"
if [ -n "$vol_a" ] && [ -n "$vol_b" ] && [ "$vol_a" != "$vol_b" ]; then
  ok "slots use different volumes: $vol_a / $vol_b"
else
  bad "volume isolation broken: A=$vol_a B=$vol_b"
  note "Two Java processes must never open the same TDB2 directory."
fi

# --- 3. ports bound to loopback only, 3030 untouched ---------------------------------
for pair in "$CONTAINER_A:$PORT_A" "$CONTAINER_B:$PORT_B"; do
  c="${pair%%:*}"
  p="${pair##*:}"
  binding="$(docker port "$c" 2>/dev/null | head -1)"
  case "$binding" in
    "3030/tcp -> 127.0.0.1:$p") ok "$c binds 127.0.0.1:$p only" ;;
    *) bad "$c binding is '$binding', expected 127.0.0.1:$p" ;;
  esac
done

if lsof -nP -iTCP:3030 -sTCP:LISTEN >/dev/null 2>&1; then
  owner="$(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -F -- ':3030->' | awk '{print $1}' | head -1)"
  if [ "$owner" = "om211_fuseki" ]; then
    ok "port 3030 still owned by om211_fuseki (another project, untouched)"
  else
    note "port 3030 is in use by ${owner:-a non-VS01 process}; VS01 must not claim it"
  fi
else
  note "port 3030 is free; VS01 still avoids it by design"
fi

# --- 4. default graph union disabled, default graph empty ----------------------------
for c in "$CONTAINER_A" "$CONTAINER_B"; do
  jvm="$(docker exec "$c" sh -c 'ps -ef | grep -v grep | grep "fuseki-server.jar" | head -1' 2>/dev/null)"
  if printf '%s' "$jvm" | grep -q -- '-Dtdb2:unionDefaultGraph=true'; then
    bad "$c has default graph union ENABLED"
  else
    ok "$c default graph union disabled"
  fi
done

# An empty default graph while named graphs hold data is the observable proof that
# union is off. Count the default graph on slot A, which should hold no data at all.
n="$(curl -s -u "coa-reader:$COA_READER_PASSWORD" "http://127.0.0.1:$PORT_A/coa/query" \
  --data-urlencode 'query=SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }' \
  -H 'Accept: application/sparql-results+json' 2>/dev/null \
  | tr -d ' \n' | sed -E 's/.*"value":"([0-9]+)".*/\1/')"
if [ "${n:-x}" = "0" ]; then
  ok "slot A default graph is empty (count 0)"
else
  bad "slot A default graph is not empty (count ${n:-unknown})"
  note "Union would fold named graphs into the default graph and break per-graph verification."
fi

# --- 5. online slot rejects writes and management ------------------------------------
q="$(code -u "coa-reader:$COA_READER_PASSWORD" "http://127.0.0.1:$PORT_A/coa/query?query=SELECT%20*%20WHERE%20%7B%7D%20LIMIT%201")"
[ "$q" = "200" ] && ok "online slot: reader can query (200)" || bad "online slot: reader query returned $q"

w="$(code -u "coa-reader:$COA_READER_PASSWORD" -X PUT -H 'Content-Type: text/turtle' \
  --data '<http://x/a> <http://x/b> <http://x/c> .' \
  "http://127.0.0.1:$PORT_A/coa/data?graph=$PROBE_GRAPH")"
case "$w" in
  403 | 404 | 405) ok "online slot: reader write rejected ($w)" ;;
  *) bad "online slot: reader write returned $w, expected 403/404/405" ;;
esac

wd="$(code -u "coa-deploy:$COA_DEPLOY_PASSWORD" -X PUT -H 'Content-Type: text/turtle' \
  --data '<http://x/a> <http://x/b> <http://x/c> .' \
  "http://127.0.0.1:$PORT_A/coa/data?graph=$PROBE_GRAPH")"
case "$wd" in
  403 | 404 | 405) ok "online slot: deploy write rejected ($wd); no write surface exists" ;;
  *) bad "online slot: deploy write returned $wd, expected 403/404/405" ;;
esac

m="$(code -u "coa-deploy:$COA_DEPLOY_PASSWORD" "http://127.0.0.1:$PORT_A/\$/server")"
case "$m" in
  401 | 403 | 404) ok "online slot: management interface denied ($m)" ;;
  *) bad "online slot: management interface returned $m" ;;
esac

anon="$(code "http://127.0.0.1:$PORT_A/coa/query?query=SELECT%20*%20WHERE%20%7B%7D%20LIMIT%201")"
[ "$anon" = "401" ] && ok "online slot: unauthenticated query rejected (401)" || bad "online slot: unauthenticated query returned $anon"

# --- 6. candidate slot accepts writes from the deploy identity only ------------------
# Only meaningful while slot B runs the deploy config. Report rather than fail when it
# is sealed, so this script stays useful in both states.
b_write="$(code -u "coa-deploy:$COA_DEPLOY_PASSWORD" -X PUT -H 'Content-Type: text/turtle' \
  --data '<http://x/a> <http://x/b> <http://x/c> .' \
  "http://127.0.0.1:$PORT_B/coa/data?graph=$PROBE_GRAPH")"
if [ "$b_write" = "200" ] || [ "$b_write" = "201" ]; then
  ok "candidate slot B: deploy can write ($b_write)"

  b_read="$(code -u "coa-deploy:$COA_DEPLOY_PASSWORD" "http://127.0.0.1:$PORT_B/coa/get?graph=$PROBE_GRAPH")"
  [ "$b_read" = "200" ] && ok "candidate slot B: deploy can read back for verification (200)" \
    || bad "candidate slot B: deploy read-back returned $b_read"

  b_reader_write="$(code -u "coa-reader:$COA_READER_PASSWORD" -X PUT -H 'Content-Type: text/turtle' \
    --data '<http://x/a> <http://x/b> <http://x/c> .' \
    "http://127.0.0.1:$PORT_B/coa/data?graph=$PROBE_GRAPH")"
  [ "$b_reader_write" = "403" ] && ok "candidate slot B: reader still cannot write (403)" \
    || bad "candidate slot B: reader write returned $b_reader_write, expected 403"

  # Remove the probe graph so a later deployment starts from a clean dataset.
  curl -s -o /dev/null -u "coa-deploy:$COA_DEPLOY_PASSWORD" -X DELETE \
    "http://127.0.0.1:$PORT_B/coa/data?graph=$PROBE_GRAPH" 2>/dev/null
  note "probe graph removed from slot B"
elif [ "$b_write" = "405" ] || [ "$b_write" = "404" ]; then
  ok "candidate slot B is sealed (write returns $b_write); switch with: ./scripts/vs01-slots.sh deploy b"
else
  bad "candidate slot B: deploy write returned $b_write"
fi

b_mgmt="$(code -u "coa-deploy:$COA_DEPLOY_PASSWORD" "http://127.0.0.1:$PORT_B/\$/server")"
case "$b_mgmt" in
  401 | 403 | 404) ok "candidate slot B: management interface denied ($b_mgmt)" ;;
  *) bad "candidate slot B: management interface returned $b_mgmt" ;;
esac

echo
if [ "$failures" -gt 0 ]; then
  printf 'RESULT: %d check(s) failed.\n' "$failures"
  exit 1
fi
echo "RESULT: both slots satisfy the task 1.3 acceptance points."
exit 0
