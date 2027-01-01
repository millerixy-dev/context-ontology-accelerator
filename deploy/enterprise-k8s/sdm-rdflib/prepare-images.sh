#!/usr/bin/env bash
# Generate the Docker inputs in the same checkout used by the image builds.
set -euo pipefail
cd "$(dirname "$0")/../../.."

missing=()
for tool in python3 java node pnpm kubectl curl; do
  if ! command -v "$tool" >/dev/null; then
    missing+=("$tool")
  fi
done
if (( ${#missing[@]} > 0 )); then
  echo "Missing build tools in the Shell step: ${missing[*]}" >&2
  exit 1
fi
echo "--- CI env diagnostics ---"
python3 --version
node --version
java -version
pnpm_version="$(pnpm --version)"
echo "pnpm $pnpm_version"
[[ "$pnpm_version" == 10.34.5 ]] || { echo "Expected pnpm 10.34.5" >&2; exit 1; }

export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  python3 -m pip --version
  python3 -m pip install --user --only-binary=:all: "uv==0.13.4" \
    || python3 -m pip install --user --only-binary=:all: "uv==0.13.4" \
      --index-url https://mirrors.huaweicloud.com/repository/pypi/simple \
    || python3 -m pip install --user --only-binary=:all: "uv==0.13.4" \
      --index-url https://pypi.org/simple
  hash -r
fi
uv --version
echo "--- end diagnostics ---"

if [[ "${COA_VENDOR_SPACY_MODEL:-}" == 1 ]]; then
  # A different default index forces uv to resolve direct GitHub URLs again.
  unset UV_DEFAULT_INDEX UV_INDEX_URL
elif [[ -z "${UV_DEFAULT_INDEX:-}" ]]; then
  index="${PIP_INDEX_URL:-$(python3 -m pip config get global.index-url 2>/dev/null || true)}"
  if [[ -n "$index" ]]; then
    export UV_DEFAULT_INDEX="$index"
  else
    unset UV_DEFAULT_INDEX
  fi
fi

bash scripts/smithy-generate.sh
pnpm install --frozen-lockfile
if [[ "${COA_VENDOR_SPACY_MODEL:-}" == 1 ]]; then
  python3 deploy/enterprise-k8s/sdm-rdflib/verify_spacy_model.py --sync
else
  uv sync --locked --all-packages --python 3.12
fi
pnpm --filter @coa/shared build
pnpm --filter coa-web-app build

for input in \
  smithy-generated/control-plane-python-server/pyproject.toml \
  smithy-generated/openapi/openapi/ControlPlaneService.openapi.json \
  packages/web-app/dist/index.html \
  deploy/enterprise-k8s/sdm-rdflib/unified_api.py
do
  [[ -s "$input" ]] || { echo "Missing or empty Docker input: $input" >&2; exit 1; }
done

if [[ "${COA_PREPARE_ONLY:-0}" != 1 ]]; then
  bash deploy/enterprise-k8s/sdm-rdflib/quality-check.sh
fi
