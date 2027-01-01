# BuildKit skips the local COPY stage when CodeArts supplies a prepared image.
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.28-alpine@sha256:7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8
ARG PREPARE_IMAGE=local-inputs
FROM scratch AS local-inputs
COPY packages/web-app/dist/ /workspace/packages/web-app/dist/

FROM ${PREPARE_IMAGE} AS inputs

FROM ${NGINX_IMAGE}
COPY --from=inputs /workspace/packages/web-app/dist/ /usr/share/nginx/html/
COPY deploy/enterprise-k8s/sdm-rdflib/web-nginx.conf /etc/nginx/conf.d/default.conf
