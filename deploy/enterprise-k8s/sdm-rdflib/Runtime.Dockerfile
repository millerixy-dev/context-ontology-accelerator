# Refresh on a connected amd64 builder. No application source is installed here.
ARG AMAZONLINUX_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/amazonlinux@sha256:fe18d1ee02440b6480eb4a045be052e9aeaf9bf5029368f09d3425ddab2bfa0a
FROM ${AMAZONLINUX_IMAGE}
WORKDIR /app
ARG AL2023_RPM_BASEURL
COPY scripts/install-al2023-rpms.sh /tmp/
RUN sh /tmp/install-al2023-rpms.sh --upgrade python3.12 python3.12-pip shadow-utils java-21-amazon-corretto-headless findutils && \
    rm /tmp/install-al2023-rpms.sh && \
    ln -sf /usr/bin/python3.12 /usr/local/bin/python && \
    ln -sf /usr/bin/python3.12 /usr/local/bin/python3 && \
    ln -sf /usr/bin/pip3.12 /usr/local/bin/pip && \
    useradd --no-create-home --shell /bin/false appuser && \
    echo 'precedence ::ffff:0:0/96 100' >> /etc/gai.conf

ARG PIP_INDEX_URL
ARG UV_DEFAULT_INDEX
COPY uv.lock scripts/uv_lock_constraints.py /tmp/lock/
RUN python /tmp/lock/uv_lock_constraints.py /tmp/lock/uv.lock > /tmp/constraints.txt && \
    cd /tmp/lock && sha256sum uv.lock > /opt/coa-uv.sha256
# Split large binary dependencies into a separate upload layer.
RUN pip install --no-cache-dir uv==0.13.4 && \
    uv pip install --system --python /usr/bin/python3.12 --no-cache --constraint /tmp/constraints.txt \
        spacy scikit-learn boto3 cryptography && \
    python -c 'import importlib.util, pathlib, shutil; shutil.rmtree(pathlib.Path(importlib.util.find_spec("spacy").origin).parent / "tests")' && \
    pip uninstall -y uv && hash -r && ! command -v uv && ! command -v uvx
COPY libs/ /tmp/runtime/libs/
COPY packages/ /tmp/runtime/packages/
COPY deploy/enterprise-k8s/sdm-rdflib/runtime_dependencies.py scripts/pip_sbom_check.py /tmp/
RUN python /tmp/runtime_dependencies.py /tmp/runtime > /tmp/requirements.txt && \
    pip install --no-cache-dir uv==0.13.4 && \
    uv pip install --system --python /usr/bin/python3.12 --no-cache --constraint /tmp/constraints.txt \
        -r /tmp/requirements.txt && \
    pip uninstall -y msgpack uv && hash -r && ! command -v uv && ! command -v uvx && \
    python -c 'import owlready2, pathlib, shutil; [shutil.rmtree(p) if p.is_dir() else p.unlink() for p in (pathlib.Path(owlready2.__file__).parent / "pellet").iterdir()]' && \
    python -m pip check && python /tmp/pip_sbom_check.py && \
    rm -rf /tmp/runtime /tmp/lock /tmp/requirements.txt /tmp/runtime_dependencies.py
ENV PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
