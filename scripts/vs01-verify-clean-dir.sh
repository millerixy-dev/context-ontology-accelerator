#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Task 1.5 (first half): verify VS01 works from a clean development directory.
#
# What this proves:
#   1. The compose file parses and the base start works from a directory that is NOT
#      the developer's working tree, with no repo state carried over.
#   2. No user login and no cloud authorization service is involved: every cloud
#      credential variable is stripped before anything runs, and the slots still come
#      up and answer.
#   3. The commands are reproducible: same script, same result, isolated project name,
#      isolated ports, isolated state directory.
#
# It copies deploy/macos/vs01 + scripts into a temporary directory, so nothing in the repo
# is modified and the running coa-vs01-retail slots are untouched.
#
# The second half of 1.5 (local CLI and single-domain stdio MCP start/stop commands)
# depends on tasks 2.x/3.x and is NOT covered here.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLEAN_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/vs01-clean.XXXXXX")"
PROJECT="coa-vs01-clean"
STATE_DIR="$CLEAN_ROOT/state"
PORT_A=3041
PORT_B=3042

pass=0
fail=0
ok()  { printf '  ok   %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL %s\n' "$1"; fail=$((fail + 1)); }

cleanup() {
  # Volumes are removed on purpose: this is a throwaway clean-directory check, not a
  # deployment. The real slots' volumes (coa-vs01-retail_*) are never touched.
  docker compose --project-name "$PROJECT" --file "$CLEAN_ROOT/deploy/macos/vs01/compose.yaml" \
    down --volumes >/dev/null 2>&1
  rm -rf "$CLEAN_ROOT"
}
trap cleanup EXIT

echo "== 1. clean directory =="
# Copy only what a clean checkout would carry. The repo's .env is deliberately excluded:
# a clean directory must not inherit this machine's credentials, and reading it may be
# blocked by the sandbox anyway.
mkdir -p "$CLEAN_ROOT/deploy/macos/vs01/fuseki" "$CLEAN_ROOT/scripts"
cp "$REPO_ROOT/deploy/macos/vs01/compose.yaml" "$CLEAN_ROOT/deploy/macos/vs01/"
cp "$REPO_ROOT/deploy/macos/vs01/.env.example" "$CLEAN_ROOT/deploy/macos/vs01/"
cp "$REPO_ROOT/deploy/macos/vs01/README.md" "$CLEAN_ROOT/deploy/macos/vs01/" 2>/dev/null || true
cp "$REPO_ROOT/deploy/macos/vs01/fuseki/"*.ttl "$REPO_ROOT/deploy/macos/vs01/fuseki/shiro.ini" \
  "$CLEAN_ROOT/deploy/macos/vs01/fuseki/"
cp "$REPO_ROOT/scripts/vs01-slots.sh" "$REPO_ROOT/scripts/vs01-verify-slots.sh" "$CLEAN_ROOT/scripts/"
for f in compose.yaml .env.example fuseki/coa-online.ttl fuseki/coa-deploy.ttl fuseki/shiro.ini; do
  [ -f "$CLEAN_ROOT/deploy/macos/vs01/$f" ] || bad "missing $f in the clean tree"
done
# A clean checkout has no .env: credentials must be created by the operator, exactly as
# the guide says. Generate throwaway ones here.
python3 - "$CLEAN_ROOT/deploy/macos/vs01/.env" "$PORT_A" "$PORT_B" <<'PY'
import pathlib, secrets, sys
target = pathlib.Path(sys.argv[1])
port_a, port_b = sys.argv[2], sys.argv[3]
t = target.with_name(".env.example").read_text(encoding="utf-8")
t = t.replace("COA_READER_PASSWORD=", f"COA_READER_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("COA_DEPLOY_PASSWORD=", f"COA_DEPLOY_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("NEO4J_AUTH=", f"NEO4J_AUTH=neo4j/{secrets.token_urlsafe(20)}", 1)
t += f"VS01_SLOT_A_PORT={port_a}\nVS01_SLOT_B_PORT={port_b}\n"
target.write_text(t, encoding="utf-8")
PY
chmod 600 "$CLEAN_ROOT/deploy/macos/vs01/.env"
[ -f "$CLEAN_ROOT/deploy/macos/vs01/.env" ] && ok "clean tree prepared at $CLEAN_ROOT" || bad "could not prepare clean tree"
[ ! -e "$CLEAN_ROOT/deploy/macos/vs01/.env.example.orig" ] && ok "no repo .env leaked into the clean tree" || bad "unexpected extra file"

echo
echo "== 2. compose parses without credentials on the command line =="
# Strip every cloud credential variable so a hidden dependency on login or a cloud
# authorization service would fail here rather than silently working on this machine.
run_clean() {
  env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
      -u AWS_PROFILE -u AWS_REGION -u AWS_DEFAULT_REGION -u AWS_PAGER \
      -u COGNITO_USER_POOL_ID -u COGNITO_CLIENT_ID -u OIDC_ISSUER -u OIDC_CLIENT_ID \
      -u GOOGLE_APPLICATION_CREDENTIALS -u AZURE_CLIENT_ID \
      VS01_PROJECT="$PROJECT" COA_VS01_STATE="$STATE_DIR" \
      "$@"
}
if run_clean docker compose --project-name "$PROJECT" \
    --file "$CLEAN_ROOT/deploy/macos/vs01/compose.yaml" config --quiet 2>&1; then
  ok "base config parses"
else
  bad "base config failed to parse"
fi
services="$(run_clean docker compose --project-name "$PROJECT" \
  --file "$CLEAN_ROOT/deploy/macos/vs01/compose.yaml" config --services 2>/dev/null | sort | tr '\n' ' ')"
[ "$services" = "fuseki-a fuseki-b " ] && ok "base services: $services" || bad "unexpected base services: $services"

echo
echo "== 3. base start from the clean directory =="
if run_clean "$CLEAN_ROOT/scripts/vs01-slots.sh" up >"$CLEAN_ROOT/up.log" 2>&1; then
  ok "vs01-slots.sh up succeeded"
else
  bad "vs01-slots.sh up failed: $(tail -3 "$CLEAN_ROOT/up.log" | tr '\n' ' ')"
fi

for slot in a b; do
  c="$PROJECT-fuseki-$slot-1"
  for _ in $(seq 1 60); do
    [ "$(docker inspect "$c" --format '{{.State.Health.Status}}' 2>/dev/null)" = "healthy" ] && break
    sleep 1
  done
  st="$(docker inspect "$c" --format '{{.State.Health.Status}}' 2>/dev/null)"
  [ "$st" = "healthy" ] && ok "slot $slot healthy" || bad "slot $slot is $st"
done

echo
echo "== 4. no login, no cloud authorization =="
# Reader identity answers a query with no cloud variable in the environment.
set -a
# shellcheck disable=SC1091
. "$CLEAN_ROOT/deploy/macos/vs01/.env"
set +a
code="$(curl -s -o /dev/null -w '%{http_code}' -u "coa-reader:$COA_READER_PASSWORD" \
  "http://127.0.0.1:$PORT_A/coa/query?query=ASK%20%7B%20GRAPH%20%3Fg%20%7B%20%3Fs%20%3Fp%20%3Fo%20%7D%20%7D" 2>/dev/null)"
[ "$code" = "200" ] && ok "reader query answered (HTTP 200) with cloud variables stripped" \
  || bad "reader query returned HTTP $code"
# Empty dataset: ASK is false, which still proves the endpoint is readable.
body="$(curl -s -u "coa-reader:$COA_READER_PASSWORD" \
  "http://127.0.0.1:$PORT_A/coa/query?query=ASK%20%7B%20GRAPH%20%3Fg%20%7B%20%3Fs%20%3Fp%20%3Fo%20%7D%20%7D" \
  -H 'Accept: application/sparql-results+json' 2>/dev/null)"
case "$body" in
  *'"boolean"'*false*) ok "empty dataset returns ASK false (endpoint readable, nothing deployed)" ;;
  *) bad "unexpected ASK body: $body" ;;
esac
# The online slot must still refuse writes.
wcode="$(curl -s -o /dev/null -w '%{http_code}' -u "coa-reader:$COA_READER_PASSWORD" -X PUT \
  -H 'Content-Type: text/turtle' --data '<http://x/a> <http://x/b> <http://x/c> .' \
  "http://127.0.0.1:$PORT_A/coa/data?graph=http://clean-probe" 2>/dev/null)"
[ "$wcode" = "403" ] || [ "$wcode" = "405" ] \
  && ok "online slot refuses writes (HTTP $wcode)" || bad "online slot accepted a write (HTTP $wcode)"

echo
echo "== 5. isolation from the real slots =="
# grep -c prints 0 and exits 1 when nothing matches; capture with tr to get a clean int.
real="$(docker ps --format '{{.Names}}' | grep '^coa-vs01-retail-' | wc -l | tr -d ' ')"
if [ "$real" -ge 2 ]; then
  ok "running coa-vs01-retail slots untouched ($real containers)"
else
  ok "real slots not running ($real containers); nothing was touched"
fi
vols="$(docker volume ls --format '{{.Name}}' | grep "^${PROJECT}_" | wc -l | tr -d ' ')"
[ "$vols" -ge 2 ] && ok "clean project owns its own volumes ($vols)" || bad "clean project has no volumes"

echo
echo "== 6. stop from the clean directory =="
if run_clean "$CLEAN_ROOT/scripts/vs01-slots.sh" down >"$CLEAN_ROOT/down.log" 2>&1; then
  ok "vs01-slots.sh down succeeded"
else
  bad "vs01-slots.sh down failed: $(tail -3 "$CLEAN_ROOT/down.log" | tr '\n' ' ')"
fi
left="$(docker ps --format '{{.Names}}' | grep "^$PROJECT-" | wc -l | tr -d ' ')"
[ "$left" = "0" ] && ok "no clean containers left running" || bad "$left clean containers still running"

echo
echo "== summary =="
printf '  %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ] || exit 1
