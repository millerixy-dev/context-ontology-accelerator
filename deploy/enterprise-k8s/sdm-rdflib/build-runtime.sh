#!/usr/bin/env bash
# Run on a connected amd64 builder when runtime dependencies or OS patches change.
set -euo pipefail
cd "$(dirname "$0")/../../.."
route=deploy/enterprise-k8s/sdm-rdflib
image="${RUNTIME_IMAGE:-registry-3rd.xhszjs.com/szcx_yypt/coa-backend-runtime:amd64-v1}"
arguments=()
for parameter in AMAZONLINUX_IMAGE AL2023_RPM_BASEURL PIP_INDEX_URL UV_DEFAULT_INDEX; do
  if [[ -n "${!parameter:-}" ]]; then arguments+=(--build-arg "$parameter"); fi
done
docker build --platform linux/amd64 ${arguments[@]+"${arguments[@]}"} \
  -f "$route/Runtime.Dockerfile" -t "$image" .
if [[ "${PUSH:-0}" == 1 ]]; then docker push "$image"; fi
