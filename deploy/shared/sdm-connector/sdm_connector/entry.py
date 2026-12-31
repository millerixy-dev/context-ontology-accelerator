# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Dedicated entry for the self-hosted SDM connector assembly (VS-SDM-01).

A separate process, next to ``deploy/macos/vs-onto-engine-local/api_entry.py``: it
reuses that entry's adapter, authorizer wiring and route-group protocol, but
binds ONLY the sources route group specialized for trusted SDM connectors
(``SdmSourceRoutes``), and starts the Lambda/Athena management compatibility
endpoint in the same process. Ordinary sources keep flowing through the
unmodified assembly entry; this process exists so that

* every ``CUSTOM_CONNECTOR`` request is checked against the trusted registry
  AFTER native authorization and BEFORE the native handler runs,
* the native SDK clients the create/scan/delete flows use (Lambda tags, Athena
  data catalogs) resolve to this deployment, never to AWS — startup refuses
  unless ``AWS_ENDPOINT_URL_LAMBDA`` and ``AWS_ENDPOINT_URL_ATHENA`` are set,
* source scan jobs land in the dedicated scan-task table named by
  ``SOURCE_SCAN_JOBS_TABLE`` (the generic worker points at its own table; the
  two never meet until the SDM worker slice).

Run from the deploy directory: ``python -m sdm_connector.entry``.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

_ENGINE_LOCAL_DIR = Path(__file__).resolve().parents[3] / "macos" / "vs-onto-engine-local"
if str(_ENGINE_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_LOCAL_DIR))

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
_log = logging.getLogger("sdm_connector.entry")

# Required by api_entry.main()'s ontology group as well; the dedicated entry
# serves the sources group but runs the same native authorizer, so the authorizer
# table names must resolve either way.
_COMMON_ENV = (
    "ONTOLOGY_ENGINE_ENDPOINT",
    "JWKS_ISSUER",
    "AWS_REGION",
    "RESOURCE_ROLE_MAPPINGS_TABLE_NAME",
    "ROLES_TABLE_NAME",
    "NAMESPACES_TABLE_NAME",
)
_SOURCES_ENV = (
    "ALLOWED_ORIGIN",
    "SOURCES_TABLE",
    "SOURCE_SCAN_JOBS_TABLE",
    "NAMESPACES_TABLE",
    "IDEMPOTENCY_TABLE",
    "BUCKET_NAME",
)
_SDM_ENV = (
    "RESOURCE_PREFIX",
    "SDM_CONNECTOR_REGISTRY",
    # No cloud fallback: without these the native SDK clients would resolve to
    # the AWS default endpoints and leak the flows they are meant to intercept.
    "AWS_ENDPOINT_URL_LAMBDA",
    "AWS_ENDPOINT_URL_ATHENA",
)


def build_entry(stack, address, *, scan_table=None):
    """Validate environment, bind the management endpoint, serve the entry."""
    from api_entry import ApiGatewayEventAdapter

    from sdm_connector.management_endpoint import SdmManagementEndpoint
    from sdm_connector.registry import ConnectorRegistry
    from sdm_connector.routes import SdmSourceRoutes

    missing = [var for var in (*_COMMON_ENV, *_SOURCES_ENV, *_SDM_ENV) if not os.getenv(var)]
    if missing:
        raise SystemExit(f"sdm entry: missing required environment: {', '.join(missing)}")

    from sdm_connector.registry import RegistryConfigError

    try:
        registry = ConnectorRegistry.from_path(os.environ["SDM_CONNECTOR_REGISTRY"])
    except RegistryConfigError as exc:
        raise SystemExit(f"sdm entry: {exc}") from exc

    management = SdmManagementEndpoint(
        registry,
        sources_table=os.environ["SOURCES_TABLE"],
        catalogs_table=os.getenv("SDM_CONNECTOR_CATALOGS_TABLE", "vs-sdm-connector-catalogs"),
        resource_prefix=os.environ["RESOURCE_PREFIX"],
        host=os.getenv("SDM_MANAGEMENT_HOST", "127.0.0.1"),
        port=int(os.getenv("SDM_MANAGEMENT_PORT", "8343")),
    )
    stack.callback(management.httpd.server_close)

    adapter = ApiGatewayEventAdapter([SdmSourceRoutes(registry, scan_table=scan_table)])
    from api_entry import bind_api

    _log.info(
        "sdm_entry_listening host=%s port=%s management=%s scan_jobs_table=%s connectors=%d",
        *address,
        management.endpoint,
        scan_table or os.environ["SOURCE_SCAN_JOBS_TABLE"],
        len(registry.bindings),
    )
    server = bind_api(address, adapter)
    stack.callback(server.server_close)
    return server, management


def main() -> None:
    """Run the standalone SDM entry."""
    from contextlib import ExitStack

    from api_entry import LISTEN_HOST, LISTEN_PORT

    with ExitStack() as stack:
        server, management = build_entry(stack, (LISTEN_HOST, LISTEN_PORT))
        management.start()
        stack.callback(management.httpd.shutdown)
        server.serve_forever()


if __name__ == "__main__":
    main()
