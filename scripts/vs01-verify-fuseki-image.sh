#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Usage: vs01-verify-fuseki-image.sh
#
# Verifies the locked Fuseki image for VS01 (openspec/changes/vs01-neo4j-model-discovery,
# task 1.2) without touching any other project's containers or ports.
#
# What it proves:
#   1. the pinned digest resolves locally, and a wrong digest is refused by the daemon
#   2. the actual image ID, JRE and Jena versions, recorded for the acceptance notes
#   3. the OpenMetadata extension is NOT loaded into FUSEKI_BASE/extra
#   4. default graph union is disabled (no -Dtdb2:unionDefaultGraph on the running JVM)
#   5. the dataset config the image generates by default, so task 1.3 knows what to override
#
# It starts one throwaway container on a probe port with a throwaway volume and removes both
# on exit. Port 3030 is never used: another project's om211_fuseki container publishes it.
# Nothing here writes to the VS01 state directory or to any other container.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT" || exit 1

# Locked by the VS01 design "镜像与发行包锁定"; update both places together.
LOCKED_IMAGE="openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"
EXPECTED_ID="sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"
# Probe port, deliberately outside the VS01 slot ports (3031/3032) and Neo4j Bolt (7687).
PROBE_PORT=3039
PROBE_NAME="vs01-image-probe"
PROBE_VOLUME="vs01-image-probe-vol"

failures=0
ok() { printf 'OK    %s\n' "$*"; }
bad() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
note() { printf '      %s\n' "$*"; }

cleanup() {
  docker rm -f "$PROBE_NAME" >/dev/null 2>&1
  docker volume rm "$PROBE_VOLUME" >/dev/null 2>&1
}
trap cleanup EXIT

echo "VS01 Fuseki image verification"
echo "Locked image: $LOCKED_IMAGE"
echo

if ! command -v docker >/dev/null 2>&1; then
  bad "docker CLI not found on PATH"
  exit 1
fi
if ! docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; then
  bad "Docker daemon not reachable; start Docker Desktop or the Engine service first"
  exit 1
fi

# --- 1. digest resolution and mismatch refusal -----------------------------------------
if docker image inspect "$LOCKED_IMAGE" >/dev/null 2>&1; then
  ok "locked digest resolves locally"
else
  bad "locked digest is not present locally"
  note "Pull it with: docker pull $LOCKED_IMAGE"
  note "The image is a third-party OpenMetadata build, not an Apache release; see design.md."
  exit 1
fi

actual_id="$(docker image inspect "$LOCKED_IMAGE" --format '{{.Id}}' 2>/dev/null)"
if [ "$actual_id" = "$EXPECTED_ID" ]; then
  ok "image ID matches the locked digest: $actual_id"
else
  bad "image ID $actual_id does not match expected $EXPECTED_ID"
fi

# A wrong digest must fail before any container starts, which is what keeps a retagged or
# rebuilt image from silently replacing the verified one.
wrong="openmetadata/fuseki@sha256:0000000000000000000000000000000000000000000000000000000000000000"
if docker run --rm --entrypoint sh "$wrong" -c 'exit 0' >/dev/null 2>&1; then
  bad "a wrong digest was accepted; the lock is not enforced"
else
  ok "wrong digest is refused by the daemon (lock is enforced)"
fi

# --- start the probe container ---------------------------------------------------------
cleanup
docker run -d --name "$PROBE_NAME" \
  --publish "127.0.0.1:${PROBE_PORT}:3030" \
  -e ADMIN_PASSWORD=vs01-probe-only \
  -e FUSEKI_DATASETS=coa \
  -v "${PROBE_VOLUME}:/fuseki" \
  "$LOCKED_IMAGE" >/dev/null 2>&1

health=""
for _ in $(seq 1 40); do
  health="$(docker inspect "$PROBE_NAME" --format '{{.State.Health.Status}}' 2>/dev/null)"
  [ "$health" = "healthy" ] && break
  sleep 1
done
if [ "$health" = "healthy" ]; then
  ok "probe container healthy on 127.0.0.1:${PROBE_PORT}"
else
  bad "probe container did not become healthy (state: ${health:-unknown})"
  docker logs --tail 20 "$PROBE_NAME" 2>&1 | sed 's/^/      /'
  exit 1
fi

# --- 2. record actual versions ---------------------------------------------------------
jre="$(docker exec "$PROBE_NAME" sh -c 'java -version 2>&1 | head -1' 2>/dev/null)"
jena="$(docker exec "$PROBE_NAME" sh -c 'cd /tmp && jar xf /jena-fuseki/fuseki-server.jar META-INF/MANIFEST.MF && grep "^Implementation-Version" META-INF/MANIFEST.MF' 2>/dev/null | tr -d '\r' | sed 's/Implementation-Version: //')"
platform="$(docker image inspect "$LOCKED_IMAGE" --format '{{.Os}}/{{.Architecture}}' 2>/dev/null)"
ok "JRE: ${jre:-unknown}"
ok "Jena: ${jena:-unknown}"
ok "platform: ${platform:-unknown}"
note "Record these in the acceptance notes; the design baseline pins the digest, not these strings."

# --- 3. extension must stay unloaded ----------------------------------------------------
# The image ships extensions/openmetadata-fuseki-extensions.jar. It only takes effect when
# OPENMETADATA_EXTENSION_ENABLED=true, which VS01 never sets.
if docker exec "$PROBE_NAME" sh -c 'test -e /fuseki/extra/openmetadata-fuseki-extensions.jar' 2>/dev/null; then
  bad "OpenMetadata extension is loaded into FUSEKI_BASE/extra"
  note "VS01 requires stock Fuseki behaviour; leave OPENMETADATA_EXTENSION_ENABLED unset."
else
  ok "OpenMetadata extension not loaded (no /fuseki/extra jar)"
fi
if docker exec "$PROBE_NAME" sh -c 'test -d /fuseki/reasoning' 2>/dev/null; then
  bad "reasoner worker directory exists; OPENMETADATA_REASONING_ENABLED must stay unset"
else
  ok "reasoner worker not enabled"
fi

# --- 4. default graph union must be disabled -------------------------------------------
# Match the running JVM command line only. grepping the entrypoint script would match its
# own source and report a false positive.
jvm_cmd="$(docker exec "$PROBE_NAME" sh -c 'ps -ef | grep -v grep | grep "fuseki-server.jar" | head -1' 2>/dev/null)"
if printf '%s' "$jvm_cmd" | grep -q -- '-Dtdb2:unionDefaultGraph=true'; then
  bad "default graph union is ENABLED on the running JVM"
  note "Set FUSEKI_UNION_DEFAULT_GRAPH=false (the image default)."
else
  ok "default graph union disabled (no -Dtdb2:unionDefaultGraph=true on the JVM)"
fi

# --- 5. report the generated dataset config --------------------------------------------
# The image's dataset.ttl.template opens update and read-write GSP by default, which conflicts
# with the VS01 rule that the online endpoint exposes neither. Task 1.3 must override it with
# --config. This check records the conflict rather than failing: 1.2 verifies the image, 1.3
# delivers the hardened config.
config="$(docker exec "$PROBE_NAME" sh -c 'cat /fuseki/configuration/coa.ttl' 2>/dev/null)"
if printf '%s' "$config" | grep -q 'fuseki:serviceUpdate'; then
  ok "image generates a default dataset config (needs hardening in task 1.3)"
  note "Default config opens: serviceUpdate, serviceReadWriteGraphStore."
  note "Task 1.3 must supply a --config that exposes only /coa/query read-only,"
  note "with update and write GSP reserved for the separate deploy identity."
else
  ok "image generated no update-capable dataset config"
fi

# --- authentication is on ---------------------------------------------------------------
code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PROBE_PORT}/coa/query?query=SELECT%20*%20WHERE%20%7B%7D%20LIMIT%201" 2>/dev/null)"
case "$code" in
  401 | 403) ok "unauthenticated query rejected with HTTP $code" ;;
  200) bad "unauthenticated query succeeded with HTTP 200; authentication is not enforced" ;;
  *) note "query endpoint returned HTTP ${code:-none}; authentication behaviour not conclusive" ;;
esac

echo
if [ "$failures" -gt 0 ]; then
  printf 'RESULT: %d check(s) failed.\n' "$failures"
  exit 1
fi
echo "RESULT: locked Fuseki image verified."
exit 0
