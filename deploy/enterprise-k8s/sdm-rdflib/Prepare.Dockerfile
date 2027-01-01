# CodeArts: build after registry login, on the same Docker daemon as backend and Web.
ARG TOOLS_IMAGE
FROM ${TOOLS_IMAGE} AS prepare
WORKDIR /workspace
ARG UV_DEFAULT_INDEX=https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple/
ENV CI=true
COPY . .
RUN bash deploy/enterprise-k8s/sdm-rdflib/prepare-images.sh && \
    rm -f packages/web-app/dist/runtime-config.json

# Export only the generated inputs. Never publish the build environment.
FROM scratch
COPY --from=prepare /workspace/smithy-generated/control-plane-python-server/ /workspace/smithy-generated/control-plane-python-server/
COPY --from=prepare /workspace/smithy-generated/openapi/openapi/*.openapi.json /workspace/smithy-generated/openapi/openapi/
COPY --from=prepare /workspace/packages/web-app/dist/ /workspace/packages/web-app/dist/
