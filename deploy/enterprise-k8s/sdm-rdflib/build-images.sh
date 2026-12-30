#!/usr/bin/env bash
# Build three release images from the same checkout. Smithy and Web dist are build inputs.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$repo"

tag="${1:-local}"
if [[ ! "$tag" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$ ]]; then
  echo "Invalid image tag" >&2
  exit 2
fi
test -f smithy-generated/control-plane-python-server/pyproject.toml
test -f packages/web-app/dist/index.html

route=deploy/enterprise-k8s/sdm-rdflib
docker build -f packages/ontology-engine/Dockerfile -t "coa-ontology-engine:$tag" .
docker build -f packages/context-manager/Dockerfile -t "coa-serve:$tag" .
docker build -f "$route/Dockerfile" --target engine --build-arg "ENGINE_IMAGE=coa-ontology-engine:$tag" \
  -t "coa-sdm-ttl-engine:$tag" .
docker build -f "$route/Dockerfile" --target query --build-arg "QUERY_IMAGE=coa-serve:$tag" \
  -t "coa-sdm-ttl-query:$tag" .
docker build -f "$route/Web.Dockerfile" -t "coa-sdm-web:$tag" .
