# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Command-line entry for the independent local Serve query process.

``coa-local-query-serve`` starts one dedicated loopback-only HTTP process that
serves ``POST /invoke`` for the explicit pinned Cypher path (design.md §A4).
It assembles the *existing* orchestrator over the single local Cypher strategy
and injects the shared identity and authorization services the Serve app
cannot build itself: this is the one place ``coa-mcp`` and ``coa-serve`` meet,
and the dependency direction stays one-way (Serve never imports MCP).

Startup order follows the controlled-endpoint contract: every trusted input —
the loopback bind address, the OIDC configuration, the local query
configuration, the graph registry and rule files, and both read-only proof
registrations — is validated before the port is bound. A configuration that
fails validation disables the query path at startup rather than half-on.
"""

from __future__ import annotations

import argparse
import json
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import uvicorn
from coa_serve.local_query_app import (
    AdmissionUnavailable,
    AuthenticationRequired,
    IdentityDenied,
    LocalQueryServeApp,
    LocalQueryServeDeps,
    build_local_query_app,
)
from coa_serve.local_serve import (
    bound_executor_factory,
    build_model_reader,
    build_orchestrator,
    build_query_authorization,
    build_query_executor,
    load_local_query_config,
)

from .local_auth.cli import _binding_dao
from .local_auth.endpoint import EndpointConfig, from_process_env, install
from .local_auth.identity import IdentityUnavailableError
from .local_auth.oidc_binding import BindingStore
from .local_auth.oidc_config import load_trusted_config
from .local_auth.oidc_identity import IdentityDeniedError, OidcIdentityProvider, OidcIdentityUnavailableError
from .local_auth.oidc_token import LocalAccessTokenValidator, LocalOidcDependencyError, LocalOidcError
from .local_auth.runtime import build_service
from .local_http.guard import is_loopback_host

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8902
DEFAULT_ALLOWED_CLIENT = "coa-local-mcp"
DEFAULT_MAX_WORKERS = 8
DEFAULT_REQUEST_TIMEOUT_S = 10.0
DEFAULT_QUERY_BUDGET_S = 120.0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser; every argument documents its trusted source."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"loopback bind address ({', '.join(sorted({'127.0.0.1', '::1', 'localhost'}))})",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="explicit port for the /invoke endpoint")
    parser.add_argument("--config", type=Path, required=True, help="local query configuration file (paths and sources)")
    parser.add_argument("--oidc-config", type=Path, required=True, help="trusted issuer/client configuration file")
    parser.add_argument("--trust-config", type=Path, required=True, help="trusted local principal configuration file")
    parser.add_argument(
        "--allowed-client",
        action="append",
        default=[],
        dest="allowed_clients",
        help="azp values permitted on the /invoke route (default: " + DEFAULT_ALLOWED_CLIENT + ")",
    )
    parser.add_argument("--audit-jsonl", type=Path, default=None, help="JSONL file for sanitized audit records")
    parser.add_argument(
        "--max-workers", type=int, default=DEFAULT_MAX_WORKERS, help="bounded blocking worker pool size"
    )
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_S,
        help="per-request blocking admission timeout in seconds",
    )
    parser.add_argument(
        "--query-budget",
        type=float,
        default=DEFAULT_QUERY_BUDGET_S,
        help="entry wall-clock budget for one query, in seconds",
    )
    return parser


class JsonlAuditSink:
    """One JSON line per record; both the app's and the executor's audits land here."""

    def __init__(self, path: Path):
        """Fix the output file; the parent directory must already exist."""
        self._path = Path(path)
        self._lock = threading.Lock()

    def __call__(self, record: Any) -> None:
        """Persist one record; the caller decides what a sink failure means."""
        text = record.to_json() if hasattr(record, "to_json") else json.dumps(record)
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def _validate_loopback_host(value: str) -> str:
    """Reject any non-loopback bind address before the port is bound."""
    host = value.strip().lower()
    if not is_loopback_host(host):
        raise ValueError(f"host must be a loopback address, got {value!r}")
    return host


def _endpoint_config() -> EndpointConfig:
    """Install the controlled ExtendDB endpoint environment first."""
    config = from_process_env()
    install(config)
    return config


class _AdmittedValidator:
    """Wrap the shared validator onto the Serve app's admission error contract."""

    def __init__(self, validator: Any):
        """Adopt the shared token validator built at startup."""
        self._validator = validator

    def validate(self, header: str) -> Any:
        try:
            return self._validator.validate(header)
        except LocalOidcError as error:
            raise AuthenticationRequired(str(error)) from None
        except LocalOidcDependencyError as error:
            raise AdmissionUnavailable(str(error)) from None
        except Exception as error:  # noqa: BLE001 - any unexpected failure fails closed
            raise AdmissionUnavailable(f"unexpected:{type(error).__name__}") from None


class _AdmittedIdentityProvider:
    """Wrap one per-request identity provider onto the admission error contract."""

    def __init__(self, provider: Any):
        """Adopt the provider the startup module built for this request."""
        self._provider = provider

    def resolve(self, token: Any) -> Any:
        """Resolve the binding, mapping the shared failure classes."""
        try:
            return self._provider.resolve(token)
        except IdentityDeniedError as error:
            raise IdentityDenied(str(error)) from None
        except (OidcIdentityUnavailableError, IdentityUnavailableError) as error:
            raise AdmissionUnavailable(str(error)) from None
        except Exception as error:  # noqa: BLE001 - any unexpected failure fails closed
            raise AdmissionUnavailable(f"unexpected:{type(error).__name__}") from None


def build_runtime(args: argparse.Namespace) -> LocalQueryServeApp:
    """Assemble the guarded Serve app from validated inputs (no port bound yet)."""
    host = _validate_loopback_host(args.host)
    config = load_local_query_config(args.config)
    trusted = load_trusted_config(args.oidc_config)
    if args.trust_config is not None and not args.trust_config.is_file():
        raise ValueError("trust config file does not exist")

    # Controlled endpoint environment first: later binding DAO construction
    # reads the installed, fail-fast configuration.
    _endpoint_config()

    sink = JsonlAuditSink(args.audit_jsonl) if args.audit_jsonl else None

    # The formal executor behind both read-only registrations; an operator
    # configuration that names no proof files never reaches a running entry.
    executor = build_query_executor(config, audit_sink=sink)

    orchestrator = build_orchestrator(
        config,
        model_reader=build_model_reader(config),
        authorization=build_query_authorization(config),
        executor_factory=bound_executor_factory(executor),
    )

    def identity_provider_factory() -> _AdmittedIdentityProvider:
        """One provider per request, each resolving through a fresh binding store."""
        return _AdmittedIdentityProvider(
            OidcIdentityProvider(
                binding_store_factory=lambda: BindingStore(_binding_dao(from_process_env())),
                identity_config_path=args.trust_config,
            )
        )

    requested_clients = frozenset(args.allowed_clients or [DEFAULT_ALLOWED_CLIENT])
    deps = LocalQueryServeDeps(
        validator=_AdmittedValidator(LocalAccessTokenValidator(trusted)),
        identity_provider_factory=identity_provider_factory,
        authorization_service_factory=build_service,
        orchestrator=orchestrator,
        executor=ThreadPoolExecutor(max_workers=max(1, args.max_workers), thread_name_prefix="coa-local-query"),
        request_timeout_s=args.request_timeout,
        query_budget_s=max(1.0, args.query_budget),
        allowed_clients=requested_clients,
        audit_sink=sink,
    )
    return build_local_query_app(deps, host=host, port=args.port)


def main(argv: list[str] | None = None) -> None:
    """Validate all trusted inputs, then serve /invoke on the loopback port."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        app = build_runtime(args)
    except Exception as exc:  # trusted configuration failures exit early
        parser.error(f"{type(exc).__name__}: {exc}")

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=args.host.strip().lower(),
            port=args.port,
            log_level="warning",
            lifespan="on",
        )
    )
    # Explicit graceful shutdown like the local HTTP MCP entry: SIGTERM and
    # SIGINT stop the serve loop so the process exits 0 and releases the port.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(server, "should_exit", True))
    print(f"local query serve listening on http://{args.host}:{args.port}/invoke", flush=True)
    server.run()


if __name__ == "__main__":
    main()
