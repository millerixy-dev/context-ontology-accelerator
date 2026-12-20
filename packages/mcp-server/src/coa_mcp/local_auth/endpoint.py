# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ExtendDB endpoint gate, installed before native modules or SDK clients load.

The local authorization service talks to a single loopback ExtendDB endpoint.
This module builds and validates the SDK environment from controlled
``COA_AUTH_*`` variables and clears proxy, host credential files and instance
metadata so the SDK cannot silently fall back to another backend. No returned
value or log line contains a credential value.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
CREDENTIAL_FILE_VARS = (
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_PROFILE",
)
ALLOWED_HOSTS = frozenset({"127.0.0.1", "::1"})
DEFAULT_PORT = 18080
DEFAULT_ENDPOINT = f"http://127.0.0.1:{DEFAULT_PORT}"
DEFAULT_ROLES_TABLE = "coa-poc-roles"
DEFAULT_RRM_TABLE = "coa-poc-resource-role-mappings"
DEFAULT_BINDING_TABLE = "coa-poc-oidc-bindings"
DEFAULT_REGION = "us-east-1"


@dataclass(frozen=True)
class EndpointConfig:
    """The validated local authorization backend configuration."""

    url: str
    port: int
    region: str
    roles_table: str
    rrm_table: str
    access_key_id: str
    secret_access_key: str
    binding_table: str = DEFAULT_BINDING_TABLE


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def from_process_env() -> EndpointConfig:
    """Read the controlled backend configuration from ``COA_AUTH_*`` variables."""
    return EndpointConfig(
        url=_env("COA_AUTH_ENDPOINT", DEFAULT_ENDPOINT),
        port=int(_env("COA_AUTH_ENDPOINT_PORT", str(DEFAULT_PORT))),
        region=_env("COA_AUTH_REGION", DEFAULT_REGION),
        roles_table=_env("COA_AUTH_ROLES_TABLE", DEFAULT_ROLES_TABLE),
        rrm_table=_env("COA_AUTH_RRM_TABLE", DEFAULT_RRM_TABLE),
        access_key_id=_env("COA_AUTH_ACCESS_KEY_ID"),
        secret_access_key=_env("COA_AUTH_SECRET_ACCESS_KEY"),
        binding_table=_env("COA_AUTH_OIDC_BINDING_TABLE", DEFAULT_BINDING_TABLE),
    )


def validate(config: EndpointConfig) -> list[str]:
    """Return configuration errors without touching the network or echoing secrets."""
    errors: list[str] = []
    for name in ("url", "region", "roles_table", "rrm_table", "access_key_id", "secret_access_key"):
        if not getattr(config, name):
            errors.append(f"missing:{name}")
    if config.roles_table and config.roles_table == config.rrm_table:
        errors.append("table_names_not_distinct")
    if config.binding_table and config.binding_table in {config.roles_table, config.rrm_table}:
        errors.append("binding_table_name_conflict")

    parsed = urlparse(config.url)
    if parsed.scheme != "http":
        errors.append("endpoint_scheme_not_http")
    if parsed.hostname not in ALLOWED_HOSTS:
        errors.append("endpoint_host_not_loopback")
    if parsed.port != config.port:
        errors.append("endpoint_port_mismatch")
    if parsed.path not in ("", "/") or parsed.username or parsed.password or parsed.query or parsed.fragment:
        errors.append("endpoint_contains_extra_components")
    return errors


def build_environment(config: EndpointConfig) -> dict[str, str]:
    """Build the SDK environment for one backend, closing proxy and metadata escape hatches."""
    env = {
        "AWS_REGION": config.region,
        "AWS_DEFAULT_REGION": config.region,
        "ROLES_TABLE_NAME": config.roles_table,
        "RRM_TABLE_NAME": config.rrm_table,
        "AWS_ENDPOINT_URL_DYNAMODB": config.url,
        "AWS_ACCESS_KEY_ID": config.access_key_id,
        "AWS_SECRET_ACCESS_KEY": config.secret_access_key,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_METADATA_SERVICE_TIMEOUT": "1",
        "AWS_METADATA_SERVICE_NUM_ATTEMPTS": "1",
        "NO_PROXY": "*",
        "no_proxy": "*",
    }
    for name in (*PROXY_VARS, *CREDENTIAL_FILE_VARS):
        env[name] = ""
    return env


def install(config: EndpointConfig) -> dict[str, str]:
    """Validate *config* and install its environment into this process.

    Must be called before importing native authorization modules or building
    SDK clients. Raises ``ValueError`` on any invalid configuration so the
    process fails before issuing a request.
    """
    errors = validate(config)
    if errors:
        raise ValueError("invalid local authorization endpoint: " + ", ".join(errors))
    env = build_environment(config)
    for name, value in env.items():
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)
    secret_keys = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    return {key: ("***" if key in secret_keys else value) for key, value in env.items()}
