# CodeArts step 3. Refresh the runtime on lock changes, never resolve packages here.
ARG RUNTIME_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/coa-backend-runtime:amd64-v1
FROM ${RUNTIME_IMAGE}
USER root
WORKDIR /app
COPY uv.lock /tmp/lock/
RUN cd /tmp/lock && sha256sum -c /opt/coa-uv.sha256
COPY libs/common/ /tmp/serve/common/
COPY libs/model-runtime/ /tmp/serve/model-runtime/
COPY packages/context-manager/ /tmp/serve/context-manager/
COPY packages/mcp-server/ /tmp/serve/mcp-server/
RUN python -m pip install --no-index --no-cache-dir --no-build-isolation --no-deps \
      /tmp/serve/common /tmp/serve/model-runtime /tmp/serve/context-manager /tmp/serve/mcp-server && \
    rm -rf /tmp/serve /tmp/lock && python -m pip check
COPY scripts/image_import_check.py scripts/pip_sbom_check.py /tmp/
USER appuser
RUN python /tmp/image_import_check.py coa_serve.main coa_mcp.__main__ && python /tmp/pip_sbom_check.py
EXPOSE 8080
CMD ["sh", "-c", "if [ \"$SCL_MCP_MODE\" = \"true\" ]; then python -m coa_mcp; else python -m coa_serve.main; fi"]
