# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Starlette entry: a per-request gate from Host check to modeled response.

Order is fixed and visible in :meth:`LocalApiApp.handle`: Host and Origin
checks, route resolution (404/405 before any credential work), bearer
validation with the issuer's client list and then the entry's web-client check,
per-request identity resolution, and only then the operation processor with its
Cedar decision and reads. Routes match on method and path together; the 405
fallback advertises every method registered for the concrete path. POST
operations parse their JSON body after authentication, native-parity. Every
response carries a request id and no-store; every outcome is one audit line.
Nothing is shared between requests: identity, decisions and DAO contexts live
in the handler scope only.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from coa_common.response import ERROR_TYPE_HEADER, MODELED_ERROR_TYPES
from coa_mcp.local_auth.identity import IdentityUnavailableError
from coa_mcp.local_auth.oidc_binding import BindingUnavailableError
from coa_mcp.local_auth.oidc_identity import (
    IdentityDeniedError,
    OidcIdentityProvider,
    OidcIdentityUnavailableError,
)
from coa_mcp.local_auth.oidc_token import (
    JwksUnavailableError,
    LocalAccessTokenValidator,
    LocalOidcError,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auditing import AuditLog
from .config import LocalApiSettings
from .contract import OperationBinding, PathEncodingError, decode_path_params, extract_path_params, split_raw_path
from .handlers import OperationError, OperationResult

_CACHE_CONTROL = "Cache-Control"
_NO_STORE = "no-store"
_REQUEST_ID_HEADER = "x-amzn-requestid"
# Defensive cap for JSON request bodies on the loopback entry; the generated
# request models validate the semantic bounds, this only refuses absurd input.
_MAX_BODY_BYTES = 1024 * 1024

# Deterministic Allow-header order for the methods registered on one path.
_METHOD_ORDER = {"DELETE": 0, "GET": 1, "HEAD": 2, "OPTIONS": 3, "PATCH": 4, "POST": 5, "PUT": 6}


@dataclass
class GateServices:
    """Wired dependencies the app hands to each request."""

    validator: LocalAccessTokenValidator
    identity_provider: OidcIdentityProvider
    bindings: dict[str, OperationBinding]
    operation_runner: Any  # async callable (binding, request context) -> OperationResult
    audit: AuditLog


@dataclass
class _Outcome:
    """One gate outcome: response plus its audit annotations."""

    response: Response
    status: int
    reason: str
    stage: str = ""
    subject: str = ""
    operation: str = ""
    path_template: str = ""
    counters: dict[str, int] | None = None


class LocalApiApp:
    """ASGI application serving only the explicitly bound operations."""

    def __init__(self, settings: LocalApiSettings, services: GateServices) -> None:
        """Bind the app to its settings and wired services."""
        self._settings = settings
        self._services = services
        self._allowed_hostports = settings.allowed_hostports
        origin = urlparse(settings.web_origin)
        self._allowed_origin = f"{origin.scheme}://{origin.netloc}"

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """ASGI entry; only HTTP requests are handled."""
        if scope["type"] != "http":
            return
        request = Request(scope, receive)
        outcome = await self.handle(request)
        await outcome.response(scope, receive, send)

    async def handle(self, request: Request) -> _Outcome:
        """Run the full gate for one request and return its outcome."""
        request_id = uuid.uuid4().hex
        started = time.monotonic()
        method = request.method
        # Route on the still-encoded ASGI raw path, segment by segment, so a
        # client that fully encodes each segment may carry %2F inside an
        # identifier (OntologyId may contain slashes). Every segment is decoded
        # exactly once here to refuse invalid escapes with a modeled 400
        # before any route or credential work; parameter values share that
        # single decode (they are decoded from their raw segment again below,
        # which is the same pure, once-only transformation).
        try:
            raw_path, _raw_segments, _decoded_segments = split_raw_path(request.scope.get("raw_path"))
        except PathEncodingError:
            return self._error(
                400,
                "The request path contains invalid percent-encoding.",
                request_id,
                reason="invalid-request",
            )

        def done(outcome: _Outcome) -> _Outcome:
            self._audit_outcome(request_id, started, method, raw_path, outcome)
            return outcome

        # 1) Host: the authority must name the console origin or this API.
        host_header = request.headers.get("host", "")
        hostname, _, port_text = host_header.partition(":")
        try:
            port = int(port_text) if port_text else (443 if request.url.scheme == "https" else 80)
        except ValueError:
            port = -1
        if (hostname.lower(), port) not in self._allowed_hostports:
            return done(self._error(403, "Access denied for this host.", request_id, reason="host-forbidden"))

        # 2) Origin: when a browser sends one, it must be the registered console.
        origin_header = request.headers.get("origin")
        if origin_header is not None and origin_header != self._allowed_origin:
            return done(self._error(403, "Access denied for this origin.", request_id, reason="origin-forbidden"))

        # 3) Route resolution before any credential work. Routes match on
        #    method and path together; a path registered only for other
        #    methods is 405 with the exact Allow list, anything else is 404.
        binding = self._match_route(method, raw_path)
        if binding is None:
            allow = allowed_methods_for_path(self._services.bindings, raw_path)
            if allow:
                outcome = self._error(
                    405,
                    "Method not allowed.",
                    request_id,
                    reason="method-not-allowed",
                    extra_headers={"Allow": allow},
                    operation=matched_operation(self._services.bindings, raw_path),
                    path_template=matched_template(self._services.bindings, raw_path),
                )
            else:
                outcome = self._error(404, "Route not found.", request_id, reason="route-not-found")
            return done(outcome)
        outcome_operation = binding.operation_id
        outcome_template = binding.raw_path

        # 4) Credentials: validator with the issuer's own client list, then the
        #    entry's web-client check as a second, independent gate.
        try:
            verified = self._services.validator.validate(request.headers.get("authorization"))
        except JwksUnavailableError:
            return done(
                self._error(
                    503,
                    "The identity backend is not readable right now.",
                    request_id,
                    reason="service-unavailable",
                    stage="identity",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )
        except LocalOidcError:
            return done(
                self._error(
                    401,
                    "Authentication required.",
                    request_id,
                    reason="authentication-failed",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )
        if verified.client_id != self._settings.web_client_id:
            return done(
                self._error(
                    401,
                    "Authentication required.",
                    request_id,
                    reason="authentication-failed",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )

        # 5) Identity: verified pair -> trusted principal, per request.
        try:
            request_identity = self._services.identity_provider.resolve(verified)
        except IdentityDeniedError:
            return done(
                self._error(
                    403,
                    "Access denied for this identity.",
                    request_id,
                    reason="identity-denied",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )
        except (BindingUnavailableError, OidcIdentityUnavailableError, IdentityUnavailableError):
            return done(
                self._error(
                    503,
                    "The identity backend is not readable right now.",
                    request_id,
                    reason="service-unavailable",
                    stage="identity",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )

        # 6) POST body: parsed after authentication, native-handler parity.
        #    Missing, invalid or oversized JSON is a modeled 400 before the
        #    operation processor runs; GET operations carry no body.
        body: dict[str, Any] | None = None
        if binding.method == "POST":
            parse_outcome, parsed = await self._parse_json_body(
                request, request_id, outcome_operation, outcome_template
            )
            if parse_outcome is not None:
                return done(parse_outcome)
            body = parsed

        # 7) Operation processor (Cedar decision + reads) with caller-safe errors.
        try:
            raw_params = extract_path_params(binding.raw_path, raw_path) or {}
            # Decode each parameter from its raw segment exactly once; all
            # segments were validated above, so this cannot raise.
            path_params = decode_path_params(raw_params)
        except PathEncodingError:
            return done(
                self._error(
                    400,
                    "The request path contains invalid percent-encoding.",
                    request_id,
                    reason="invalid-request",
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )
        try:
            result: OperationResult = await self._services.operation_runner(
                binding=binding,
                request_identity=request_identity,
                verified=verified,
                query_params=dict(request.query_params),
                path_params=path_params,
                body=body,
            )
            return done(
                _Outcome(
                    response=JSONResponse(
                        status_code=result.status,
                        content=result.body,
                        headers={_CACHE_CONTROL: _NO_STORE, _REQUEST_ID_HEADER: request_id, **result.headers},
                    ),
                    status=result.status,
                    reason=result.reason or "ok",
                    subject=request_identity.principal.user_id,
                    operation=outcome_operation,
                    path_template=outcome_template,
                    counters=result.counters,
                )
            )
        except OperationError as error:
            headers = (
                {"Allow": allowed_methods_for_path(self._services.bindings, raw_path)} if error.status == 405 else None
            )
            return done(
                _Outcome(
                    response=self._error_body(
                        error.status, {"message": error.message, **error.extra_body}, request_id, headers
                    ),
                    status=error.status,
                    reason=error.reason,
                    stage=error.stage,
                    subject=request_identity.principal.user_id,
                    operation=outcome_operation,
                    path_template=outcome_template,
                    counters=error.counters,
                )
            )
        except Exception:
            return done(
                _Outcome(
                    response=self._error_body(
                        503, "The local control plane is not readable right now.", request_id, None
                    ),
                    status=503,
                    reason="service-unavailable",
                    stage="internal",
                    subject=request_identity.principal.user_id,
                    operation=outcome_operation,
                    path_template=outcome_template,
                )
            )

    def _match_route(self, method: str, path: str) -> OperationBinding | None:
        """Return the binding whose method AND template match; None leaves 404/405 to the caller."""
        return _binding_for_method_path(self._services.bindings, method, path)

    async def _parse_json_body(
        self,
        request: Request,
        request_id: str,
        operation: str,
        path_template: str,
    ) -> tuple[_Outcome | None, Any]:
        """Parse a POST JSON body with native-handler parity.

        Missing, oversized or invalid JSON is a modeled 400 with the native
        create handler's caller-safe messages. Any successfully parsed JSON
        value (object or not) is handed back for model validation in the
        operation processor, exactly like the native handler.
        """
        raw = await request.body()
        if len(raw) > _MAX_BODY_BYTES:
            return (
                self._error(
                    400,
                    "Request body is too large.",
                    request_id,
                    reason="invalid-request",
                    operation=operation,
                    path_template=path_template,
                ),
                None,
            )
        if not raw:
            return (
                self._error(
                    400,
                    "Request body is required",
                    request_id,
                    reason="invalid-request",
                    operation=operation,
                    path_template=path_template,
                ),
                None,
            )
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return (
                self._error(
                    400,
                    "Invalid JSON in request body",
                    request_id,
                    reason="invalid-request",
                    operation=operation,
                    path_template=path_template,
                ),
                None,
            )
        return (None, parsed)

    def _error(
        self,
        status: int,
        message: str,
        request_id: str,
        *,
        reason: str,
        stage: str = "",
        operation: str = "",
        path_template: str = "",
        subject: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> _Outcome:
        """A gate rejection before or around the operation processor."""
        return _Outcome(
            response=self._error_body(status, message, request_id, extra_headers),
            status=status,
            reason=reason,
            stage=stage,
            subject=subject,
            operation=operation,
            path_template=path_template,
        )

    def _error_body(
        self,
        status: int,
        message: Any,
        request_id: str,
        extra_headers: dict[str, str] | None,
    ) -> Response:
        """Modeled-error body with no-store, request id and the native error-type header.

        401 stays a plain bearer challenge without a modeled error type.
        ``message`` is the caller-safe message string or a pre-built body dict
        (message plus contract members such as the ValidationError path).
        """
        headers: dict[str, str] = {_CACHE_CONTROL: _NO_STORE, _REQUEST_ID_HEADER: request_id}
        if extra_headers:
            headers.update(extra_headers)
        error_type = MODELED_ERROR_TYPES.get(status)
        if error_type and status != 401:
            headers[ERROR_TYPE_HEADER] = error_type
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        content = message if isinstance(message, dict) else {"message": message}
        return JSONResponse(status_code=status, content=content, headers=headers)

    def _audit_outcome(
        self,
        request_id: str,
        started: float,
        method: str,
        raw_path: str,
        outcome: _Outcome,
    ) -> None:
        """Write the single audit line for this request (no tokens, cursors or emails)."""
        self._services.audit.write(
            request_id=request_id,
            operation=outcome.operation,
            method=method,
            path_template=outcome.path_template or raw_path,
            status=outcome.status,
            reason=outcome.reason,
            stage=outcome.stage,
            subject=outcome.subject,
            duration_ms=int((time.monotonic() - started) * 1000),
            counters=outcome.counters or {},
        )


def _binding_for_method_path(bindings: dict[str, OperationBinding], method: str, path: str) -> OperationBinding | None:
    """The binding registered for this exact method whose template matches the path."""
    for binding in bindings.values():
        if binding.method == method and extract_path_params(binding.raw_path, path) is not None:
            return binding
    return None


def _binding_for_path(bindings: dict[str, OperationBinding], path: str) -> OperationBinding | None:
    """The first binding whose template matches the concrete path, any method."""
    for binding in bindings.values():
        if extract_path_params(binding.raw_path, path) is not None:
            return binding
    return None


def allowed_methods_for_path(bindings: dict[str, OperationBinding], path: str) -> str:
    """The Allow list for a concrete path: every method registered on a matching template.

    Empty when no template matches the path (the caller answers 404 instead).
    """
    methods = {
        binding.method for binding in bindings.values() if extract_path_params(binding.raw_path, path) is not None
    }
    return ", ".join(sorted(methods, key=lambda name: (_METHOD_ORDER.get(name, 99), name)))


def matched_operation(bindings: dict[str, OperationBinding], path: str) -> str:
    """Operation id of the template matching the path, even for non-GET methods."""
    binding = _binding_for_path(bindings, path)
    return binding.operation_id if binding else ""


def matched_template(bindings: dict[str, OperationBinding], path: str) -> str:
    """Template of the binding matching the path, even for non-GET methods."""
    binding = _binding_for_path(bindings, path)
    return binding.raw_path if binding else path
