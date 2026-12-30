# Build from the repository root with the current COA engine and serve images.
ARG ENGINE_IMAGE=coa-ontology-engine:local
ARG QUERY_IMAGE=coa-serve:local

FROM ${ENGINE_IMAGE} AS engine
USER root
RUN pip install --no-cache-dir pg8000==1.31.5 scramp==1.4.18 python-ulid==3.1.0 mypy-boto3-datazone==1.43.15
COPY packages/control-plane/src/ packages/sources/src/ /app/src/
COPY smithy-generated/openapi/openapi/*.openapi.json /app/smithy-generated/openapi/openapi/
COPY deploy/macos/vs-onto-engine-local/*.py /app/deploy/macos/vs-onto-engine-local/
COPY deploy/shared/sdm-connector/sdm_connector/ /app/deploy/shared/sdm-connector/sdm_connector/
ENV PYTHONPATH=/app/src:/app/deploy/shared/sdm-connector:/app/deploy/macos/vs-onto-engine-local
USER appuser
RUN ONTOLOGY_ENGINE_ENDPOINT=http://127.0.0.1:8001 python -c "import api_entry, scan_worker, sdm_connector.entry, sdm_connector.worker_entry, sdm_connector.ttl_release_builder"

FROM ${QUERY_IMAGE} AS query
# The K8s readiness probes target MCP and SDM SQL, not native Serve /ping.
HEALTHCHECK NONE
COPY deploy/shared/sdm-connector/sdm_connector/ /app/sdm/sdm_connector/
COPY packages/sources/src/coa_sources/ /app/sdm/coa_sources/
COPY smithy-generated/control-plane-python-server/coa_control_plane_server/ /app/sdm/coa_control_plane_server/
ENV PYTHONPATH=/app/sdm
RUN python -c "import coa_mcp, rdflib, sdm_connector.sql_serve"
