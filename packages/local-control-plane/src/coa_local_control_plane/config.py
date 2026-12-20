# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Validated startup settings for the local API adapter.

The settings carry only loopback endpoints, table names and configuration file
paths. No credential material is stored here: the ExtendDB keys stay in the
process environment installed by :mod:`coa_mcp.local_auth.endpoint` and are
never echoed back.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
DEFAULT_WEB_ORIGIN = "http://127.0.0.1:8911"
DEFAULT_PORT = 8912
DEFAULT_WEB_CLIENT_ID = "coa-local-web"
DEFAULT_API_AUDIENCE = "coa-local-api"
DEFAULT_NAMESPACES_TABLE = "coa-poc-namespaces"
# Grants page bounds mirror the native ListPrincipalGrants contract; namespace
# pages follow the native ListNamespaces bounds.
GRANTS_PAGE_MAX = 1000
NAMESPACES_PAGE_MAX = 100
DEFAULT_CURSOR_TTL_S = 300.0
CURSOR_STORE_MAX_ENTRIES = 512


class SettingsError(ValueError):
    """The requested configuration cannot serve loopback-only traffic."""


@dataclass(frozen=True)
class LocalApiSettings:
    """Everything the adapter needs before the first request is accepted."""

    host: str
    port: int
    web_origin: str
    web_client_id: str
    api_audience: str
    oidc_config_path: Path
    trust_config_path: Path
    namespaces_table: str
    openapi_dir: Path
    cursor_ttl_s: float = DEFAULT_CURSOR_TTL_S
    audit_jsonl_path: Path | None = None

    @property
    def allowed_hostports(self) -> frozenset[tuple[str, int]]:
        """Host:port pairs the Host header may carry (web origin and this API)."""
        origin = urlparse(self.web_origin)
        return frozenset({(origin.hostname or "", origin.port or 80), (self.host, self.port)})


def validate_settings(settings: LocalApiSettings) -> list[str]:
    """Return configuration errors; an empty list means the adapter may start."""
    errors: list[str] = []
    hostname = settings.host
    try:
        import socket

        resolved = socket.gethostbyname(hostname) if hostname != "localhost" else "127.0.0.1"
    except OSError:
        resolved = hostname
    if resolved not in {"127.0.0.1", "::1"} and hostname not in LOOPBACK_HOSTS:
        errors.append("listen_host_not_loopback")

    origin = urlparse(settings.web_origin)
    if origin.scheme != "http" or origin.hostname not in LOOPBACK_HOSTS:
        errors.append("web_origin_not_local_http")
    if not settings.web_client_id:
        errors.append("web_client_id_missing")
    if not settings.api_audience:
        errors.append("api_audience_missing")
    if not settings.namespaces_table:
        errors.append("namespaces_table_missing")
    for name in ("oidc_config_path", "trust_config_path", "openapi_dir"):
        path: Path = getattr(settings, name)
        if not path.exists():
            errors.append(f"{name}_missing:{path}")
    return errors
