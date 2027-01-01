#!/usr/bin/env bash
# Run in the disposable Linux cache volume. Only export third-party inputs.
set -euo pipefail
cd /work/cache
echo "33e7dfa7a1f04d58405ee12ae19e2c6fc2a91497cf2e56fa68f1875a95cbf220  openapi/openapi-generator-cli-7.12.0.jar" > SHA256SUMS
sha256sum --check SHA256SUMS >&2
shopt -s nullglob
exclude=()
for metadata in uv/archive-v*/**/coa_*.dist-info; do
  exclude+=("--exclude=cache/${metadata%/*}")
done
cd /work
tar --hard-dereference -cf - "${exclude[@]}" --exclude='*/sdists-v*/editable' --exclude='*.lock' \
  --exclude='*/.tmp*' --exclude='*/gc.properties' \
  cache/SHA256SUMS cache/openapi cache/pnpm cache/uv \
  cache/gradle/wrapper cache/gradle/caches/modules-2 cache/gradle/caches/*/generated-gradle-jars
