#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Usage: vs01-preflight.sh
#
# Environment preflight for the VS01 local slice (openspec/changes/vs01-neo4j-model-discovery,
# task 1.1). Prints one line per check and exits non-zero when any required check fails, so a
# developer learns every problem in one run instead of one per attempt.
#
# Minimums are read from the files that already enforce them, so a bump in one place is picked
# up here rather than duplicated:
#   python  "requires-python" in pyproject.toml
#   uv      "required-version" under [tool.uv] in pyproject.toml
#   node    "engines.node" in package.json
# Reference versions that no repo file enforces (Docker CLI, Compose, SQLite runtime, Fuseki,
# Neo4j) come from the VS01 design version baseline and are reported, not enforced, except
# where the slice cannot work without them.
#
# Nothing here mutates the machine: no installs, no daemon start, no directory creation. The
# state directory is only checked for writability by probing an existing parent.
#
# Only ">=X.Y.Z" specifiers are understood; anything else is a parse failure, not a guess.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT" || exit 1

# Ports the VS01 Compose topology binds to 127.0.0.1 (design "Compose 拓扑"). 3030 is
# deliberately avoided: another project's om211_fuseki container already publishes it.
PORTS=(3031 3032 7687)
# Reference versions from the design version baseline; reported, not enforced.
REF_DOCKER_CLI="29.9.1"
REF_COMPOSE="5.6.0"
REF_SQLITE="3.47.1"

failures=0
warnings=0

ok() { printf 'OK    %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; warnings=$((warnings + 1)); }
bad() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
note() { printf '      %s\n' "$*"; }

# Succeeds when dotted version $1 >= $2 (numeric per component, missing = 0).
_version_ge() {
  local IFS=.
  # shellcheck disable=SC2206 # intentional split on dots
  local -a have=($1) want=($2)
  local i h w
  for ((i = 0; i < ${#have[@]} || i < ${#want[@]}; i++)); do
    h="${have[i]:-0}"
    w="${want[i]:-0}"
    # Strip any pre-release suffix (e.g. 0.13.4rc1 -> 0) rather than failing the compare.
    h="${h%%[!0-9]*}"
    w="${w%%[!0-9]*}"
    if ((10#${h:-0} > 10#${w:-0})); then return 0; fi
    if ((10#${h:-0} < 10#${w:-0})); then return 1; fi
  done
  return 0
}

# Reads ">=X.Y.Z" from a key inside a file. Prints the bare version, or nothing on parse failure.
_read_min() {
  local file="$1" pattern="$2"
  [ -f "$file" ] || return 1
  local raw
  raw="$(grep -E "$pattern" "$file" | head -1 | sed -E 's/.*"(>=)?([0-9]+\.[0-9]+(\.[0-9]+)?)".*/\2/')"
  case "$raw" in
    [0-9]*.[0-9]*) printf '%s' "$raw" ;;
    *) return 1 ;;
  esac
}

echo "VS01 local environment preflight"
echo "Repo: $REPO_ROOT"
echo

# --- CPU architecture -------------------------------------------------------------------
# Both locked image manifests carry linux/arm64 and linux/amd64; build for the host rather
# than forcing x86 emulation (design "镜像与发行包锁定").
arch="$(uname -m)"
case "$arch" in
  arm64 | aarch64 | x86_64)
    ok "CPU architecture: $arch (covered by the locked arm64/amd64 manifests)"
    ;;
  *)
    bad "CPU architecture: $arch is not covered by the locked image manifests"
    note "Recovery: use an arm64 or amd64 host; the pinned digests have no other platforms."
    ;;
esac

# --- Python -----------------------------------------------------------------------------
min_python="$(_read_min pyproject.toml '^requires-python' || true)"
if [ -z "$min_python" ]; then
  bad "Python: could not read requires-python from pyproject.toml"
  note "Recovery: check that pyproject.toml still declares requires-python = \">=X.Y\"."
else
  # Prefer the repo virtualenv, then python3 on PATH.
  py_bin=""
  if [ -x .venv/bin/python ]; then
    py_bin=".venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    py_bin="python3"
  fi
  if [ -z "$py_bin" ]; then
    bad "Python: no interpreter found (tried .venv/bin/python, python3)"
    note "Recovery: install Python >= $min_python, then run 'make setup' to create .venv."
  else
    have_python="$("$py_bin" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null || echo "")"
    if [ -z "$have_python" ]; then
      bad "Python: $py_bin exists but did not report a version"
      note "Recovery: recreate the environment with 'make setup'."
    elif _version_ge "$have_python" "$min_python"; then
      ok "Python: $have_python via $py_bin (requires >= $min_python)"
    else
      bad "Python: $have_python via $py_bin is below the required >= $min_python"
      note "Recovery: install Python >= $min_python and rerun 'make setup'."
    fi
  fi
fi

# --- uv ---------------------------------------------------------------------------------
min_uv="$(_read_min pyproject.toml '^required-version' || true)"
if [ -z "$min_uv" ]; then
  bad "uv: could not read [tool.uv] required-version from pyproject.toml"
  note "Recovery: check that pyproject.toml still declares required-version = \">=X.Y.Z\"."
elif ! command -v uv >/dev/null 2>&1; then
  bad "uv: not found on PATH (requires >= $min_uv)"
  note "Recovery: install uv >= $min_uv, then rerun this preflight."
else
  have_uv="$(uv --version 2>/dev/null | awk '{print $2}')"
  if [ -z "$have_uv" ]; then
    bad "uv: found on PATH but 'uv --version' produced no version"
    note "Recovery: reinstall uv; a broken shim on PATH will fail every uv command."
  elif _version_ge "$have_uv" "$min_uv"; then
    ok "uv: $have_uv (requires >= $min_uv)"
  else
    bad "uv: $have_uv is below the required >= $min_uv"
    note "Why: uv < $min_uv embeds roots that trust the compromised eMudhra/emSign"
    note "     intermediates (GHSA-hq85-5cpj-mr62), so pyproject.toml refuses to run with it."
    note "Recovery: upgrade uv to >= $min_uv, for example:"
    note "          brew upgrade uv                # Homebrew install"
    note "          uv self update                 # standalone installer"
    note "          curl -LsSf https://astral.sh/uv/install.sh | sh"
    note "Then confirm with 'uv --version' and rerun this preflight."
    note "Do not work around this by editing required-version; the floor is a security control."
  fi
fi

# --- SQLite runtime ---------------------------------------------------------------------
# The control library runs in the COA process on Python's bundled sqlite3, so what matters is
# the runtime version the interpreter actually links, not a system sqlite3 binary.
if [ -n "${py_bin:-}" ] && [ -x "$py_bin" ] || [ "${py_bin:-}" = "python3" ]; then
  have_sqlite="$("$py_bin" -c 'import sqlite3; print(sqlite3.sqlite_version)' 2>/dev/null || echo "")"
  if [ -z "$have_sqlite" ]; then
    bad "SQLite: could not read sqlite3.sqlite_version from $py_bin"
    note "Recovery: the interpreter has no usable sqlite3 module; install a full Python build."
  else
    ok "SQLite runtime: $have_sqlite via $py_bin (baseline reference $REF_SQLITE)"
    note "Record this actual runtime version; the design baseline value is a reference only."
  fi
else
  warn "SQLite: skipped, no usable Python interpreter to import sqlite3"
fi

# --- Node / pnpm / OpenSpec -------------------------------------------------------------
min_node="$(_read_min package.json '"node"' || true)"
if command -v node >/dev/null 2>&1; then
  have_node="$(node -v 2>/dev/null | sed 's/^v//')"
  if [ -n "$min_node" ] && ! _version_ge "$have_node" "$min_node"; then
    bad "Node: $have_node is below engines.node >= $min_node"
    note "Recovery: install Node >= $min_node (see .mise.toml)."
  else
    ok "Node: $have_node"
  fi
else
  bad "Node: not found on PATH"
  note "Recovery: install Node (see .mise.toml), then rerun this preflight."
fi

if command -v pnpm >/dev/null 2>&1; then
  ok "pnpm: $(pnpm -v 2>/dev/null)"
else
  bad "pnpm: not found on PATH"
  note "Recovery: install pnpm 10.34.5 as pinned in .mise.toml."
fi

# OpenSpec must come from the repo lock, not a global install of another version (AGENTS.md).
if [ -f package.json ] && grep -q '"@fission-ai/openspec"' package.json; then
  if command -v pnpm >/dev/null 2>&1; then
    have_os="$(pnpm exec openspec --version 2>/dev/null | tail -1)"
    if [ -n "$have_os" ]; then
      ok "OpenSpec: $have_os via 'pnpm exec openspec' (repo-locked)"
      if command -v openspec >/dev/null 2>&1; then
        global_os="$(openspec --version 2>/dev/null | tail -1)"
        if [ "$global_os" != "$have_os" ]; then
          warn "a global openspec $global_os is also on PATH; ignore it and use 'pnpm exec openspec'"
        fi
      fi
    else
      bad "OpenSpec: 'pnpm exec openspec --version' produced no output"
      note "Recovery: run 'pnpm install --frozen-lockfile' at the repo root."
    fi
  fi
fi

# --- Docker CLI, Compose, daemon --------------------------------------------------------
docker_cli=""
if command -v docker >/dev/null 2>&1; then
  docker_cli="$(docker --version 2>/dev/null | sed -E 's/^Docker version ([^,]+).*/\1/')"
  ok "Docker CLI: $docker_cli (baseline reference $REF_DOCKER_CLI)"
else
  bad "Docker CLI: not found on PATH"
  note "Recovery: install Docker Desktop or Docker Engine, then rerun this preflight."
fi

if command -v docker >/dev/null 2>&1; then
  compose_ver="$(docker compose version 2>/dev/null | sed -E 's/.*version (v?[0-9.]+).*/\1/')"
  if [ -n "$compose_ver" ]; then
    ok "Docker Compose: $compose_ver (baseline reference v$REF_COMPOSE)"
    # Compose profiles and named volumes are both required by the VS01 topology.
    if ! docker compose version 2>/dev/null | grep -qi 'compose version'; then
      warn "Compose plugin output was unexpected; confirm profiles and named volumes work"
    fi
  else
    bad "Docker Compose: 'docker compose version' failed"
    note "Recovery: install the Compose v2 plugin (Docker Desktop bundles it)."
  fi
fi

# The daemon check is separate from the CLI check on purpose: tasks 1.2-1.4 build images and
# start containers, and a CLI without a daemon fails late with a socket error.
if command -v docker >/dev/null 2>&1; then
  server_ver="$(docker info --format '{{.ServerVersion}}' 2>/dev/null)"
  if [ -n "$server_ver" ] && [ "$server_ver" != "<no value>" ]; then
    server_arch="$(docker info --format '{{.OSType}}/{{.Architecture}}' 2>/dev/null)"
    ok "Docker daemon: Engine $server_ver ($server_arch)"
    # uname reports arm64 where the Engine reports aarch64 for the same architecture, so
    # normalise before comparing; a real mismatch means emulated (slow) builds.
    norm_host="$arch"
    norm_daemon="${server_arch#linux/}"
    [ "$norm_host" = "arm64" ] && norm_host="aarch64"
    [ "$norm_daemon" = "arm64" ] && norm_daemon="aarch64"
    if [ -n "$norm_host" ] && [ "$norm_daemon" != "$norm_host" ]; then
      warn "daemon reports $server_arch but host is $arch; expect slow emulated builds"
    fi
  else
    bad "Docker daemon: not reachable"
    note "Why: the CLI is installed but no Engine is listening on the Docker socket, so image"
    note "     builds (task 1.2) and Compose slots (task 1.3) cannot run."
    note "Recovery: start Docker Desktop (macOS/Windows) or the service, then confirm with:"
    note "          docker info --format '{{.ServerVersion}}'"
    note "          docker run --rm hello-world"
    note "Then rerun this preflight. Tasks 1.2-1.4 stay blocked until the daemon answers."
  fi
fi

# --- Ports ------------------------------------------------------------------------------
# Only report conflicts; binding to 127.0.0.1 is enforced by the Compose file in task 1.3.
port_conflict=0
for p in "${PORTS[@]}"; do
  holders="$(lsof -nP -iTCP:"$p" -sTCP:LISTEN 2>/dev/null | tail -n +2 | awk '{print $1" (pid "$2")"}' | head -3)"
  if [ -n "$holders" ]; then
    bad "port $p is already in use by: $holders"
    # Docker publishes ports through its own proxy process, so name the container that owns
    # the mapping: a conflict is often another project's stack rather than a stray process.
    if command -v docker >/dev/null 2>&1; then
      owner="$(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -F -- ":$p->" | awk '{print $1}' | head -3)"
      if [ -n "$owner" ]; then
        note "Docker container publishing $p: $owner"
        note "If this belongs to another project, stop it or move the VS01 host port;"
        note "do not stop containers this slice did not create."
      fi
    fi
    note "Recovery: stop that process, or change the host port in the VS01 Compose file."
    port_conflict=1
  fi
done
if [ "$port_conflict" -eq 0 ]; then
  ok "ports ${PORTS[*]}: free (Fuseki slots A/B and Neo4j Bolt)"
fi

# --- State directory --------------------------------------------------------------------
# <state> holds control.sqlite3 and the immutable ontology revisions, and must sit outside the
# source tree and any container writable layer (design "快照与控制库").
state_dir="${COA_VS01_STATE:-}"
if [ -z "$state_dir" ]; then
  warn "state directory: COA_VS01_STATE is not set"
  note "Set it to a persistent path outside this repo, for example:"
  note "          export COA_VS01_STATE=\"\$HOME/.coa-vs01\""
  note "It will hold control.sqlite3 and ontologies/<domain>/{definitions,releases}."
else
  case "$state_dir" in
    "$REPO_ROOT" | "$REPO_ROOT"/*)
      bad "state directory: $state_dir is inside the source tree"
      note "Why: revisions must survive a clean checkout and never land in a container layer."
      note "Recovery: point COA_VS01_STATE outside $REPO_ROOT."
      ;;
    *)
      probe="$state_dir"
      while [ -n "$probe" ] && [ ! -d "$probe" ]; do probe="$(dirname "$probe")"; done
      if [ -z "$probe" ] || [ "$probe" = "/" ]; then
        bad "state directory: no existing parent for $state_dir"
        note "Recovery: create the parent directory, then rerun this preflight."
      elif [ ! -w "$probe" ]; then
        bad "state directory: $probe is not writable"
        note "Recovery: choose a writable location or fix permissions on $probe."
      else
        ok "state directory: $state_dir (parent $probe is writable)"
        if [ ! -d "$state_dir" ]; then
          note "Not created yet; the local init command creates it (task 1.6)."
        fi
      fi
      ;;
  esac
fi

echo
if [ "$failures" -gt 0 ]; then
  printf 'RESULT: %d check(s) failed, %d warning(s). Fix the FAIL lines and rerun.\n' "$failures" "$warnings"
  exit 1
fi
printf 'RESULT: all required checks passed (%d warning(s)).\n' "$warnings"
exit 0
