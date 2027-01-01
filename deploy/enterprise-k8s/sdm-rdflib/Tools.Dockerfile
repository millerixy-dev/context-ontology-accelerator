# Context is an isolated cache export from build-tools.sh, never the checkout.
ARG BASE_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/coa-build-tools:amd64-v1
FROM ${BASE_IMAGE}
ENV GRADLE_USER_HOME=/work/cache/gradle \
    OPENAPI_GENERATOR_HOME=/work/cache/openapi \
    npm_config_store_dir=/work/cache/pnpm \
    npm_config_offline=true \
    UV_CACHE_DIR=/work/cache/uv \
    UV_OFFLINE=1
ADD cache-0.tar /work/
ADD cache-1.tar /work/
ADD cache-2.tar /work/
ADD cache-3.tar /work/
ADD cache-4.tar /work/
ADD cache-5.tar /work/
ADD cache-6.tar /work/
ADD cache-7.tar /work/
RUN echo 'gradle.startParameter.offline = true' > "$GRADLE_USER_HOME/init.gradle" && \
    cd /work/cache && sha256sum --check SHA256SUMS && \
    test "$(uname -m)" = x86_64 && test "$(pnpm --version)" = 10.34.5 && \
    uv --version && java -version && kubectl version --client
