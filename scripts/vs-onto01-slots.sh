#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Usage: vs-onto01-slots.sh <command> [args]
#
#   up                     start both slots with the read-only online config
#   deploy <a|b>           switch one slot to the write config (candidate loading)
#   seal <a|b>             switch one slot back to the read-only config
#   status                 show slots, ports, volumes and the config each slot runs
#   down                   stop containers and KEEP the volumes
#
# Manages the two rotatable Fuseki slots dedicated to VS-ONTOLOGY-01
# (docs/architecture/authorization/vs-ontology-01-local-ops.md).
# VS01's own slots (coa-vs01-retail, ports 3031/3032) are in use and are
# never touched by this script.
#
# Same two constraints as vs01-slots.sh:
#   1. shiro.ini is a TEMPLATE; the rendered copy goes into the state directory.
#      envsubst is not required: the two placeholders are rendered with sed.
#   2. Switching a slot's config means recreating that one container; the dataset
#      directory on the volume is untouched and the other slot keeps serving.
#
# Credentials come from deploy/macos/vs-onto01/.env (gitignored), generated on first
# run. Never pass them on the command line.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="$REPO_ROOT/deploy/macos/vs-onto01"
COMPOSE_FILE="$DEPLOY_DIR/compose.yaml"
TEMPLATE="$DEPLOY_DIR/fuseki/shiro.ini"
ENV_FILE="$DEPLOY_DIR/.env"
IMAGE="openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"

PROJECT="${VS_ONTO01_PROJECT:-coa-vs-onto01}"
STATE_DIR="${COA_VS_ONTO01_STATE:-$HOME/.coa-vs-onto01}"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
note() { printf '      %s\n' "$*"; }

[ -f "$COMPOSE_FILE" ] || fail "compose file not found: $COMPOSE_FILE"
[ -f "$TEMPLATE" ] || fail "shiro template not found: $TEMPLATE"

if [ ! -f "$ENV_FILE" ]; then
  note "no $ENV_FILE; generating random credentials (gitignored)"
  mkdir -p "$DEPLOY_DIR"
  READER="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  DEPLOY_PW="$(LC_ALL=C openssl rand -base64 30 2>/dev/null || LC_ALL=C openssl rand -hex 24)"
  [ "$READER" != "$DEPLOY_PW" ] || fail "generated identical passwords; rerun"
  umask 177
  printf 'COA_READER_PASSWORD=%s\nCOA_DEPLOY_PASSWORD=%s\n' "$READER" "$DEPLOY_PW" > "$ENV_FILE"
  umask 022
fi

set -a
# shellcheck disable=SC1090 # path is fixed and operator-owned
. "$ENV_FILE"
set +a
[ -n "${COA_READER_PASSWORD:-}" ] || fail "COA_READER_PASSWORD is empty in $ENV_FILE"
[ -n "${COA_DEPLOY_PASSWORD:-}" ] || fail "COA_DEPLOY_PASSWORD is empty in $ENV_FILE"
[ "$COA_READER_PASSWORD" != "$COA_DEPLOY_PASSWORD" ] || fail "reader and deploy passwords must differ"

RENDER_DIR="$STATE_DIR/fuseki"
mkdir -p "$RENDER_DIR" || fail "cannot create $RENDER_DIR"
RENDERED="$RENDER_DIR/shiro.ini"

# Render the two placeholders with sed (envsubst is not assumed on this host).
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

slot_service() {
  case "$1" in
    a) printf 'fuseki-a' ;;
    b) printf 'fuseki-b' ;;
    *) fail "unknown slot '$1' (expected a or b)" ;;
  esac
}

# Seeds the rendered shiro.ini into a slot's volume at $FUSEKI_BASE/shiro.ini,
# the only path Fuseki reads. Bind-mounting onto the volume path loses the race
# with the image entrypoint (see vs01-slots.sh), so it is copied in instead.
seed_shiro() {
  local slot="$1" volume
  volume="${PROJECT}_tdb-${slot}"
  docker volume create "$volume" >/dev/null 2>&1 || fail "cannot create volume $volume"
  docker run --rm --user 1000:1000 \
    -v "$volume:/fuseki" \
    -v "$RENDERED:/seed/shiro.ini:ro" \
    --entrypoint sh \
    "$IMAGE" \
    -c 'cp /seed/shiro.ini /fuseki/shiro.ini && chmod 640 /fuseki/shiro.ini' \
    || fail "seeding shiro.ini into $volume failed"
  local size
  size="$(docker run --rm -v "$volume:/fuseki" --entrypoint sh \
    "$IMAGE" -c 'wc -c < /fuseki/shiro.ini' 2>/dev/null | tr -d ' ')"
  [ "${size:-0}" -gt 0 ] || fail "seeded shiro.ini in $volume is empty"
}

slot_config_file() {
  case "$1" in
    deploy) echo "coa-deploy.ttl" ;;
    seal|online) echo "coa-online.ttl" ;;
    *) fail "unknown slot config $1" ;;
  esac
}

# Sets the --config for one slot by rewriting that service's command in a
# per-slot override file. Only the named slot is recreated.
set_slot_config() {
  local slot="$1" config="$2" service
  service="$(slot_service "$slot")"
  cat > "$RENDER_DIR/slot-$slot.override.yaml" <<EOF
# Generated by vs-onto01-slots.sh for slot $slot.
# fuseki-server must stay first: the image entrypoint ends with \`exec "\$@"\`.
services:
  $service:
    command: ["/jena-fuseki/fuseki-server", "--config=/etc/coa-fuseki/$config"]
EOF
}

compose_slot() {
  local slot="$1"
  shift
  docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" \
    --file "$RENDER_DIR/slot-$slot.override.yaml" "$@"
}

cmd_up() {
  render_shiro
  seed_shiro a
  seed_shiro b
  compose up -d fuseki-a fuseki-b || fail "compose up failed"
  note "slots up: a=127.0.0.1:3033 b=127.0.0.1:3034 (online, read-only config)"
}

cmd_switch() {
  local slot="$1" config="$2"
  render_shiro
  [ "$config" = "deploy" ] && seed_shiro "$slot"
  set_slot_config "$slot" "$(slot_config_file "$config")"
  compose_slot "$slot" up -d --force-recreate "$(slot_service "$slot")" || fail "cannot switch slot $slot"
  note "slot $slot now runs $(slot_config_file "$config")"
}

cmd_down() {
  compose down || fail "compose down failed"
  note "containers stopped; volumes ${PROJECT}_tdb-a/b kept"
}

cmd_status() {
  compose ps
}

case "${1:-}" in
  up) cmd_up ;;
  deploy) cmd_switch "${2:-}" deploy ;;
  seal) cmd_switch "${2:-}" seal ;;
  down) cmd_down ;;
  status) cmd_status ;;
  *) fail "usage: vs-onto01-slots.sh <up|deploy a|b|seal a|b|status|down>" ;;
esac
