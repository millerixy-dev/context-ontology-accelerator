# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Command-line entry for the local HTTP MCP discovery service.

``coa-local-http-mcp`` starts one dedicated loopback-only Streamable HTTP
process. The CLI validates every trusted input before the port is bound:
loopback bind address, trusted OIDC configuration, trusted principal
configuration, model state directory, ExtendDB endpoint environment and
read-only Fuseki credentials. There is no ``--subject``, no fixed
``--namespace-id`` and no switch that disables authentication — the subject
and the target namespace arrive per request, and every request must carry a
verified access token.

Startup order follows the controlled-endpoint contract: the ExtendDB
endpoint environment is installed first, then the guarded server is
assembled; binding DAOs and SDK clients are created lazily per request.
"""

from __future__ import annotations

import argparse
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import uvicorn

from ..clients.local_serve import LocalServeClient, validate_loopback_endpoint
from ..local_auth.cli import _binding_dao
from ..local_auth.endpoint import EndpointConfig, from_process_env, install
from ..local_auth.oidc_binding import BindingStore
from ..local_auth.oidc_config import load_trusted_config
from ..local_auth.oidc_identity import OidcIdentityProvider
from ..local_auth.oidc_token import LocalAccessTokenValidator
from ..local_auth.runtime import build_service
from .audit import FileAuditSink, LoggerAuditSink
from .guard import LOOPBACK_HOSTS, GuardMiddleware, is_loopback_host
from .server import LocalHttpFastMCP, ServerDeps, build_server

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8901
DEFAULT_MCP_ALLOWED_CLIENT = "coa-local-mcp"
DEFAULT_MAX_WORKERS = 8
DEFAULT_REQUEST_TIMEOUT_S = 10.0
DEFAULT_QUERY_TIMEOUT_S = 120.0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser; every argument documents its trusted source."""
    parser = argparse.ArgumentParser(description=__doc__)
    loopback_help = f"loopback bind address ({', '.join(sorted(LOOPBACK_HOSTS))})"
    parser.add_argument("--host", default=DEFAULT_HOST, help=loopback_help)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="explicit port for the /mcp endpoint")
    parser.add_argument("--oidc-config", type=Path, default=None, help="trusted issuer/client configuration file")
    parser.add_argument("--trust-config", type=Path, default=None, help="trusted local principal configuration file")
    parser.add_argument("--state", type=Path, default=None, help="existing model state directory with control.sqlite3")
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        dest="allowed_origins",
        help="additional exact Origin URL to approve (http on loopback only); repeatable",
    )
    parser.add_argument(
        "--mcp-allowed-client",
        action="append",
        default=[],
        dest="mcp_allowed_clients",
        help="azp values permitted on the MCP route (default: " + DEFAULT_MCP_ALLOWED_CLIENT + ")",
    )
    parser.add_argument("--audit-jsonl", type=Path, default=None, help="JSONL file for sanitized audit records")
    parser.add_argument(
        "--max-workers", type=int, default=DEFAULT_MAX_WORKERS, help="bounded blocking worker pool size"
    )
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_S,
        help="per-request blocking timeout in seconds",
    )
    parser.add_argument(
        "--query-endpoint",
        type=str,
        default=None,
        help="loopback /invoke URL of the independently started local Serve entry; "
        "enables the explicit order query tool (default: discovery only)",
    )
    parser.add_argument(
        "--query-timeout",
        type=float,
        default=DEFAULT_QUERY_TIMEOUT_S,
        help="per-forward wall-clock bound for the local order query, in seconds",
    )
    return parser


def _validate_loopback_host(value: str) -> str:
    """Reject any non-loopback bind address before the port is bound."""
    host = value.strip().lower()
    if not is_loopback_host(host):
        raise ValueError(f"host must be a loopback address, got {value!r}")
    return host


def _validate_extra_origin(value: str) -> str:
    """Extra approved origins must be exact http URLs on loopback hosts."""
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError(f"allowed origin must be an http URL on a loopback host, got {value!r}")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"allowed origin must be a plain origin URL, got {value!r}")
    return value.rstrip("/")


def _validate_state_dir(path: Path) -> Path:
    """The state directory must exist and be readable before listening."""
    if not path.is_dir():
        raise ValueError(f"state directory does not exist: {path}")
    if not os.access(path, os.R_OK):
        raise ValueError(f"state directory is not readable: {path}")
    return path


def _endpoint_config() -> EndpointConfig:
    """Install the controlled ExtendDB endpoint environment first."""
    config = from_process_env()
    install(config)
    return config


def build_runtime(args: argparse.Namespace) -> tuple[LocalHttpFastMCP, GuardMiddleware]:
    """Assemble the guarded app from validated inputs (no port bound yet)."""
    host = _validate_loopback_host(args.host)
    state_dir = _validate_state_dir(args.state)
    username = os.environ.get("COA_VS01_READER_USER", "")
    password = os.environ.get("COA_VS01_READER_PASSWORD", "")
    if not username or not password:
        raise ValueError("set COA_VS01_READER_USER and COA_VS01_READER_PASSWORD")

    # Controlled endpoint environment first: later DAO and SDK construction
    # reads the installed, fail-fast configuration.
    _endpoint_config()
    trusted = load_trusted_config(args.oidc_config)

    requested_clients = frozenset(args.mcp_allowed_clients or [DEFAULT_MCP_ALLOWED_CLIENT])
    unknown_clients = requested_clients - trusted.client_ids()
    if unknown_clients:
        raise ValueError(f"MCP clients not registered in the trusted OIDC config: {sorted(unknown_clients)}")

    extra_origins = tuple(_validate_extra_origin(value) for value in args.allowed_origins)
    audit_sink = FileAuditSink(args.audit_jsonl) if args.audit_jsonl else LoggerAuditSink()
    executor = ThreadPoolExecutor(max_workers=max(1, args.max_workers), thread_name_prefix="coa-local-http")

    # The query tool exists only when the operator named the trusted loopback
    # Serve entry; without it the surface stays discovery-only and no query
    # parameter, flag or environment value can turn forwarding on.
    query_client = None
    if args.query_endpoint:
        endpoint = validate_loopback_endpoint(args.query_endpoint)
        query_client = LocalServeClient(endpoint=endpoint, timeout_s=max(1.0, args.query_timeout))

    def identity_provider_factory() -> OidcIdentityProvider:
        """One provider per request, each resolving through a fresh binding store."""
        return OidcIdentityProvider(
            binding_store_factory=lambda: BindingStore(_binding_dao(from_process_env())),
            identity_config_path=args.trust_config,
        )

    deps = ServerDeps(
        validator=LocalAccessTokenValidator(trusted),
        identity_provider_factory=identity_provider_factory,
        service_factory=build_service,
        state_dir=state_dir,
        username=username,
        password=password,
        audit_sink=audit_sink,
        executor=executor,
        request_timeout_s=args.request_timeout,
        mcp_allowed_clients=requested_clients,
        query_client=query_client,
    )
    mcp, guard = build_server(deps, host=host, port=args.port, extra_allowed_origins=extra_origins)
    return mcp, guard


def main(argv: list[str] | None = None) -> None:
    """Validate all trusted inputs, then serve /mcp on the loopback port."""
    parser = build_parser()
    args = parser.parse_args(argv)
    for required in ("oidc_config", "trust_config", "state"):
        if getattr(args, required) is None:
            parser.error(f"--{required.replace('_', '-')} is required")
    if args.trust_config is not None and not args.trust_config.is_file():
        parser.error(f"trust config file does not exist: {args.trust_config}")

    try:
        _mcp, guard = build_runtime(args)
    except ValueError as exc:
        parser.error(str(exc))
    except Exception as exc:  # trusted config and endpoint failures exit early
        parser.error(f"{type(exc).__name__}: {exc}")

    server = uvicorn.Server(
        uvicorn.Config(
            guard,
            host=args.host.strip().lower(),
            port=args.port,
            log_level="warning",
            lifespan="on",
        )
    )
    # Explicit graceful shutdown like the VS-AUTH-02 probe entry: SIGTERM and
    # SIGINT stop the serve loop so the process exits 0 and releases the port.
    import signal

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(server, "should_exit", True))
    print(f"local http mcp listening on http://{args.host}:{args.port}/mcp", flush=True)
    server.run()


if __name__ == "__main__":
    main()
