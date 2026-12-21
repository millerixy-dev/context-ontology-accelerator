# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local Serve query app: one ``POST /invoke`` behind its own admission gate.

This is the independently started local Serve entry (design.md §A1/§A4). It
runs the *existing* orchestrator over the single local Cypher strategy, but it
re-verifies everything the caller claims instead of trusting the forwarding
edge: the bearer token is validated again here, the identity is re-resolved
through the same binding source, the domain admission is re-decided by Cedar,
and only then is the payload dispatched — so a forged profile, a stolen token
for the wrong audience, or a scope the caller never had terminates with zero
business reads.

The identity and authorization services are injected by the startup module
(``coa-mcp`` owns them); this module never imports MCP, so the dependency
direction stays one-way. The admission callables speak one small error
contract (:class:`AuthenticationRequired`, :class:`IdentityDenied`,
:class:`AdmissionUnavailable`) that the startup module maps the shared
implementation's own exceptions onto.

Error mapping follows the native Serve contract: controlled ``ServeError``
outcomes answer HTTP 200 with the ``{error, message, requestId, statusCode}``
body, and only transport-class admission failures (no/wrong credential, host
mismatch) answer with a real HTTP status. Both are the shapes
``LocalServeClient`` distinguishes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from coa_ontology.local.control import validate_public_uuid
from pydantic import ValidationError as PydanticValidationError

from .deadline import Deadline
from .exceptions import DataSourceUnavailableError, ServeError
from .models import InvokeRequest
from .tier2.cypher import capability as cypher_capability

# The entry's own wall-clock slack over the request deadline: the in-request
# deadline terminates the work first; this wait limit only catches a resolve
# that hangs past its own budget (design.md §A4: 入口同时限制等待时长).
_ENTRY_WAIT_SLACK_S = 1.0
DEFAULT_QUERY_BUDGET_S = 120.0
DEFAULT_REQUEST_TIMEOUT_S = 10.0
MAX_BODY_BYTES = 1_048_576

# Safe admission audit stage names; raw request material never enters a record.
_STAGE_AUTH = "auth"
_STAGE_IDENTITY = "identity"
_STAGE_NAMESPACE = "namespace"
_STAGE_CEDAR = "cedar"
_STAGE_PAYLOAD = "payload"
_STAGE_DISPATCH = "dispatch"

_QUERY_ACTION = "query"

_ALLOWED_HOSTS_80 = 80


class LocalQueryAdmissionError(Exception):
    """Base for the admission error contract the injected callables raise."""


class AuthenticationRequired(LocalQueryAdmissionError):
    """401: no, malformed, expired or wrong-audience credential."""


class IdentityDenied(LocalQueryAdmissionError):
    """403: the verified token resolves to no usable local principal."""


class AdmissionUnavailable(LocalQueryAdmissionError):
    """503: an identity or authorization dependency is down — fails closed."""


@dataclass(frozen=True)
class LocalQueryServeDeps:
    """Injected dependencies; every trusted input arrives from the startup module.

    ``validator`` maps a raw ``Authorization`` header onto a verified token;
    ``identity_provider_factory`` builds a per-request provider whose
    ``resolve(token)`` yields an object with a stable ``principal.user_id`` and
    ``allows_namespace(namespace)``; ``authorization_service_factory`` builds a
    Cedar service whose ``require(principal, action, namespace)`` returns a
    decision with ``allowed`` and ``code``. The callables run blocking work and
    speak the admission error contract above; anything else they raise is a
    fail-closed service unavailability.
    """

    validator: Any
    identity_provider_factory: Callable[[], Any]
    authorization_service_factory: Callable[[], Any]
    orchestrator: Any
    executor: ThreadPoolExecutor
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S
    query_budget_s: float = DEFAULT_QUERY_BUDGET_S
    allowed_clients: frozenset[str] = field(default_factory=frozenset)
    audit_sink: Callable[[dict[str, Any]], None] | None = None
    correlation_factory: Callable[[], str] | None = None


def loopback_allowed_hosts(host: str, port: int) -> frozenset[str]:
    """Exact ``Host`` header values that address this loopback listener.

    Same aliasing rule as the MCP guard: ``localhost`` addresses the same
    loopback listener as the numeric bind address, and port 80 also accepts the
    port-less form.
    """
    if host == "::1":
        aliases: tuple[str, ...] = ("[::1]", "localhost")
    elif host == "localhost":
        aliases = ("localhost", "127.0.0.1", "[::1]")
    else:
        aliases = (host, "localhost")
    values = {f"{alias}:{port}".lower() for alias in aliases}
    if port == _ALLOWED_HOSTS_80:
        values.update(alias.lower() for alias in aliases)
    return frozenset(values)


def build_local_query_app(deps: LocalQueryServeDeps, *, host: str, port: int) -> LocalQueryServeApp:
    """Assemble the app with the exact host allow-list of the real listener."""
    return LocalQueryServeApp(deps, allowed_hosts=loopback_allowed_hosts(host, port))


class LocalQueryServeApp:
    """Pure ASGI app: admit, re-verify, then dispatch the pinned Cypher request."""

    def __init__(self, deps: LocalQueryServeDeps, *, allowed_hosts: frozenset[str]) -> None:
        """Wire the injected dependencies; nothing here touches the network."""
        self._deps = deps
        self._allowed_hosts = {value.lower() for value in allowed_hosts}
        self._correlation_factory = deps.correlation_factory or (lambda: uuid.uuid4().hex)

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        """Handle one HTTP scope; every outcome is a JSON answer."""
        if scope["type"] != "http":
            return
        correlation_id = self._correlation_factory()
        if scope.get("method") != "POST" or scope.get("path") != "/invoke":
            await self._status_error(send, correlation_id, 404, "NOT_FOUND", "The resource is not available.")
            return
        if not self._host_allowed(scope):
            await self._status_error(send, correlation_id, 421, "HOST_FORBIDDEN", "The request host is not allowed.")
            return
        try:
            payload = await self._read_body(receive)
        except _BodyError as error:
            await self._status_error(send, correlation_id, error.status, "INVALID_REQUEST", error.message)
            return

        loop = asyncio.get_running_loop()
        try:
            identity = await self._authenticate(loop, scope)
            self._admit_namespace(identity, payload)
            decision = await self._decide(loop, identity, payload)
        except _AdmissionRejection as rejection:
            self._audit(
                correlation_id, correlation_id, outcome="denied", stage=rejection.stage, reason=rejection.reason
            )
            await self._status_error(send, correlation_id, rejection.status, rejection.code, rejection.message)
            return
        request_id = self._request_id(payload, correlation_id)
        try:
            body = await self._dispatch(loop, payload, identity, decision, request_id)
        except _DispatchError as error:
            self._audit(correlation_id, request_id, outcome="error", stage=error.stage, reason=error.reason)
            await self._json(send, 200, error.body)
            return
        self._audit(correlation_id, request_id, outcome="admitted", stage=_STAGE_DISPATCH)
        await self._json(send, 200, body)

    # -- admission -------------------------------------------------------------

    def _host_allowed(self, scope: dict) -> bool:
        """Exactly one Host header matching the real listener; checked before credentials."""
        hosts = [
            value.decode("latin-1").strip().lower()
            for header, value in scope.get("headers") or []
            if header.decode("latin-1").lower() == "host"
        ]
        return len(hosts) == 1 and hosts[0] in self._allowed_hosts

    async def _read_body(self, receive: Callable) -> dict[str, Any]:
        """Collect and parse one JSON body, refusing oversized or malformed input."""
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body = message.get("body") or b""
            size += len(body)
            if size > MAX_BODY_BYTES:
                raise _BodyError(413, "The request body is too large.")
            chunks.append(body)
            if not message.get("more_body"):
                break
        try:
            payload = json.loads(b"".join(chunks))
        except ValueError:
            raise _BodyError(400, "The request body is not valid JSON.") from None
        if not isinstance(payload, dict):
            raise _BodyError(400, "The request body must be a JSON object.")
        return payload

    async def _authenticate(self, loop: Any, scope: dict) -> Any:
        """Validate the bearer token and re-resolve the local principal."""
        headers = [
            value.decode("latin-1")
            for header, value in scope.get("headers") or []
            if header.decode("latin-1").lower() == "authorization"
        ]
        if len(headers) != 1 or not headers[0].startswith("Bearer "):
            raise _AdmissionRejection(
                401,
                "AUTHENTICATION_REQUIRED",
                "Authentication is required.",
                _STAGE_AUTH,
                "missing_or_malformed_bearer",
            )
        header = headers[0]
        deps = self._deps
        try:
            token = await asyncio.wait_for(
                loop.run_in_executor(deps.executor, lambda: deps.validator.validate(header)),
                deps.request_timeout_s,
            )
            if deps.allowed_clients and getattr(token, "client_id", "") not in deps.allowed_clients:
                raise AuthenticationRequired("client_not_permitted_for_query")
            provider = deps.identity_provider_factory()
            identity = await asyncio.wait_for(
                loop.run_in_executor(deps.executor, lambda: provider.resolve(token)),
                deps.request_timeout_s,
            )
        except AuthenticationRequired as error:
            raise _AdmissionRejection(
                401, "AUTHENTICATION_REQUIRED", "Authentication is required.", _STAGE_AUTH, str(error)
            ) from None
        except IdentityDenied as error:
            raise _AdmissionRejection(
                403, "NAMESPACE_UNAVAILABLE", "The namespace is unavailable.", _STAGE_IDENTITY, str(error)
            ) from None
        except AdmissionUnavailable as error:
            raise _AdmissionRejection(
                503, "SERVICE_UNAVAILABLE", "The service is unavailable.", _STAGE_IDENTITY, str(error)
            ) from None
        except TimeoutError:
            raise _AdmissionRejection(
                503, "SERVICE_UNAVAILABLE", "The service is unavailable.", _STAGE_IDENTITY, "admission_timeout"
            ) from None
        except Exception as error:  # noqa: BLE001 - any unexpected admission failure fails closed
            raise _AdmissionRejection(
                503,
                "SERVICE_UNAVAILABLE",
                "The service is unavailable.",
                _STAGE_IDENTITY,
                f"admission_unexpected:{type(error).__name__}",
            ) from None
        if not self._user_id(identity):
            raise _AdmissionRejection(
                403, "NAMESPACE_UNAVAILABLE", "The namespace is unavailable.", _STAGE_IDENTITY, "principal_unresolved"
            ) from None
        return identity

    def _admit_namespace(self, identity: Any, payload: dict[str, Any]) -> None:
        """The verified namespace restriction may only narrow, exactly as discovery does."""
        namespace = payload.get("namespace")
        if not isinstance(namespace, str):
            raise _AdmissionRejection(
                400, "INVALID_REQUEST", "The request namespace is invalid.", _STAGE_NAMESPACE, "missing_namespace"
            )
        try:
            validate_public_uuid(namespace)
        except ValueError:
            raise _AdmissionRejection(
                400, "INVALID_REQUEST", "The request namespace is invalid.", _STAGE_NAMESPACE, "invalid_namespace"
            ) from None
        allows = getattr(identity, "allows_namespace", None)
        if callable(allows) and not allows(namespace):
            raise _AdmissionRejection(
                403, "NAMESPACE_UNAVAILABLE", "The namespace is unavailable.", _STAGE_NAMESPACE, "namespace_not_allowed"
            )

    async def _decide(self, loop: Any, identity: Any, payload: dict[str, Any]) -> Any:
        """Re-decide the Cedar ``query`` action on the public domain UUID."""
        deps = self._deps
        namespace = payload["namespace"]
        try:
            service = await asyncio.wait_for(
                loop.run_in_executor(deps.executor, deps.authorization_service_factory),
                deps.request_timeout_s,
            )
            decision = await asyncio.wait_for(
                loop.run_in_executor(
                    deps.executor,
                    lambda: service.require(identity.principal, _QUERY_ACTION, namespace),
                ),
                deps.request_timeout_s,
            )
        except TimeoutError:
            raise _AdmissionRejection(
                503, "SERVICE_UNAVAILABLE", "The service is unavailable.", _STAGE_CEDAR, "authorization_timeout"
            ) from None
        except _AdmissionRejection:
            raise
        except Exception as error:  # noqa: BLE001 - an authorization dependency failure fails closed
            raise _AdmissionRejection(
                503,
                "SERVICE_UNAVAILABLE",
                "The service is unavailable.",
                _STAGE_CEDAR,
                f"authorization_unexpected:{type(error).__name__}",
            ) from None
        if not getattr(decision, "allowed", False):
            raise _AdmissionRejection(
                403, "NAMESPACE_UNAVAILABLE", "The namespace is unavailable.", _STAGE_CEDAR, "cedar_denied"
            )
        return decision

    # -- dispatch --------------------------------------------------------------

    async def _dispatch(
        self, loop: Any, payload: dict[str, Any], identity: Any, decision: Any, request_id: str
    ) -> dict[str, Any]:
        """Validate the raw payload, rebuild the trusted profile, and resolve."""
        try:
            # The pinned-shape gate: the raw payload is validated before any
            # dispatch, session or engine work (the orchestrator validates
            # again for direct callers).
            cypher_capability.validate_serve_payload(payload)
        except cypher_capability.ExplicitCypherRequestError as error:
            raise _DispatchError(
                _STAGE_PAYLOAD, "invalid_payload", _validation_body(f"Invalid {error.field}.", request_id)
            ) from None

        # The body's profile never grants anything: the trusted profile is
        # rebuilt from the verified identity the admission pipeline resolved.
        payload["profile"] = {"userId": self._user_id(identity), "namespace": payload["namespace"]}
        payload["requestId"] = request_id
        try:
            request = InvokeRequest(**payload)
        except PydanticValidationError as error:
            raise _DispatchError(
                _STAGE_PAYLOAD, "invalid_payload", _validation_body(str(error.errors()[0]["msg"]), request_id)
            ) from None

        options = payload.get("options") or {}
        deadline = Deadline.from_budget(self._deps.query_budget_s, options.get("timeoutMs"))
        try:
            response = await asyncio.wait_for(
                self._deps.orchestrator.resolve(request, deadline=deadline),
                timeout=deadline.budget_s + _ENTRY_WAIT_SLACK_S,
            )
        except TimeoutError:
            raise _DispatchError(
                _STAGE_DISPATCH,
                "timeout",
                DataSourceUnavailableError("Graph query timed out", reason="timeout").to_dict(request_id),
            ) from None
        except ServeError as error:
            raise _DispatchError(_STAGE_DISPATCH, error.error_type, error.to_dict(request_id)) from None
        except Exception as error:  # noqa: BLE001 - the boundary maps every unknown to a controlled body
            raise _DispatchError(
                _STAGE_DISPATCH,
                f"unexpected:{type(error).__name__}",
                {"error": "InternalError", "message": "Internal error", "requestId": request_id, "statusCode": 500},
            ) from None
        # The native envelope serialization: alias names, no nulls, JSON types.
        return response.model_dump(by_alias=True, exclude_none=True, mode="json")

    @staticmethod
    def _user_id(identity: Any) -> str:
        """The stable user id the binding resolved; empty when absent."""
        principal = getattr(identity, "principal", None)
        user_id = getattr(principal, "user_id", None)
        return user_id if isinstance(user_id, str) else ""

    @staticmethod
    def _request_id(payload: dict[str, Any], correlation_id: str) -> str:
        """The caller's correlation id when well-formed, else the server's."""
        value = payload.get("requestId")
        if isinstance(value, str) and 1 <= len(value) <= 128:
            return value
        return correlation_id

    # -- answers and audit -----------------------------------------------------

    async def _status_error(self, send: Callable, correlation_id: str, status: int, code: str, message: str) -> None:
        """One real-HTTP admission rejection with the correlation header."""
        headers = [(b"content-type", b"application/json; charset=utf-8")]
        headers.append((b"x-coa-correlation-id", correlation_id.encode("latin-1")))
        if status == 401:
            headers.append((b"www-authenticate", b"Bearer"))
        body = json.dumps({"code": code, "message": message, "correlationId": correlation_id}).encode("utf-8")
        headers.append((b"content-length", str(len(body)).encode("latin-1")))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _json(self, send: Callable, status: int, payload: dict[str, Any]) -> None:
        """One JSON answer (controlled Serve errors travel under HTTP 200)."""
        body = json.dumps(payload, default=str).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("latin-1")),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    def _audit(
        self, correlation_id: str, request_id: str, *, outcome: str, stage: str, reason: str | None = None
    ) -> None:
        """Persist one sanitized admission record; sink failures never raise."""
        sink = self._deps.audit_sink
        if sink is None:
            return
        record = {"correlationId": correlation_id, "requestId": request_id, "outcome": outcome, "stage": stage}
        if reason:
            record["reason"] = reason
        with contextlib.suppress(Exception):
            sink(record)


class _BodyError(Exception):
    """A malformed or oversized request body, before any admission work."""

    def __init__(self, status: int, message: str):
        """Record the transport-level status and the safe message."""
        self.status = status
        self.message = message
        super().__init__(message)


class _AdmissionRejection(Exception):
    """A transport-level admission failure carrying its fixed safe answer."""

    def __init__(self, status: int, code: str, message: str, stage: str, reason: str):
        """Record the status, safe code/message and the sanitized audit fields."""
        self.status = status
        self.code = code
        self.message = message
        self.stage = stage
        self.reason = reason
        super().__init__(message)


class _DispatchError(Exception):
    """A controlled query outcome delivered as an HTTP 200 error body."""

    def __init__(self, stage: str, reason: str, body: dict[str, Any]):
        """Record the audit fields and the body the caller receives."""
        self.stage = stage
        self.reason = reason
        self.body = body
        super().__init__(reason)


def _validation_body(message: str, request_id: str) -> dict[str, Any]:
    """The native ``ValidationError`` body shape under HTTP 200."""
    return {"error": "ValidationError", "message": message, "requestId": request_id, "statusCode": 400}
