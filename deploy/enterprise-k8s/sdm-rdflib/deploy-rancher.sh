#!/usr/bin/env bash
# Update the existing full SDM deployment using the same release tag for both images.
set +x
set -euo pipefail

: "${rancherToken:?Set the Rancher token as a secret variable}"
: "${COMMIT_ID:?Use the same complete COMMIT_ID as the Docker build}"
rancher="${RANCHER_BIN:-/usr/bin/rancher}"
url="${rancherUrl:-https://rancher2.xhsceis.com/v3}"
context="${rancherContext:-c-j8hlp:p-jrkdz}"
namespace="${rancherNamespace:-yypt-dev}"
registry="${COA_REGISTRY:-registry-3rd.xhszjs.com}"
organization="${REGISTRY_NS:-szcx_yypt}"
backend_deployment="${COA_BACKEND_DEPLOYMENT:-coa-sdm-ttl}"
web_deployment="${COA_WEB_DEPLOYMENT:-coa-sdm-web}"
timeout="${COA_ROLLOUT_TIMEOUT:-600s}"
if [[ ! "$COMMIT_ID" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "COMMIT_ID must be the complete 40-character Git SHA used for both pushed images" >&2
  exit 2
fi

printf '1\n' | "$rancher" login "$url" --token "$rancherToken"
"$rancher" context switch "$context"
rancher_kubectl() {
  "$rancher" kubectl --namespace "$namespace" "$@"
}

# Validate both workloads before changing either one. Do not touch the socat sidecars.
backend_containers="$(rancher_kubectl get "deployment/$backend_deployment" -o 'jsonpath={.spec.template.spec.containers[*].name}')"
web_containers="$(rancher_kubectl get "deployment/$web_deployment" -o 'jsonpath={.spec.template.spec.containers[*].name}')"
for container in api sdm-worker review-worker engine mcp sql; do
  case " $backend_containers " in
    *" $container "*) ;;
    *) echo "Missing backend container $container in $backend_deployment" >&2; exit 1 ;;
  esac
done
case " $web_containers " in
  *" web "*) ;;
  *) echo "Missing web container in $web_deployment" >&2; exit 1 ;;
esac

backend="$registry/$organization/coa-sdm-backend:$COMMIT_ID"
web="$registry/$organization/coa-sdm-web:$COMMIT_ID"
rancher_kubectl set image "deployment/$backend_deployment" \
  "api=$backend" "sdm-worker=$backend" "review-worker=$backend" \
  "engine=$backend" "mcp=$backend" "sql=$backend"
rancher_kubectl rollout status "deployment/$backend_deployment" --timeout="$timeout"
rancher_kubectl set image "deployment/$web_deployment" "web=$web"
rancher_kubectl rollout status "deployment/$web_deployment" --timeout="$timeout"
rancher_kubectl get "deployment/$backend_deployment" "deployment/$web_deployment" -o wide
echo "COA release $COMMIT_ID rolled out in $namespace"
