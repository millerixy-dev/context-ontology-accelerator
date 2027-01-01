# Build on a connected mirror host. All inputs are already in enterprise registries.
FROM swr.cn-east-221.xhszjs.cn/library/rancher-cli-k8s@sha256:c8bc443e142cc07f3b94b8000b218c6553e07f00d70fcd2bc0588cf63dd6e39d AS rancher
# Target cluster c-j8hlp runs Kubernetes v1.20.15; keep kubectl within one minor version.
FROM registry-3rd.xhszjs.com/szcx_yypt/coa-kubectl:1.21.14-amd64@sha256:24e553045c65d6e8b986b70abe1c26745543ed71306ab3dd2d130bc1844023a6 AS tools
# Newer Kustomize is used only for local rendering; it never contacts the API server.
FROM registry-3rd.xhszjs.com/szcx_yypt/coa-deploy-tools:amd64-v1@sha256:6ff1ad7b76e89dd2fc8e57b9f15c8a66e90f7761601562adb44da1a50b92b248 AS renderer
FROM registry-3rd.xhszjs.com/szcx_yypt/coa-backend-runtime:amd64-v1@sha256:fc82c5427013617f2c43a7241ccfc3e201e137fce58619ac9bb7f641213d7ac8
COPY --from=rancher /usr/bin/rancher /usr/bin/rancher
COPY --from=tools /usr/local/bin/kubectl /usr/local/libexec/kubectl-server
COPY --from=renderer /usr/local/bin/kubectl /usr/local/libexec/kubectl-render
RUN printf '%s\n' '#!/bin/bash' \
    'if [[ "${1:-}" == kustomize ]]; then' \
    '  exec /usr/local/libexec/kubectl-render "$@"' \
    'fi' \
    'exec /usr/local/libexec/kubectl-server "$@"' > /usr/local/bin/kubectl && \
    chmod 755 /usr/local/bin/kubectl && \
    bash --version && python3 -c 'import yaml; print(yaml.__version__)' && \
    /usr/bin/rancher --version && kubectl version --client=true
WORKDIR /workspace
CMD ["/bin/bash"]
