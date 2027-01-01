# One backend image, one foreground command per Kubernetes container.
# Build context: repository root, after generating the Smithy contracts.
ARG SERVE_IMAGE=coa-serve:local
ARG INSTALL_STAGE=online
# BuildKit skips the local COPY stage when CodeArts supplies a prepared image.
ARG PREPARE_IMAGE=local-inputs
FROM scratch AS local-inputs
COPY smithy-generated/control-plane-python-server/ /workspace/smithy-generated/control-plane-python-server/
COPY smithy-generated/openapi/openapi/*.openapi.json /workspace/smithy-generated/openapi/openapi/

FROM ${PREPARE_IMAGE} AS inputs

FROM ${SERVE_IMAGE} AS sources
USER root
COPY --from=inputs /workspace/smithy-generated/control-plane-python-server/ /tmp/backend/control-plane-server/
COPY packages/ontology-engine/pyproject.toml /tmp/backend/ontology/pyproject.toml
COPY packages/ontology-engine/src/ /tmp/backend/ontology/src/
COPY packages/control-plane/pyproject.toml /tmp/backend/control-plane/pyproject.toml
COPY packages/control-plane/src/ /tmp/backend/control-plane/src/
COPY packages/sources/pyproject.toml /tmp/backend/sources/pyproject.toml
COPY packages/sources/src/ /tmp/backend/sources/src/

FROM sources AS offline
COPY uv.lock /tmp/lock/
RUN cd /tmp/lock && sha256sum -c /opt/coa-uv.sha256 && cd /app && \
    python -m pip install --no-index --no-cache-dir --no-build-isolation --no-deps \
      /tmp/backend/control-plane-server /tmp/backend/ontology /tmp/backend/control-plane /tmp/backend/sources && \
    rm -rf /tmp/backend /tmp/lock && python -m pip check && java -version

# Preserve the existing development and ARM build. BuildKit skips this stage in CodeArts.
FROM sources AS online
ARG PIP_INDEX_URL
ARG UV_DEFAULT_INDEX

# Reuse Serve/MCP and their locked dependencies; add Model's Java reasoner.
ARG AL2023_RPM_BASEURL
COPY scripts/install-al2023-rpms.sh /tmp/
RUN sh /tmp/install-al2023-rpms.sh java-21-amazon-corretto-headless findutils && \
    rm /tmp/install-al2023-rpms.sh
COPY uv.lock scripts/uv_lock_constraints.py /tmp/lock/
RUN python /tmp/lock/uv_lock_constraints.py /tmp/lock/uv.lock > /tmp/constraints.txt && rm -rf /tmp/lock/
RUN pip install --no-cache-dir uv==0.13.4 && \
    uv pip install --system --python /usr/bin/python3.12 --no-cache --no-sources \
      --constraint /tmp/constraints.txt /tmp/backend/control-plane-server/ \
      /tmp/backend/ontology/ /tmp/backend/control-plane/ /tmp/backend/sources/ \
      pg8000==1.31.5 scramp==1.4.18 && \
    rm -rf /tmp/backend/ && \
    pip uninstall -y uv && hash -r && ! command -v uv && ! command -v uvx
# Preserve HermiT, but strip the unused Pellet binaries like the Engine image.
RUN PELLET_DIR="$(python -c 'import owlready2, os; print(os.path.join(os.path.dirname(owlready2.__file__), "pellet"))')" && \
    find "$PELLET_DIR" -mindepth 1 -delete && python -c 'import owlready2' && \
    python -m pip check

FROM ${INSTALL_STAGE} AS backend
COPY --from=inputs /workspace/smithy-generated/openapi/openapi/*.openapi.json /app/smithy-generated/openapi/openapi/
COPY deploy/macos/vs-onto-engine-local/*.py /app/deploy/macos/vs-onto-engine-local/
COPY deploy/shared/sdm-connector/sdm_connector/ /app/deploy/shared/sdm-connector/sdm_connector/
COPY deploy/enterprise-k8s/sdm-rdflib/unified_api.py /app/unified_api.py
ENV PYTHONPATH=/app/deploy/shared/sdm-connector:/app/deploy/macos/vs-onto-engine-local
RUN mkdir -p /app/output /app/data && chown appuser:appuser /app/output /app/data
WORKDIR /app
USER appuser
# No inherited /ping probe: each container has its own K8s readiness contract.
HEALTHCHECK NONE
RUN AWS_EC2_METADATA_DISABLED=true AWS_DEFAULT_REGION=us-east-1 \
    ONTOLOGY_ENGINE_ENDPOINT=http://127.0.0.1:8001 WORKBENCH_BACKEND=ttl_release_only \
    python -c 'import unified_api, api_entry, datazone_endpoint, data_catalog_endpoint, bulk_review_worker; import coa_ontology.main, coa_mcp, coa_serve, rdflib; import sdm_connector.entry, sdm_connector.worker_entry, sdm_connector.sql_serve, sdm_connector.ttl_release_builder' && \
    python /tmp/pip_sbom_check.py
EXPOSE 8337 8001 8000 18892
CMD ["uvicorn", "coa_ontology.main:app", "--host", "127.0.0.1", "--port", "8001"]
