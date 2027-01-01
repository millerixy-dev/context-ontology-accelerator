# CodeArts: build after registry login, on the same Docker daemon as backend and Web.
ARG TOOLS_IMAGE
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
RUN python3 deploy/enterprise-k8s/sdm-rdflib/verify_spacy_model.py --localize
RUN bash deploy/enterprise-k8s/sdm-rdflib/prepare-images.sh && \
    rm -f packages/web-app/dist/runtime-config.json

# Export only the generated inputs. Never publish the build environment.
FROM scratch
COPY --from=prepare /workspace/smithy-generated/control-plane-python-server/ /workspace/smithy-generated/control-plane-python-server/
COPY --from=prepare /workspace/smithy-generated/openapi/openapi/*.openapi.json /workspace/smithy-generated/openapi/openapi/
COPY --from=prepare /workspace/packages/web-app/dist/ /workspace/packages/web-app/dist/
