# CodeArts: build after registry login, on the same Docker daemon as backend and Web.
ARG TOOLS_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/coa-build-tools:amd64-v2
FROM ${TOOLS_IMAGE} AS prepare
WORKDIR /workspace
# Use the index recorded in uv.lock and install the model from the checkout.
ENV COA_VENDOR_SPACY_MODEL=1
ARG GRADLE_DISTRIBUTION_URL=https://repo.huaweicloud.com/gradle/gradle-9.4.1-bin.zip
ARG SMITHY_MAVEN_MIRROR=https://repo.huaweicloud.com/repository/maven
ENV CI=true
COPY . .
# Keep the repository-pinned distributionSha256Sum in the wrapper.
RUN sed -i "s|^distributionUrl=.*|distributionUrl=$GRADLE_DISTRIBUTION_URL|" models/gradle/wrapper/gradle-wrapper.properties
RUN COA_PREPARE_ONLY=1 bash deploy/enterprise-k8s/sdm-rdflib/prepare-images.sh && \
    rm -f packages/web-app/dist/runtime-config.json

FROM prepare AS quality
ARG COA_TEST_WORKERS=2
RUN COA_TEST_WORKERS="$COA_TEST_WORKERS" bash deploy/enterprise-k8s/sdm-rdflib/quality-check.sh && \
    mkdir -p /quality && touch /quality/passed

# Export only the generated inputs. Never publish the build environment.
FROM scratch AS artifacts
COPY --from=quality /quality/passed /quality/passed
COPY --from=prepare /workspace/smithy-generated/control-plane-python-server/ /workspace/smithy-generated/control-plane-python-server/
COPY --from=prepare /workspace/smithy-generated/openapi/openapi/*.openapi.json /workspace/smithy-generated/openapi/openapi/
COPY --from=prepare /workspace/packages/web-app/dist/ /workspace/packages/web-app/dist/
