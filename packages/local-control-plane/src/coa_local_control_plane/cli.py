# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Command-line entry for the local control-plane API adapter.

``coa-local-api`` starts one loopback-only process serving the four Profile
read operations over the native REST contract, plus the two Namespace
management operations when ``--enable-namespace-management`` is passed.
Startup order follows the controlled-endpoint contract: the ExtendDB endpoint
environment is installed first, the generated contract is validated and the
route bindings built (management bindings only with the explicit flag), then
the guarded Starlette application is assembled and the port bound. The CLI
refuses non-loopback hosts, an occupied port, a web client the issuer does not
know, or — in management mode — a missing state directory. It never terminates
another process and never falls back to another backend.
"""

from __future__ import annotations

import argparse
import asyncio
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import uvicorn
from coa_mcp.local_auth.cli import _binding_dao  # noqa: PLC2701  # shared trusted-input helper
from coa_mcp.local_auth.endpoint import EndpointConfig, from_process_env, install
from coa_mcp.local_auth.oidc_binding import BindingStore
from coa_mcp.local_auth.oidc_config import load_trusted_config
from coa_mcp.local_auth.oidc_identity import OidcIdentityProvider
from coa_mcp.local_auth.oidc_token import LocalAccessTokenValidator
from coa_mcp.local_auth.runtime import build_service
from coa_mcp.local_auth.service import DENIED, SERVICE_UNAVAILABLE

from .app import GateServices, LocalApiApp
from .auditing import AuditLog, FileAuditSink, LoggerAuditSink
from .config import (
    CURSOR_STORE_MAX_ENTRIES,
    DEFAULT_API_AUDIENCE,
    DEFAULT_CURSOR_TTL_S,
    DEFAULT_NAMESPACES_TABLE,
    DEFAULT_PORT,
    DEFAULT_WEB_CLIENT_ID,
    DEFAULT_WEB_ORIGIN,
    LocalApiSettings,
)
from .contract import OperationBinding, build_route_table
from .cursor import CursorStore
from .domain_state import (
    NamespaceMissing,
    NamespaceState,
    NamespaceStateError,
    read_namespace_state,
    validate_target_uuid,
)
from .handlers import ListingDeps, OperationError
from .management import MANAGEMENT_OPERATOR, ManagementServices

DEFAULT_HOST = "127.0.0.1"
DEFAULT_ROLES_TABLE = "coa-poc-roles"


class OntologyDeps:
    """Wired authorization and namespace state for the ontology feature."""

    def __init__(self, *, authz: Any, namespaces_dao: Any) -> None:
        """Bind the authorization service and the Namespaces-table DAO."""
        self.authz = authz
        self.namespaces_dao = namespaces_dao


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser; every argument documents its trusted source."""
    parser = argparse.ArgumentParser(
        prog="coa-local-api",
        description="Local control-plane API adapter for the COA web console (loopback only).",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="loopback bind address (127.0.0.1, ::1 or localhost)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="port for the local API (default 8912)")
    parser.add_argument("--web-origin", default=DEFAULT_WEB_ORIGIN, help="exact Origin URL of the local console")
    parser.add_argument("--web-client-id", default=DEFAULT_WEB_CLIENT_ID, help="azp the entry requires (coa-local-web)")
    parser.add_argument("--api-audience", default=DEFAULT_API_AUDIENCE, help="access-token audience (coa-local-api)")
    parser.add_argument("--oidc-config", type=Path, required=True, help="trusted issuer/client configuration file")
    parser.add_argument("--trust-config", type=Path, required=True, help="trusted local principal configuration file")
    parser.add_argument(
        "--openapi-dir",
        type=Path,
        default=Path("smithy-generated/openapi/openapi"),
        help="directory holding the two generated OpenAPI documents",
    )
    parser.add_argument("--namespaces-table", default=DEFAULT_NAMESPACES_TABLE, help="Namespaces table name")
    parser.add_argument(
        "--roles-table", default=None, help="override the ROLES_TABLE name (defaults to COA_AUTH_ROLES_TABLE)"
    )
    parser.add_argument("--audit-jsonl", type=Path, default=None, help="JSONL file for sanitized audit records")
    parser.add_argument("--cursor-ttl", type=float, default=DEFAULT_CURSOR_TTL_S, help="cursor lifetime seconds")
    parser.add_argument("--max-workers", type=int, default=8, help="bounded blocking worker pool size")
    parser.add_argument(
        "--enable-namespace-management",
        action="store_true",
        help="add CreateNamespace/GetNamespace to the four Profile reads (default off)",
    )
    parser.add_argument(
        "--enable-ontology",
        action="store_true",
        help="add the six ontology operations on top of namespace management (requires it)",
    )
    parser.add_argument(
        "--enable-ontology-runtime",
        action="store_true",
        help="wire the storage-backed ontology processors (requires --enable-ontology)",
    )
    parser.add_argument(
        "--control-state-dir",
        type=Path,
        default=None,
        help="existing state directory holding control.sqlite3 (required with namespace management)",
    )
    return parser


def _validate_loopback_host(value: str) -> str:
    """Reject any non-loopback bind address before the port is bound."""
    host = value.strip().lower()
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError(f"host must be a loopback address, got {value!r}")
    return host


def _validate_web_origin(value: str) -> str:
    """The console origin must be an exact http URL on a loopback host."""
    from urllib.parse import urlparse

    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError(f"web origin must be an http URL on a loopback host, got {value!r}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"web origin must be a plain origin URL, got {value!r}")
    return value.rstrip("/")


def _assert_port_free(host: str, port: int) -> None:
    """Probe the port with a bind; an occupied port is an error, never a takeover."""
    probe = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        probe.bind((host, port))
    except OSError as exc:
        raise ValueError(f"port {port} on {host} is already in use: {exc}") from exc
    finally:
        probe.close()


def _endpoint_config() -> EndpointConfig:
    """Install the controlled ExtendDB endpoint environment first."""
    config = from_process_env()
    install(config)
    return config


def _validate_management_inputs(args: argparse.Namespace) -> Path:
    """Validate the management-mode inputs; return the control state directory.

    The directory must already exist (LocalControl requires the parent of
    ``control.sqlite3``); a missing directory is a startup refusal, not a
    silent creation, so a mispointed state path never writes somewhere new.
    """
    if not args.enable_namespace_management:
        raise ValueError("management inputs require --enable-namespace-management")
    state_dir = args.control_state_dir
    if state_dir is None:
        raise ValueError("--control-state-dir is required with --enable-namespace-management")
    if not state_dir.is_dir():
        raise ValueError(f"control state directory does not exist: {state_dir}")
    return state_dir


def build_app(args: argparse.Namespace) -> LocalApiApp:
    """Assemble the guarded app from validated inputs (no port bound yet)."""
    import os

    host = _validate_loopback_host(args.host)
    web_origin = _validate_web_origin(args.web_origin)

    # Controlled endpoint environment first: later DAO and SDK construction
    # reads the installed, fail-fast configuration. The Handler-side and
    # read-side table names must resolve to the same physical tables.
    endpoint_config = _endpoint_config()
    roles_table = args.roles_table or endpoint_config.roles_table
    if roles_table != endpoint_config.roles_table:
        raise ValueError(
            f"roles table mismatch: handler side {roles_table!r} vs read side {endpoint_config.roles_table!r}"
        )
    trusted = load_trusted_config(args.oidc_config)
    if args.web_client_id not in trusted.client_ids():
        raise ValueError(f"web client {args.web_client_id!r} is not registered in the trusted OIDC config")

    management: ManagementServices | None = None
    if args.enable_namespace_management:
        state_dir = _validate_management_inputs(args)

    settings = LocalApiSettings(
        host=host,
        port=args.port,
        web_origin=web_origin,
        web_client_id=args.web_client_id,
        api_audience=args.api_audience,
        oidc_config_path=args.oidc_config,
        trust_config_path=args.trust_config,
        namespaces_table=args.namespaces_table,
        openapi_dir=args.openapi_dir,
        cursor_ttl_s=args.cursor_ttl,
        audit_jsonl_path=args.audit_jsonl,
    )
    from .config import validate_settings

    errors = validate_settings(settings)
    if errors:
        raise ValueError("invalid local API settings: " + ", ".join(errors))

    ontology_enabled = bool(getattr(args, "enable_ontology", False))
    runtime_enabled = bool(getattr(args, "enable_ontology_runtime", False)) and ontology_enabled
    if ontology_enabled and not args.enable_namespace_management:
        raise ValueError("--enable-ontology requires --enable-namespace-management (same state directory)")
    if getattr(args, "enable_ontology_runtime", False) and not ontology_enabled:
        raise ValueError("--enable-ontology-runtime requires --enable-ontology")
    if runtime_enabled and not os.environ.get("IDEMPOTENCY_TABLE"):
        raise ValueError("--enable-ontology-runtime requires IDEMPOTENCY_TABLE")

    bindings = build_route_table(
        settings.openapi_dir, management=args.enable_namespace_management, ontology=ontology_enabled
    )
    local_model_processors: dict[str, Any] = {}
    ontology_processors: dict[str, Any] = {}
    if ontology_enabled:
        # The eight local-model routes join the same gate table with their own
        # operation identities; a route conflict, a missing authorization
        # mapping or a missing processor refuses startup here.
        from .local_model import build_local_model_processors, ensure_local_model_routes

        local_model_processors = build_local_model_processors()
        ensure_local_model_routes(bindings, local_model_processors)
    audit_sink = FileAuditSink(args.audit_jsonl) if args.audit_jsonl else LoggerAuditSink()

    # The reused native handlers emit CORS headers unconditionally and require
    # the deployed origin; same-origin console traffic never uses them, but the
    # value must name the registered console origin like the cloud deployment.
    os.environ["ALLOWED_ORIGIN"] = web_origin
    # The native handlers read the Handler-side table names; point them at the
    # same physical tables the read side already uses (design decision 2.1).
    os.environ["ROLES_TABLE"] = endpoint_config.roles_table
    os.environ["RESOURCE_ROLE_MAPPINGS_TABLE"] = endpoint_config.rrm_table
    os.environ["NAMESPACES_TABLE"] = settings.namespaces_table

    region = __import__("os").environ["AWS_REGION"]
    from coa_common.aws_config import sync_boto_config

    config = sync_boto_config()
    from coa_common.dao import DynamoDBDAO

    grants_dao = DynamoDBDAO(endpoint_config.rrm_table, region=region, config=config)
    roles_dao = DynamoDBDAO(endpoint_config.roles_table, region=region, config=config)
    namespaces_dao = DynamoDBDAO(settings.namespaces_table, region=region, config=config)
    service = build_service()
    cursors = CursorStore(ttl_s=settings.cursor_ttl_s, max_entries=CURSOR_STORE_MAX_ENTRIES)
    deps = ListingDeps(authz=service, roles_dao=roles_dao, namespaces_dao=namespaces_dao, cursors=cursors)
    executor = ThreadPoolExecutor(max_workers=max(1, args.max_workers), thread_name_prefix="coa-local-api")

    if args.enable_namespace_management:
        from coa_model_runtime.control import LocalControl

        from .management import ManagementHandlers
        from .namespace_ops import create_namespace, get_namespace

        control_path = state_dir / "control.sqlite3"
        # Startup gate: open (and migrate) the control store once, then close.
        # An unusable state path refuses startup before the port binds.
        probe = LocalControl(control_path, admin_operators=frozenset({MANAGEMENT_OPERATOR}))
        probe.close()
        management = ManagementServices(
            authz=service,
            namespaces_dao=namespaces_dao,
            roles_dao=roles_dao,
            mappings_dao=grants_dao,
            control_factory=lambda: LocalControl(control_path, admin_operators=frozenset({MANAGEMENT_OPERATOR})),
            trust_config_path=args.trust_config,
            namespaces_table=settings.namespaces_table,
            roles_table=endpoint_config.roles_table,
            mappings_table=endpoint_config.rrm_table,
            handlers=ManagementHandlers(create_namespace=create_namespace, get_namespace=get_namespace),
        )
    if runtime_enabled:
        # The authorization tables and the ontology tables live on separate
        # loopback ExtendDB instances. Auth DAO clients were already built
        # against COA_AUTH_ENDPOINT; repoint only the SDK default used by the
        # ontology stores before any native ontology module is imported.
        os.environ["AWS_ENDPOINT_URL_DYNAMODB"] = os.environ.get("COA_ONTOLOGY_ENDPOINT", "http://127.0.0.1:18090")
        from .ontology_runtime import build_ontology_runtime

        slots_script = Path(__file__).resolve().parents[4] / "scripts" / "vs-onto01-slots.sh"
        from coa_common.idempotency import IdempotencyStore

        ontology_processors, local_model_processors = build_ontology_runtime(
            control_state_dir=state_dir,
            authz=service,
            namespaces_dao=namespaces_dao,
            store=IdempotencyStore(os.environ["IDEMPOTENCY_TABLE"]),
            background=executor.submit,
            slots_script=slots_script,
            fuseki_password=os.environ.get("COA_DEPLOY_PASSWORD", ""),
        )
        # Ontology clients captured the ontology endpoint when they were
        # constructed. Restore the authorization endpoint for the gate's
        # identity/binding stores, which are built after this block.
        os.environ["AWS_ENDPOINT_URL_DYNAMODB"] = endpoint_config.url
    runner = OperationRunner(
        deps=deps,
        grants_dao=grants_dao,
        executor=executor,
        management=management,
        local_model_processors=local_model_processors,
        ontology_processors=ontology_processors,
        ontology_deps=OntologyDeps(authz=service, namespaces_dao=namespaces_dao) if ontology_enabled else None,
    )

    gate = GateServices(
        validator=LocalAccessTokenValidator(trusted),
        identity_provider=OidcIdentityProvider(
            binding_store_factory=lambda: BindingStore(_binding_dao(from_process_env())),
            identity_config_path=args.trust_config,
        ),
        bindings=bindings,
        operation_runner=runner.run,
        audit=AuditLog(audit_sink),
    )
    return LocalApiApp(settings, gate)


class OperationRunner:
    """Run one operation on the bounded worker pool; the event loop never blocks."""

    def __init__(
        self,
        *,
        deps: ListingDeps | None,
        grants_dao: object,
        executor: ThreadPoolExecutor,
        management: ManagementServices | None = None,
        local_model_processors: dict[str, Any] | None = None,
        ontology_processors: dict[str, Any] | None = None,
        ontology_deps: OntologyDeps | None = None,
    ) -> None:
        """Bind the runner to its services, worker pool and optional management services."""
        self._deps = deps
        self._grants_dao = grants_dao
        self._executor = executor
        self._management = management
        self._local_model_processors = local_model_processors or {}
        self._ontology_processors = ontology_processors or {}
        self._ontology_deps = ontology_deps

    async def run(
        self,
        *,
        binding: object,
        request_identity: object,
        verified: object,
        query_params: dict[str, str],
        path_params: dict[str, str],
        body: dict[str, Any] | None = None,
    ) -> object:
        """Dispatch one bound operation to the worker pool."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            self._run_sync,
            binding,
            request_identity,
            verified,
            query_params,
            path_params,
            body,
        )

    def _run_sync(
        self,
        binding: object,
        request_identity: object,
        verified: object,
        query_params: dict[str, str],
        path_params: dict[str, str],
        body: dict[str, Any] | None = None,
    ) -> object:
        """Synchronous dispatch: the four read operations plus the management operations."""
        from coa_mcp.local_auth.oidc_identity import RequestIdentity
        from coa_mcp.local_auth.oidc_token import VerifiedAccessToken as VerifiedToken

        from .contract import OperationBinding
        from .handlers import get_namespace_role, list_namespaces, list_platform_roles, list_principal_grants_me

        assert isinstance(binding, OperationBinding)
        assert isinstance(request_identity, RequestIdentity)
        assert isinstance(verified, VerifiedToken)
        restrictions = request_identity.namespaces
        identity = request_identity.principal
        is_local_model = binding.operation_id.startswith("LocalModel")
        if is_local_model or binding.resource_type == "Ontology":
            # The ordered pre-handler pipeline: validate the target UUID,
            # narrow by the token's domain restrictions, strong-read the
            # namespace state, then Cedar with the trusted status on writes.
            # The handler only runs when every earlier stage allowed.
            if self._ontology_deps is None:
                # Unwired entry: local-model shape validation still answers,
                # then everything fails closed instead of half-serving.
                if is_local_model:
                    processor = self._local_model_processors.get(binding.operation_id)
                    if processor is None:
                        raise OperationError(
                            status=503,
                            reason="not-provisioned",
                            message="The local-model operations are not configured on this entry.",
                        )
                    return processor(
                        binding=binding,
                        identity=identity,
                        restrictions=restrictions,
                        query_params=query_params,
                        path_params=path_params,
                        body=body,
                    )
                return self._run_ontology(
                    binding,
                    body,
                    identity=identity,
                    restrictions=restrictions,
                    path_params=path_params,
                    query_params=query_params,
                )
            state = self._authorize_domain(binding, identity, restrictions, path_params)
            if is_local_model:
                processor = self._local_model_processors.get(binding.operation_id)
                if processor is None:  # startup binds only registered processors; defensive fail-closed
                    raise OperationError(
                        status=503,
                        reason="not-provisioned",
                        message="The local-model operations are not configured on this entry.",
                    )
                return processor(
                    binding=binding,
                    identity=identity,
                    restrictions=restrictions,
                    query_params=query_params,
                    path_params=path_params,
                    body=body,
                    namespace_state=state,
                )
            return self._run_ontology(
                binding,
                body,
                identity=identity,
                restrictions=restrictions,
                path_params=path_params,
                query_params=query_params,
                namespace_state=state,
            )
        if binding.operation_id == "ListPrincipalGrants":
            return list_principal_grants_me(
                deps=self._deps,
                identity=identity,
                restrictions=restrictions,
                query_params=query_params,
                principal_id=path_params.get("principalId", ""),
            )
        if binding.operation_id == "ListPlatformRoles":
            return list_platform_roles(deps=self._deps, identity=identity, restrictions=restrictions)
        if binding.operation_id == "ListNamespaces":
            return list_namespaces(
                deps=self._deps,
                identity=identity,
                restrictions=restrictions,
                query_params=query_params,
            )
        if binding.operation_id == "GetNamespaceRole":
            return get_namespace_role(
                deps=self._deps,
                identity=identity,
                restrictions=restrictions,
                path_params=path_params,
            )
        return self._run_management(binding, identity, restrictions, path_params, body)

    def _authorize_domain(
        self,
        binding: OperationBinding,
        identity: object,
        restrictions: tuple[str, ...] | None,
        path_params: dict[str, str],
    ) -> NamespaceState:
        """The ordered pre-handler pipeline for every ontology and local-model route.

        UUID validation (400), token domain restrictions (403), the strong
        METADATA read (404 placeholder, 503 unreadable) and then the Cedar
        decision on the Ontology resource — writes carry the trusted
        ``namespaceStatus`` context so default.cedar forbids them outside an
        ACTIVE domain. Nothing business-shaped runs when a stage refuses.
        """
        assert self._ontology_deps is not None
        try:
            target = validate_target_uuid(path_params.get("namespaceId", ""))
        except ValueError as exc:
            raise OperationError(status=400, reason="invalid-request", message=str(exc)) from exc
        if restrictions is not None and target not in restrictions:
            raise OperationError(
                status=403,
                reason="namespace-restricted",
                message="Access denied for this namespace.",
            )
        try:
            state = read_namespace_state(self._ontology_deps.namespaces_dao, target)
        except NamespaceMissing as exc:
            raise OperationError(status=404, reason="namespace-not-found", message="Namespace not found") from exc
        except NamespaceStateError:
            raise OperationError(
                status=503,
                reason="service-unavailable",
                message="The namespace state is not readable right now.",
                stage="namespace-state",
            ) from None
        context = state.context if binding.method == "POST" else None
        decision = self._ontology_deps.authz.require_on_resource(
            identity, binding.action, target, resource_type="Ontology", context=context
        )
        counters = {
            "candidate_reads": decision.candidate_count,
            "base_reads": decision.base_reads,
            "review_skipped": decision.skipped_deleted,
        }
        if decision.code == SERVICE_UNAVAILABLE:
            raise OperationError(
                status=503,
                reason="service-unavailable",
                message="The authorization backend is not readable right now.",
                stage="authorization",
                counters=counters,
            )
        if not decision.allowed or decision.code == DENIED:
            raise OperationError(
                status=403,
                reason="cedar-denied",
                message="Access denied for this operation.",
                counters=counters,
            )
        return state

    def _run_ontology(
        self,
        binding: OperationBinding,
        body: dict[str, Any] | None,
        *,
        identity: object,
        restrictions: tuple[str, ...] | None = None,
        path_params: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
        namespace_state: NamespaceState | None = None,
    ) -> object:
        """Dispatch one ontology operation through its bound processor."""
        if binding.method == "POST":
            from .ontology import OntologyBodyError, canonicalize_ontology_body

            try:
                body = canonicalize_ontology_body(binding.operation_id, body)
            except OntologyBodyError as error:
                raise OperationError(
                    status=400,
                    reason="invalid-request",
                    message=str(error),
                ) from error
        processor = self._ontology_processors.get(binding.operation_id)
        if processor is None:
            raise OperationError(
                status=503,
                reason="not-provisioned",
                message="The ontology operations are not configured on this entry.",
            )
        return processor(
            binding=binding,
            identity=identity,
            restrictions=restrictions,
            path_params=path_params or {},
            query_params=query_params or {},
            body=body,
            namespace_state=namespace_state,
        )

    def _run_management(
        self,
        binding: OperationBinding,
        identity: object,
        restrictions: tuple[str, ...] | None,
        path_params: dict[str, str],
        body: dict[str, Any] | None,
    ) -> object:
        """Dispatch the two management operations; unconfigured mode fails closed."""
        if self._management is None or self._management.handlers is None:
            raise OperationError(
                status=503,
                reason="not-provisioned",
                message="The management operations are not configured on this entry.",
            )
        handlers = self._management.handlers
        if binding.operation_id == "CreateNamespace":
            return handlers.create_namespace(
                deps=self._management,
                identity=identity,
                restrictions=restrictions,
                body=body,
            )
        if binding.operation_id == "GetNamespace":
            return handlers.get_namespace(
                deps=self._management,
                identity=identity,
                restrictions=restrictions,
                path_params=path_params,
            )
        raise OperationError(status=404, reason="route-not-found", message="Route not found.")


def main(argv: list[str] | None = None) -> None:
    """Validate all trusted inputs, then serve the four operations on the loopback port."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        app = build_app(args)
    except ValueError as exc:
        parser.error(str(exc))
    except Exception as exc:  # trusted config, contract and endpoint failures exit early
        parser.error(f"{type(exc).__name__}: {exc}")

    _assert_port_free(args.host.strip().lower(), args.port)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=args.host.strip().lower(),
            port=args.port,
            log_level="warning",
            lifespan="off",
            access_log=False,
        )
    )
    import signal

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(server, "should_exit", True))
    print(
        f"local control-plane api listening on http://{args.host}:{args.port} (origin {args.web_origin})",
        flush=True,
    )
    server.run()


if __name__ == "__main__":
    main()
