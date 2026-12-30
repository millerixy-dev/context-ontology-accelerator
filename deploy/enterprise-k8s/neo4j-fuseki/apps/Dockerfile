# Build from the repository root after generating the Smithy contracts.
ARG ENGINE_IMAGE=coa-ontology-engine:local
FROM ${ENGINE_IMAGE}
USER root
ARG PIP_INDEX_URL
RUN pip install --no-cache-dir pg8000==1.31.5 scramp==1.4.18 python-ulid==3.1.0 mypy-boto3-datazone==1.43.15
COPY packages/control-plane/src/ packages/sources/src/ /app/src/
COPY smithy-generated/openapi/openapi/*.openapi.json /app/smithy-generated/openapi/openapi/
WORKDIR /app/deploy/macos/vs-onto-engine-local
COPY deploy/macos/vs-onto-engine-local/*.py ./
COPY deploy/macos/vs-onto-engine-local/os_compat/sitecustomize.py ./os_compat/
USER appuser
RUN python -c "import pg8000, cedarpy, coa_sources, coa_control_plane, coa_ontology; from pathlib import Path; assert all(Path('/app/smithy-generated/openapi/openapi', name + 'Service.openapi.json').is_file() for name in ('ControlPlane', 'DataLayer'))"
CMD ["python", "api_entry.py"]
