#!/usr/bin/env bash
# Execute with a trusted existing kubectl context for the Rancher yypt-dev project.
set +x
set -euo pipefail
cd "$(dirname "$0")"
: "${COA_CONFIG_DIR:?Set an absolute private config directory}"
: "${COA_OUTPUT_DIR:?Set an absolute rendered release directory}"
: "${COMMIT_ID:?Full SHA of both successful image builds}"
: "${STORAGE_CLASS:?Existing StorageClass}"
python="${COA_PYTHON:-python3}"
kubectl="${COA_KUBECTL:-kubectl}"
[[ "$COA_CONFIG_DIR" = /* && "$COA_OUTPUT_DIR" = /* ]]
"$kubectl" get namespace yypt-dev >/dev/null
"$kubectl" get storageclass "$STORAGE_CLASS" >/dev/null
# render.py resolves kubectl through PATH; a Rancher wrapper must be named kubectl.
"$python" render.py --tag "$COMMIT_ID" --storage-class "$STORAGE_CLASS" --output "$COA_OUTPUT_DIR"
for file in common.env query.env scan.env infra.env s3.json dockerconfigjson oidc.json trust.json   sql-serve.json llm.toml registry.json runtime-config.json engine-storage.env reader-storage.env auth.env scan-storage.env table-admin.env; do
  test -s "$COA_CONFIG_DIR/$file"
done
test -s "$COA_CONFIG_DIR/sql-secrets/sdm-api-keys.json"
test -s "$COA_CONFIG_DIR/scan-secrets/sdm-api-keys.json"
k() { "$kubectl" --namespace yypt-dev "$@"; }
for mapping in ttl-common:common ttl-query:query scan-config:scan; do
  k create configmap "coa-sdm-${mapping%%:*}" --from-env-file="$COA_CONFIG_DIR/${mapping#*:}.env" --dry-run=client -o yaml | k apply -f -
done
k create configmap coa-sdm-ttl-identity --from-file="$COA_CONFIG_DIR/oidc.json" --from-file="$COA_CONFIG_DIR/trust.json" --dry-run=client -o yaml | k apply -f -
k create configmap coa-sdm-ttl-sql --from-file="$COA_CONFIG_DIR/sql-serve.json" --from-file="$COA_CONFIG_DIR/llm.toml" --from-file="$COA_CONFIG_DIR/registry.json" --dry-run=client -o yaml | k apply -f -
k create configmap coa-sdm-scan-registry --from-file="$COA_CONFIG_DIR/registry.json" --dry-run=client -o yaml | k apply -f -
k create configmap coa-sdm-web-runtime --from-file="$COA_CONFIG_DIR/runtime-config.json" --dry-run=client -o yaml | k apply -f -
k create secret generic coa-registry --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson="$COA_CONFIG_DIR/dockerconfigjson" --dry-run=client -o yaml | k apply -f -
k create secret generic coa-infra --from-env-file="$COA_CONFIG_DIR/infra.env" --dry-run=client -o yaml | k apply -f -
k create secret generic coa-seaweedfs-s3 --from-file="$COA_CONFIG_DIR/s3.json" --dry-run=client -o yaml | k apply -f -
for mapping in ttl-engine-storage:engine-storage ttl-reader-storage:reader-storage ttl-auth:auth scan-storage:scan-storage table-admin:table-admin; do
  k create secret generic "coa-sdm-${mapping%%:*}" --from-env-file="$COA_CONFIG_DIR/${mapping#*:}.env" --dry-run=client -o yaml | k apply -f -
done
k create secret generic coa-sdm-ttl-sql-credentials --from-file="$COA_CONFIG_DIR/sql-secrets/" --dry-run=client -o yaml | k apply -f -
k create secret generic coa-sdm-scan-credentials --from-file="$COA_CONFIG_DIR/scan-secrets/" --dry-run=client -o yaml | k apply -f -
k apply --dry-run=server -f "$COA_OUTPUT_DIR/infra.yaml"
k apply -f "$COA_OUTPUT_DIR/infra.yaml"
for service in extenddb seaweedfs postgres; do k rollout status "statefulset/coa-$service" --timeout=600s; done
k rollout status deployment/coa-keycloak --timeout=600s
k apply --dry-run=server -f "$COA_OUTPUT_DIR/bootstrap.yaml"
k apply -f "$COA_OUTPUT_DIR/bootstrap.yaml"
k wait --for=condition=complete job/coa-infra-bootstrap --timeout=600s
k logs job/coa-infra-bootstrap
k apply --dry-run=server -f "$COA_OUTPUT_DIR/apps.yaml"
k apply -f "$COA_OUTPUT_DIR/apps.yaml"
k rollout status deployment/coa-sdm-sqs --timeout=300s
k rollout status deployment/coa-sdm-web --timeout=600s
k get statefulsets,deployments,pods,services,pvc
echo "Infrastructure and API assembly applied. Complete first source scan before waiting for SQL readiness."
