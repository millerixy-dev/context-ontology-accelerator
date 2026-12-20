#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Remove the isolated Keycloak container created by prepare.sh. The realm
# data lives only inside the container; removal also erases the test realm,
# its clients and the temporary acceptance user.

set -euo pipefail

CONTAINER="coa-vs-auth02-keycloak"

if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  docker rm -f "$CONTAINER" >/dev/null
  echo "removed $CONTAINER"
else
  echo "$CONTAINER not present; nothing to clean"
fi
