# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""OpenSearchProtocolAdapter (local form) for vs-ontology-engine-local-backend.

Measured gap (task 2.4): the shared ``AossVectorClient`` builds its
opensearch-py transport via ``_build_signed_client`` with a hardwired
``port=443``/``use_ssl=True`` — the AWS OpenSearch Serverless wire shape. A
self-hosted OpenSearch behind ``http://host:9200`` cannot be expressed through
the existing configuration (see inventory doc §5).

Fix WITHOUT touching native sources: this package is prepended to
``PYTHONPATH`` when the self-hosted assembly launches the Engine (and in the
acceptance scripts). Python imports ``sitecustomize`` automatically at startup,
and it re-wraps ``_build_signed_client`` so that:

    https://…  -> unchanged AOSS behaviour (SigV4, TLS, 443)
    http://…   -> same SigV4 headers (ignored by the security-disabled demo
                  OpenSearch), plain HTTP, the endpoint's real port

Enable with OSS_INSECURE=true; without it this module is a no-op, so the
default native startup stays untouched (spec: 关闭自托管原生接入).
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit


def _patch() -> None:
    if os.getenv("OSS_INSECURE", "").lower() != "true":
        return
    try:
        import boto3
        import coa_common.opensearch.client as _c
        from opensearchpy import OpenSearch, RequestsHttpConnection
    except ImportError:
        return  # native lib absent: nothing to adapt yet

    if getattr(_c._build_signed_client, "_os_compat_patched", False):
        return

    original = _c._build_signed_client

    def patched(endpoint: str, region: str, timeout: float, max_retries: int | None) -> OpenSearch:
        split = urlsplit(endpoint)
        if split.scheme != "http":  # AOSS / https: native path
            return original(endpoint, region, timeout, max_retries)
        credentials = boto3.Session().get_credentials()
        auth = _c.AWSV4SignerAuth(credentials, region, "aoss") if credentials else None
        transport_retries = {} if max_retries is None else {"max_retries": max_retries}
        return OpenSearch(
            **transport_retries,
            hosts=[{"host": split.hostname or "127.0.0.1", "port": split.port or 9200}],
            http_auth=auth,
            use_ssl=False,
            verify_certs=False,
            connection_class=RequestsHttpConnection,
            timeout=timeout,
            pool_maxsize=32,
        )

    patched._os_compat_patched = True  # type: ignore[attr-defined]
    _c._build_signed_client = patched


_patch()
