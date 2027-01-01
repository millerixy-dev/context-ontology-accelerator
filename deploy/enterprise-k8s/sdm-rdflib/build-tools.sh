#!/usr/bin/env bash
# Rebuild from a committed checkout, with a clean, private amd64 dependency cache.
set -euo pipefail
cd "$(dirname "$0")/../../.."
route=deploy/enterprise-k8s/sdm-rdflib
repo=registry-3rd.xhszjs.com/szcx_yypt/coa-build-tools
base="${BASE_IMAGE:-$repo:amd64-v1}"
tag="${TOOLS_IMAGE:-$repo:amd64-v2}"
revision="$(git rev-parse --verify HEAD)"
tmp="$(mktemp -d)"
volume="$(docker volume create)"
cleanup() {
  docker volume rm "$volume" >/dev/null
  rm -rf "$tmp"
}
trap cleanup EXIT
mkdir "$tmp/context"
git archive "$revision" > "$tmp/source.tar"
run=(docker run --rm -i --platform linux/amd64 -v "$volume:/work" -w /work/src)
"${run[@]}" -e CI=true -e GRADLE_USER_HOME=/work/cache/gradle \
  -e SMITHY_MAVEN_MIRROR=https://repo.huaweicloud.com/repository/maven \
  -e OPENAPI_GENERATOR_HOME=/work/cache/openapi \
  -e npm_config_store_dir=/work/cache/pnpm -e UV_CACHE_DIR=/work/cache/uv \
  "$base" bash -ec '
    tar xf -
    sed -i "s|^distributionUrl=.*|distributionUrl=https://repo.huaweicloud.com/gradle/gradle-9.4.1-bin.zip|" models/gradle/wrapper/gradle-wrapper.properties
    bash scripts/smithy-generate.sh
    python3 deploy/enterprise-k8s/sdm-rdflib/verify_spacy_model.py --sync
  ' < "$tmp/source.tar"
"${run[@]}" --network none "$base" bash < "$route/export-tools-cache.sh" | python3 "$route/split_tools_cache.py" "$tmp/context"
docker build --platform linux/amd64 --network none --build-arg BASE_IMAGE="$base" \
  -f "$route/Tools.Dockerfile" -t "$tag" "$tmp/context"
docker build --platform linux/amd64 --network none --build-arg TOOLS_IMAGE="$tag" \
  -f "$route/Prepare.Dockerfile" -t "coa-prepare:$revision" - < "$tmp/source.tar"
if [[ "${PUSH:-0}" == 1 ]]; then
  docker push "$tag"
fi
