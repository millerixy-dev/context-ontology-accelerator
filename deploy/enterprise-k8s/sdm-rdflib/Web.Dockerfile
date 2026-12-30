FROM nginxinc/nginx-unprivileged:1.28-alpine@sha256:7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8
COPY packages/web-app/dist/ /usr/share/nginx/html/
COPY deploy/enterprise-k8s/sdm-rdflib/web-nginx.conf /etc/nginx/conf.d/default.conf
