#!/usr/bin/env bash
# Isolated image checks; never connect to a deployed SDM or identity provider.
set -euo pipefail
repo="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$repo"
tag="${1:-local}"
platform="${COA_BUILD_PLATFORM:-linux/amd64}"
route=deploy/enterprise-k8s/sdm-rdflib
docker run --rm --platform "$platform" --network none -i "coa-sdm-backend:$tag" python - \
  < "$route/full/smoke-scan-image.py"
docker run --rm --platform "$platform" --network none "coa-sdm-backend:$tag" \
  python -m sdm_connector.sql_serve --help >/dev/null
name="coa-sdm-web-smoke-$$-$RANDOM"
config="$(mktemp -d)"
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  rm -rf "$config"
}
trap cleanup EXIT
printf '{"region":"us-east-1","authority":"http://127.0.0.1:8081","clientId":"fixture"}\n' > "$config/runtime-config.json"
chmod 755 "$config"
chmod 644 "$config/runtime-config.json"
docker run --rm -d --platform "$platform" --network none --name "$name" \
  --add-host coa-sdm-api:127.0.0.1 \
  -v "$config/runtime-config.json:/usr/share/nginx/html/runtime-config.json:ro" "coa-sdm-web:$tag" >/dev/null
for attempt in {1..30}; do
  if docker exec "$name" wget -q -O /dev/null http://127.0.0.1:8080/runtime-config.json; then break; fi
  if [[ "$attempt" == 30 ]]; then docker logs "$name"; exit 1; fi
  sleep 1
done
docker exec "$name" wget -q -O /dev/null http://127.0.0.1:8080/namespaces/fixture
