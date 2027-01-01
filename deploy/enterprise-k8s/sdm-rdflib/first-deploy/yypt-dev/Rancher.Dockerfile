# Build on a connected mirror host. All inputs are already in enterprise registries.
FROM swr.cn-east-221.xhszjs.cn/library/rancher-cli-k8s@sha256:c8bc443e142cc07f3b94b8000b218c6553e07f00d70fcd2bc0588cf63dd6e39d AS rancher
FROM registry-3rd.xhszjs.com/szcx_yypt/coa-build-tools:amd64-v2@sha256:3680732fd97ecff7fe8e68e56f3563f54e595b6bfbcb9e7976df1c61d6761e4f AS tools
FROM registry-3rd.xhszjs.com/szcx_yypt/coa-backend-runtime:amd64-v1@sha256:fc82c5427013617f2c43a7241ccfc3e201e137fce58619ac9bb7f641213d7ac8
COPY --from=rancher /usr/bin/rancher /usr/bin/rancher
COPY --from=tools /usr/local/bin/kubectl /usr/local/bin/kubectl
RUN bash --version && python3 -c 'import yaml; print(yaml.__version__)' && \
    /usr/bin/rancher --version && kubectl version --client=true
WORKDIR /workspace
CMD ["/bin/bash"]
