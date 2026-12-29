# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""MCP Server configuration."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Literal

from coa_common.config import resolve_region
from coa_common.flags import flag_on
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings

# Set to "true" on the MCP runtime only with CDK context or Terraform variable ``mcp_metric_write_tools=true``.
METRIC_WRITE_TOOLS_ENV = "MCP_METRIC_WRITE_TOOLS_ENABLED"


def metric_write_tools_on() -> bool:
    """Whether the deployment registers the metric tools that write or delete (``MCP_METRIC_WRITE_TOOLS_ENABLED``).

    Off by default: a deployment serves the read tools only, as the v0.3.11 MCP server did, so an MCP client that
    auto-approves every COA tool cannot write or delete a metric until the operator opts in.
    """
    return flag_on(METRIC_WRITE_TOOLS_ENV, default=False)


class MCPConfig(BaseSettings):
    """Configuration for the MCP Server.

    Values are loaded from environment variables with the ``SCL_`` prefix.
    """

    model_config = {"env_prefix": "SCL_"}

    # General
    environment: str = "dev"
    log_level: str = "INFO"

    # AWS — SCL_AWS_REGION wins when set; otherwise resolve from the runtime
    # environment (AWS_REGION, then AWS_DEFAULT_REGION, then us-east-1).
    # Nothing in infra/ sets SCL_AWS_REGION — the MCP stack sets AWS_REGION —
    # so a hardcoded default here pinned every deployment's downstream calls
    # (Lambda invokes, Context Manager endpoint) to us-east-1 and broke every
    # MCP tool in any other region. default_factory keeps the pydantic
    # env lookup precedence intact while making the fallback region-aware.
    aws_region: str = Field(default_factory=resolve_region)

    # MCP Server. Loopback unless SCL_MCP_HOST says otherwise; the deployed container sets 0.0.0.0 behind
    # AgentCore's ingress and authorizer (infra/lib/stacks/services/mcp-stack.ts).
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8000

    # How tool calls map onto Context Manager runtime sessions (microVMs):
    # "mcp_session" (default) = one per (caller, MCP session); "caller" = one per
    # (caller, namespace), for clients that open a new MCP session per tool call.
    cm_session_scope: Literal["mcp_session", "caller"] = "mcp_session"

    # Auth
    auth_enabled: bool = True
    # VS00-AUTH-01: optional, single-namespace fixture for local schema discovery only.
    vs00_schema_file: Path | None = None

    # Native-MCP local mode (macOS VS02A): when any SCL_LOCAL_* value is set,
    # coa_mcp.local_native dispatches describe_schema and the explicit Cypher
    # query to the local assembly (loopback Serve, Fuseki discovery) instead of
    # the AWS backends. All four values are required together; see
    # _require_complete_local_mode.
    local_oidc_config: Path | None = None
    local_trust_config: Path | None = None
    local_state_dir: Path | None = None
    local_query_endpoint: str | None = None

    # Generic backend dispatch extension (SCL_MCPX_*): registers additional
    # read-only routes beside the native path — shared ontology discovery plus
    # one explicit-strategy query backend served by the independently started
    # loopback SQL entry. Choose one discovery source: state_dir (graph state),
    # ttl_manifest (static TTL file) or ttl_release_root (the engine's ACTIVE
    # pointer under the shared release root); see _require_complete_extension.
    # Never rewrites process env or the default SDK session.
    mcpx_oidc_config: Path | None = None
    mcpx_trust_config: Path | None = None
    mcpx_ttl_manifest: Path | None = None
    # Route B (VS-ONTOLOGY-012): the shared release root whose ACTIVE row the
    # engine commits. Deliberately NOT SCL_-prefixed — the same variable names
    # the engine's own deployment backend, so one env block serves all processes.
    mcpx_ttl_release_root: Path | None = Field(default=None, validation_alias="COA_TTL_RELEASE_ROOT")
    mcpx_state_dir: Path | None = None
    mcpx_sql_endpoint: str | None = None
    mcpx_sql_namespaces: str | None = None

    @model_validator(mode="after")
    def _require_complete_extension(self) -> MCPConfig:
        """The extension is all-or-nothing and never runs unauthenticated.

        Discovery and the second backend are provided together by one explicit
        assembly, with a graph state directory or a TTL manifest.
        """
        settings: dict[str, object] = {
            "SCL_MCPX_OIDC_CONFIG": self.mcpx_oidc_config,
            "SCL_MCPX_TRUST_CONFIG": self.mcpx_trust_config,
            "SCL_MCPX_STATE_DIR": self.mcpx_state_dir,
            "SCL_MCPX_SQL_ENDPOINT": self.mcpx_sql_endpoint,
            "SCL_MCPX_SQL_NAMESPACES": self.mcpx_sql_namespaces,
        }
        if self.mcpx_ttl_manifest is not None and self.mcpx_ttl_release_root is not None:
            raise ValueError(
                "set one TTL discovery source: SCL_MCPX_TTL_MANIFEST (static) or "
                "COA_TTL_RELEASE_ROOT (ACTIVE), not both"
            )
        if self.mcpx_ttl_manifest is not None:
            if self.mcpx_state_dir is not None or not self.mcpx_ttl_manifest.is_absolute():
                raise ValueError("SCL_MCPX_TTL_MANIFEST requires an absolute path and excludes SCL_MCPX_STATE_DIR")
            settings.pop("SCL_MCPX_STATE_DIR")
            settings["SCL_MCPX_TTL_MANIFEST"] = self.mcpx_ttl_manifest
        if self.mcpx_ttl_release_root is not None:
            if self.mcpx_state_dir is not None or not self.mcpx_ttl_release_root.is_absolute():
                raise ValueError("COA_TTL_RELEASE_ROOT requires an absolute path and excludes SCL_MCPX_STATE_DIR")
            settings.pop("SCL_MCPX_STATE_DIR")
            settings["COA_TTL_RELEASE_ROOT"] = self.mcpx_ttl_release_root
        if not any(value is not None for value in settings.values()):
            return self
        missing = sorted(name for name, value in settings.items() if value is None)
        if missing:
            raise ValueError(
                "the dispatch extension is all-or-nothing (discovery and the SQL backend are "
                f"provided together); missing: {', '.join(missing)}"
            )
        if not self.auth_enabled:
            raise ValueError(
                "SCL_AUTH_ENABLED=false cannot be combined with SCL_MCPX_*: the extension "
                "always authenticates each request against its trusted OIDC configuration."
            )
        if self.local_query_endpoint is not None and self.mcpx_sql_endpoint == self.local_query_endpoint:
            raise ValueError(
                "SCL_MCPX_SQL_ENDPOINT must differ from SCL_LOCAL_QUERY_ENDPOINT: the extension "
                "does not reuse the local Cypher address as its SQL backend."
            )
        if not _is_loopback(self.mcp_host):
            raise ValueError(
                "the dispatch extension serves local identity data, so SCL_MCP_HOST must be a loopback "
                f"address (for example 127.0.0.1), not {self.mcp_host!r}"
            )
        return self

    @model_validator(mode="after")
    def _require_complete_local_mode(self) -> MCPConfig:
        """The local assembly is all-or-nothing and never runs unauthenticated."""
        settings: dict[str, object] = {
            "SCL_LOCAL_OIDC_CONFIG": self.local_oidc_config,
            "SCL_LOCAL_TRUST_CONFIG": self.local_trust_config,
            "SCL_LOCAL_STATE_DIR": self.local_state_dir,
            "SCL_LOCAL_QUERY_ENDPOINT": self.local_query_endpoint,
        }
        if not any(value is not None for value in settings.values()):
            return self
        missing = sorted(name for name, value in settings.items() if value is None)
        if missing:
            raise ValueError(
                "local native mode requires SCL_LOCAL_OIDC_CONFIG, SCL_LOCAL_TRUST_CONFIG, "
                f"SCL_LOCAL_STATE_DIR and SCL_LOCAL_QUERY_ENDPOINT together; missing: {', '.join(missing)}"
            )
        if not self.auth_enabled:
            raise ValueError(
                "SCL_AUTH_ENABLED=false cannot be combined with SCL_LOCAL_*: the local mode "
                "always authenticates each request against the trusted OIDC configuration."
            )
        if self.vs00_schema_file is not None:
            raise ValueError("SCL_VS00_SCHEMA_FILE (the VS00 fixture) is mutually exclusive with SCL_LOCAL_*")
        if not _is_loopback(self.mcp_host):
            raise ValueError(
                "local native mode serves local identity data, so SCL_MCP_HOST must be a loopback "
                f"address (for example 127.0.0.1), not {self.mcp_host!r}"
            )
        return self

    @model_validator(mode="after")
    def _refuse_auth_disabled_in_container(self) -> MCPConfig:
        # SCL_MCP_MODE=true is what makes the shared container image start the MCP
        # server (packages/context-manager/Dockerfile), so it marks every deployed run.
        if not self.auth_enabled and os.environ.get("SCL_MCP_MODE") == "true":
            raise ValueError(
                "SCL_AUTH_ENABLED=false is for local development only and cannot be used "
                "with SCL_MCP_MODE=true (the deployed MCP runtime)."
            )
        if not self.auth_enabled and not _is_loopback(self.mcp_host):
            raise ValueError(
                f"SCL_AUTH_ENABLED=false runs tools without authentication, so SCL_MCP_HOST must be a "
                f"loopback address (for example 127.0.0.1), not {self.mcp_host!r}."
            )
        return self


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
