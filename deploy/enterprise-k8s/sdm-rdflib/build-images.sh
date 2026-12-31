#!/usr/bin/env bash
# Two release images; Serve is an internal build base, not a third deliverable.
set -euo pipefail
repo="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$repo"
tag="${1:-local}"
platform="${COA_BUILD_PLATFORM:-linux/amd64}"
if [[ ! "$tag" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$ ]]; then
  echo "Invalid image tag" >&2
  exit 2
fi
case "$platform" in
  linux/amd64|linux/arm64) ;;
  *) echo "Unsupported build platform: $platform" >&2; exit 2 ;;
esac
test -f smithy-generated/control-plane-python-server/pyproject.toml
test -f smithy-generated/openapi/openapi/ControlPlaneService.openapi.json
test -f packages/web-app/dist/index.html
test -f deploy/enterprise-k8s/sdm-rdflib/unified_api.py
route=deploy/enterprise-k8s/sdm-rdflib
build_args=(--platform "$platform")
for argument in AMAZONLINUX_IMAGE AL2023_RPM_BASEURL PIP_INDEX_URL UV_DEFAULT_INDEX; do
  if [[ -n "${!argument:-}" ]]; then build_args+=(--build-arg "$argument"); fi
done
docker build "${build_args[@]}" -f packages/context-manager/Dockerfile \
  -t "coa-serve:$tag" .
docker build "${build_args[@]}" -f "$route/Dockerfile" \
  --build-arg "SERVE_IMAGE=coa-serve:$tag" -t "coa-sdm-backend:$tag" .
docker build --platform "$platform" -f "$route/Web.Dockerfile" -t "coa-sdm-web:$tag" .
for image in coa-sdm-backend coa-sdm-web; do
  actual="$(docker image inspect "$image:$tag" --format '{{.Os}}/{{.Architecture}}')"
  if [[ "$actual" != "$platform" ]]; then
    echo "$image platform mismatch: expected $platform, got $actual" >&2
    exit 1
  fi
done
