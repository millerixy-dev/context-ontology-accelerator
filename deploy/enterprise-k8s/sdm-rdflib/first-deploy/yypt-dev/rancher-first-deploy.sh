#!/usr/bin/env bash
# CodeArts first-install entrypoint. Deployment inputs are staged as private files.
set +x
set -euo pipefail
: "${WORKSPACE:?CodeArts checkout directory}"
: "${rancherToken:?Rancher secret variable}"
: "${COMMIT_ID:?Full SHA of both successfully pushed images}"
: "${COA_CONFIG_DIR:?Absolute private configuration directory}"
: "${COA_OUTPUT_DIR:?Absolute rendered output directory}"
case "${COA_STORAGE_MODE:-dynamic}" in
  dynamic) : "${STORAGE_CLASS:?Existing target StorageClass}" ;;
  static)
    export COA_STATIC_STORAGE_CONFIG="${COA_STATIC_STORAGE_CONFIG:-$COA_CONFIG_DIR/storage-static.json}"
    [[ "$COA_STATIC_STORAGE_CONFIG" = /* ]]
    test -s "$COA_STATIC_STORAGE_CONFIG"
    ;;
  *) echo "COA_STORAGE_MODE must be dynamic or static" >&2; exit 2 ;;
esac
export RANCHER_BIN="${RANCHER_BIN:-/usr/bin/rancher}"
export COA_PYTHON="${COA_PYTHON:-python3}"
export COA_KUBECTL="${COA_KUBECTL:-/usr/local/bin/kubectl}"
url="${rancherUrl:-https://rancher2.xhsceis.com/v3}"
context="${rancherContext:-c-j8hlp:p-jrkdz}"
namespace="${rancherNamespace:-yypt-dev}"
if [[ "$namespace" != yypt-dev || ! "$COMMIT_ID" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "This first-install assembly requires namespace yypt-dev and a complete 40-character image tag" >&2
  exit 2
fi
[[ "$COA_CONFIG_DIR" = /* && "$COA_OUTPUT_DIR" = /* ]]
test -x "$RANCHER_BIN"
test -x "$COA_KUBECTL"
"$COA_PYTHON" -c 'import yaml'
cd "$WORKSPACE"
test -f deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/install.sh
for file in common.env query.env scan.env infra.env s3.json dockerconfigjson oidc.json trust.json \
  sql-serve.json llm.toml registry.json runtime-config.json engine-storage.env reader-storage.env \
  auth.env scan-storage.env table-admin.env sql-secrets/sdm-api-keys.json scan-secrets/sdm-api-keys.json; do
  test -s "$COA_CONFIG_DIR/$file"
done
printf '1\n' | "$RANCHER_BIN" login "$url" --token "$rancherToken"
"$RANCHER_BIN" context switch "$context"
# Use the bundled modern kubectl for Kustomize, with credentials from the selected cluster.
umask 077
mkdir -p "$COA_OUTPUT_DIR"
export KUBECONFIG
KUBECONFIG="$(mktemp "$COA_OUTPUT_DIR/kubeconfig.XXXXXX")"
trap 'rm -f "$KUBECONFIG"' EXIT
"$RANCHER_BIN" clusters kubeconfig > "$KUBECONFIG"
test -s "$KUBECONFIG"
export PATH="$(dirname "$COA_KUBECTL"):$PATH"
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/install.sh
