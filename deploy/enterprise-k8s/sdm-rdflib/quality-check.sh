#!/usr/bin/env bash
# Complete quality gate, with bounded process parallelism within each unit suite.
set -euo pipefail
cd "$(dirname "$0")/../../.."
workers="${COA_TEST_WORKERS:-2}"
if [[ ! "$workers" =~ ^[1-9][0-9]*$ ]] || (( workers > 16 )); then
  echo "COA_TEST_WORKERS must be an integer between 1 and 16" >&2
  exit 2
fi
# Docker contexts omit .git, so explicitly mirror the generated-code exclusion.
ruff_config='extend-exclude = ["workshop", "smithy-generated"]'
.venv/bin/ruff format --check --config "$ruff_config" .
.venv/bin/ruff check --config "$ruff_config" .
pnpm --filter coa-web-app lint

for suite in libs/common packages/ontology-engine packages/mcp-server packages/context-manager; do
  distribution=loadscope
  case "$suite" in
    packages/mcp-server|packages/context-manager) distribution=loadfile ;;
  esac
  .venv/bin/python -m pytest "$suite/tests/unit" -q -n "$workers" --dist "$distribution" --durations=30
done

pnpm --filter coa-web-app test
.venv/bin/python -m pytest -q \
  tests/unit/test_yypt_dev_infrastructure.py \
  tests/unit/test_yypt_dev_sqs.py \
  tests/unit/test_vs_onto_engine_local_bulk_review.py \
  tests/unit/test_enterprise_k8s_layout.py \
  tests/unit/test_sdm_release_images.py
.venv/bin/python -m pytest -q \
  tests/unit/test_vs_onto_engine_local_data_catalog.py \
  tests/unit/test_vs_onto_engine_local_inducible_wiring.py \
  tests/unit/test_vs_ontology_012_sdm_dispatch.py \
  tests/unit/test_vs_sdm_01_registration_flow.py \
  tests/unit/test_vs_sdm_02_discovery_flow.py \
  tests/unit/test_vs_sdm_02_worker_entry.py
.venv/bin/python -m pytest -q \
  packages/ontology-engine/tests/unit/test_versions_backend.py \
  tests/unit/test_vs_ontology_012_reader_active.py \
  tests/unit/test_vs_ontology_012_ttl_release_builder.py \
  tests/unit/test_vs_sdm_05_route_matrix.py \
  tests/unit/test_vs_sdm_13_execution_routing.py
