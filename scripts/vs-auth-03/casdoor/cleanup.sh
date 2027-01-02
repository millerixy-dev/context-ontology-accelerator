#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Remove the isolated Casdoor resources created by prepare.sh: both
# containers, the private network and the 0700 state directory that holds the
# rendered init data and every generated key.

set -euo pipefail

CONTAINER="coa-vs-auth03-casdoor"
DB_CONTAINER="coa-vs-auth03-casdoor-db"
NETWORK="coa-vs-auth03-net"
STATE="${COA_VSAUTH03_STATE:-${HOME}/.coa-vs-auth03-casdoor}"

for name in "$CONTAINER" "$DB_CONTAINER"; do
  if docker ps -a --format '{{.Names}}' | grep -qx "$name"; then
    docker rm -f "$name" >/dev/null
    echo "removed $name"
  else
    echo "$name not present; nothing to clean"
  fi
done

if docker network inspect "$NETWORK" >/dev/null 2>&1; then
  docker network rm "$NETWORK" >/dev/null
  echo "removed $NETWORK"
fi

if [[ -d "$STATE" ]]; then
  rm -rf "$STATE"
  echo "removed $STATE"
fi
