# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Loopback-only read-only acceptance probe for local OIDC login.

The probe binds the pieces together in one fixed order and stops at the
first failing layer; denials and faults never reach the graph or model.
Its responses carry the test-principal alias, request id, target domain
and decision only — never tokens, full claims, other-domain grants or
stack traces. This path is not part of Smithy, the web app or MCP routing.
"""

from __future__ import annotations

import contextlib
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .identity import IdentityUnavailableError
from .oidc_binding import BindingUnavailableError
from .oidc_identity import IdentityDeniedError, OidcIdentityProvider, OidcIdentityUnavailableError
from .oidc_token import LocalAccessTokenValidator, LocalOidcDependencyError, LocalOidcError
from .service import SERVICE_UNAVAILABLE, VIEW_ONTOLOGY, AuthorizationService

PROBE_PATH_PREFIX = "/_verify/namespaces/"

LAYER_INVALID_REQUEST = "invalid-request"
LAYER_AUTH_FAILED = "authentication-failed"
LAYER_IDENTITY_DENIED = "identity-denied"
LAYER_NAMESPACE_RESTRICTED = "namespace-restricted"
LAYER_CEDAR_DENIED = "cedar-denied"
LAYER_SERVICE_UNAVAILABLE = "service-unavailable"

STATUS_BY_LAYER = {
    LAYER_INVALID_REQUEST: 400,
    LAYER_AUTH_FAILED: 401,
    LAYER_IDENTITY_DENIED: 403,
    LAYER_NAMESPACE_RESTRICTED: 403,
    LAYER_CEDAR_DENIED: 403,
    LAYER_SERVICE_UNAVAILABLE: 503,
}


@dataclass(frozen=True)
class ProbeAudit:
    """One request's stage outcome with sanitized fields only."""

    status: int
    reject_layer: str
    request_id: str
    principal_alias: str
    namespace_id: str
    binding_reads: int
    candidate_reads: int
    base_reads: int
    probe_calls: int
    detail: str


class VerifyProbe:
    """Fixed-order acceptance handler shared by every probe request."""

    def __init__(
        self,
        *,
        validator: LocalAccessTokenValidator,
        authorization_service: AuthorizationService,
        binding_store_factory: Callable[[], Any],
        identity_config_path: Path,
        allowed_namespaces: frozenset[str],
        allowed_clients: frozenset[str] | None = None,
        request_id_factory: Callable[[], str] | None = None,
    ) -> None:
        """Wire one probe; ``binding_store_factory`` must yield independent stores."""
        self._validator = validator
        self._service = authorization_service
        self._binding_store_factory = binding_store_factory
        self._identity_config_path = identity_config_path
        self._allowed_namespaces = {value.lower() for value in allowed_namespaces}
        self._allowed_clients = allowed_clients
        self._request_id_factory = request_id_factory or (lambda: uuid.uuid4().hex[:16])
        self._lock = threading.Lock()

    def handle(
        self,
        *,
        authorization_header: str | None,
        raw_namespace_id: str,
    ) -> tuple[int, dict[str, Any], ProbeAudit]:
        """Process one GET request; returns (status, safe body, audit record)."""
        request_id = self._request_id_factory()
        binding_reads = 0

        def count_binding_read() -> None:
            nonlocal binding_reads
            binding_reads += 1

        normalized = self._normalize_namespace(raw_namespace_id)
        if normalized is None:
            return self._finish(request_id, LAYER_INVALID_REQUEST, raw_namespace_id, detail="invalid_uuid")

        try:
            token = self._validator.validate(authorization_header, allowed_clients=self._allowed_clients)
        except LocalOidcError as exc:
            return self._finish(request_id, LAYER_AUTH_FAILED, normalized, detail=str(exc))
        except LocalOidcDependencyError as exc:
            return self._finish(request_id, LAYER_SERVICE_UNAVAILABLE, normalized, detail=str(exc))

        provider = OidcIdentityProvider(
            binding_store_factory=self._counting_store_factory(count_binding_read),
            identity_config_path=self._identity_config_path,
        )
        try:
            identity = provider.resolve(token)
        except IdentityDeniedError as exc:
            return self._finish(
                request_id,
                LAYER_IDENTITY_DENIED,
                normalized,
                binding_reads=binding_reads,
                detail=str(exc),
            )
        except (BindingUnavailableError, OidcIdentityUnavailableError, IdentityUnavailableError) as exc:
            return self._finish(
                request_id,
                LAYER_SERVICE_UNAVAILABLE,
                normalized,
                binding_reads=binding_reads,
                detail=str(exc),
            )

        if not identity.allows_namespace(normalized):
            return self._finish(
                request_id,
                LAYER_NAMESPACE_RESTRICTED,
                normalized,
                alias=identity.principal.user_id,
                binding_reads=binding_reads,
                detail="namespace_not_allowed",
            )

        with self._lock:
            decision = self._service.require(identity.principal, VIEW_ONTOLOGY, normalized, probe=lambda _uuid: None)
        if decision.allowed:
            body = self._body(request_id, identity.principal.user_id, normalized, "allowed")
            audit = ProbeAudit(
                status=200,
                reject_layer="",
                request_id=request_id,
                principal_alias=identity.principal.user_id,
                namespace_id=normalized,
                binding_reads=binding_reads,
                candidate_reads=decision.candidate_count,
                base_reads=decision.base_reads,
                probe_calls=decision.probe_calls,
                detail="",
            )
            return 200, body, audit
        layer = LAYER_SERVICE_UNAVAILABLE if decision.code == SERVICE_UNAVAILABLE else LAYER_CEDAR_DENIED
        return self._finish(
            request_id,
            layer,
            normalized,
            alias=identity.principal.user_id,
            binding_reads=binding_reads,
            candidate_reads=decision.candidate_count,
            base_reads=decision.base_reads,
            detail=decision.code,
        )

    def _counting_store_factory(self, counter: Callable[[], None]) -> Callable[[], Any]:
        """Wrap the factory so each store reports its own read count."""

        def factory() -> Any:
            store = self._binding_store_factory()
            original = store.resolve

            def counted_resolve(**kwargs: Any) -> str | None:
                counter()
                return original(**kwargs)

            store.resolve = counted_resolve  # type: ignore[method-assign]
            return store

        return factory

    def _normalize_namespace(self, raw: str) -> str | None:
        """Accept only well-formed UUIDs whose canonical form is allow-listed."""
        try:
            parsed = uuid.UUID(raw)
        except (ValueError, AttributeError, TypeError):
            return None
        if parsed.version != 4:
            return None
        canonical = str(parsed)
        return canonical if canonical in self._allowed_namespaces else None

    def _body(self, request_id: str, alias: str, namespace_id: str, decision: str) -> dict[str, Any]:
        """Build the sanitized response body."""
        return {
            "request_id": request_id,
            "principal_alias": alias,
            "namespace_id": namespace_id,
            "decision": decision,
        }

    def _finish(
        self,
        request_id: str,
        layer: str,
        namespace_id: str,
        *,
        alias: str = "",
        binding_reads: int = 0,
        candidate_reads: int = 0,
        base_reads: int = 0,
        detail: str = "",
    ) -> tuple[int, dict[str, Any], ProbeAudit]:
        """Build a sanitized rejection response and its audit record."""
        status = STATUS_BY_LAYER[layer]
        body = self._body(request_id, alias, namespace_id, "rejected")
        audit = ProbeAudit(
            status=status,
            reject_layer=layer,
            request_id=request_id,
            principal_alias=alias,
            namespace_id=namespace_id,
            binding_reads=binding_reads,
            candidate_reads=candidate_reads,
            base_reads=base_reads,
            probe_calls=0,
            detail=detail,
        )
        return status, body, audit


class VerifyProbeServer:
    """Loopback-only HTTP shell around one VerifyProbe instance."""

    def __init__(
        self,
        probe: VerifyProbe,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        audit_sink: Callable[[ProbeAudit], None] | None = None,
    ) -> None:
        """Bind to loopback only; port 0 picks a free local port.

        ``audit_sink`` receives every :class:`ProbeAudit` exactly once after
        the response has been produced, so callers can persist sanitized
        evidence without changing the HTTP behavior.
        """
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("probe server must bind to loopback")
        self._probe = probe
        self._audit_sink = audit_sink
        self._httpd = ThreadingHTTPServer((host, port), self._handler_class())

    @property
    def port(self) -> int:
        """The actual bound port."""
        return self._httpd.server_address[1]

    def serve_forever(self) -> None:
        """Serve until shutdown is called."""
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        """Stop the server and release the socket."""
        self._httpd.shutdown()
        self._httpd.server_close()

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        probe = self._probe
        audit_sink = self._audit_sink

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if not parsed.path.startswith(PROBE_PATH_PREFIX):
                    self._respond(404, {"decision": "not_found"})
                    return
                raw_id = parsed.path[len(PROBE_PATH_PREFIX) :]
                auth_headers = self.headers.get_all("Authorization") or []
                header = (
                    auth_headers[0] if len(auth_headers) == 1 else "\x00duplicate" if len(auth_headers) > 1 else None
                )
                status, body, audit = probe.handle(
                    authorization_header=header,
                    raw_namespace_id=raw_id,
                )
                if audit_sink is not None:
                    # evidence persistence must never change the response
                    with contextlib.suppress(Exception):
                        audit_sink(audit)
                self._respond(status, body)

            def _respond(self, status: int, body: dict[str, Any]) -> None:
                import json

                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                """Silence default access logging; probe audit is recorded in code."""
                return

        return Handler
