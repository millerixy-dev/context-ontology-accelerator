# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""ApiGatewayEventAdapter — the local HTTP entry for vs-ontology-engine-local-backend.

Design.md Decision 3 marks this adapter CONDITIONAL: it exists only because the
native entry is an AWS-hosted SpecRestApi that cannot be deployed into a
customer k8s cluster, and the per-request Lambda event contracts have no
configuration substitute. It converts HTTP requests into the two native event
shapes and calls the UNMODIFIED native handlers in the same process:

    HTTP request
      -> REQUEST authorizer event   -> coa_control_plane.authorization.handler.handler
             (IAM policy Allow/Deny + auth context)
      -> Lambda proxy event         -> coa_ontology.api_proxy_handler.handler
             (forwards ONTOLOGY_ENGINE_ENDPOINT, returns Lambda proxy response)
      -> HTTP response

Native contracts reproduced here (verified against the COA 0.4 baseline
9318d98a, see docs/architecture/authorization/vs-ontology-engine-local-backend-inventory.md):

* Route table. REST API v1 ``resource`` templates come from the native proxy's
  own ``_PATH_MAP`` (+ ``/system-health``); this file keeps no route knowledge
  of its own, so the entry can never drift from native code. A path outside
  the ontology API gets API Gateway's "Missing Authentication Token" 403 —
  namespace/sources/metrics CRUD belong to the control-plane API, which this
  assembly does not serve (tasks 1.3/3.2).
* ``system-health`` is served from the proxy's own route map. Control-plane
  routes (namespaces/roles/grants/principals) are NOT part of that map: they
  belong to the vs-native-namespace-identity slice and are bound only when
  ``CONTROL_PLANE_ROUTES`` is enabled (see ``ControlPlaneRoutes`` below).
  Unbound paths keep API Gateway's "Missing Authentication Token" 403 —
  out-of-scope operations (namespace PUT/DELETE, status PATCH, ...) must not
  reach a business handler.
* Headers are lowercased (REST API v1 event behavior). ``pathParameters`` are
  delivered percent-encoded to the proxy event — the proxy's ``_forward``
  expects exactly that and normalizes encoding itself — and decoded to the
  authorizer event, matching API Gateway's REQUEST authorizer payload.
* ``methodArn`` is ``<arn-prefix>/<METHOD><path>``; on Allow the authorizer's
  own ``arn_prefix + "/*"`` resource is honored (Cedar already scoped the
  action/resource pair).
* Authorization context: the authorizer's ``context`` dict is merged into
  ``requestContext.authorizer`` next to ``principalId`` — this is what the
  proxy reads for ``X-Coa-Principal`` and governed-metric visibility, and what
  the idempotency wrapper reads for the caller identity. No client-supplied
  identity header is ever copied (the proxy sets X-Coa-Principal only from the
  authorizer verdict).
* Deny -> API Gateway's explicit-deny 403 body; token failure is a Deny too
  (the native authorizer converts every internal failure into a Deny policy —
  fail closed), so callers see 403 for invalid/expired tokens, unknown
  principals, role-table outages and Cedar failures alike.
* Routes the authorizer does not map (10 of the proxy's 79, e.g. the legacy
  ``/graph/schema`` alias and ``/embeddings*``) fail closed to denyAll in the
  native mapping — reproduced, not fixed: 403 explicit deny here is native
  behavior.

Usage: run with the environment printed by ``scripts/vs-onto-engine-local.sh
authz-env`` and listen on 127.0.0.1:8337 (the port dedicated to this change).
``GET /ping`` is a LOCAL-ONLY probe (documented; not part of the native
contract) returning the configured engine endpoint without calling it.
With ``CONTROL_PLANE_ROUTES=1`` the entry additionally serves the
vs-native-namespace-identity control-plane route group and — in the same
process — a private stateless DataZone/SSM compat listener on
``NNI_COMPAT_PORT`` (default 8338) that answers only the four SDK operations
native namespace creation actually performs. With ``SOURCES_ROUTES=1``
(vs-jdbc-source-local) the entry also serves the native sources route group
(``SourceRoutes``); both groups follow the same ``RouteGroup`` protocol and
close independently. With ``CREDENTIAL_ALIAS=1`` (vs-jdbc-credential-alias)
``SourceRoutes`` additionally completes blank or short JDBC credential
references from the local credentials file before calling the native handler.
With ``INDUCIBLE_PROJECTION=1`` (vs-local-inducible-source-projection, EP-7)
``SourceRoutes`` additionally projects fully table-reviewed PENDING_REVIEW
database sources as APPROVED in the sources LIST response — a read-only,
independently closable response post-processor composed with the credential
alias on the same seam.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from urllib.parse import parse_qsl, unquote, urlsplit

if TYPE_CHECKING:
    from inducible_projection import InducibleSourceProjection

# The native handlers import heavy packages (FastAPI, boto3, cedarpy). Import
# failure here is a startup failure — the assembly blocks readiness by design.
from coa_control_plane.authorization import handler as native_authorizer
from coa_ontology import api_proxy_handler as native_proxy
from credential_alias import CredentialAliasError, CredentialAliasResolver
from inducible_projection import ResponsePostProcessor

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
_log = logging.getLogger("api_entry")

LISTEN_HOST = os.getenv("API_ENTRY_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("API_ENTRY_PORT", "8337"))

# methodArn pieces. The authorizer only uses the ARN string in the returned
# policy document (and its prefix on Allow), so any account/api id works.
ARN_PREFIX = os.getenv("API_ENTRY_ARN_PREFIX", "arn:aws:execute-api:us-east-1:000000000000:coa-ontology-local/prod")

_SYSTEM_HEALTH = "/system-health"
_LOCAL_PING = "/ping"

# REST API v1 response bodies for the two cases the native gateway answers
# before/instead of the Lambda: an unmatched route and a Deny policy.
_MISSING_TOKEN_BODY = {"message": "Missing Authentication Token"}
_EXPLICIT_DENY_BODY = {"message": "User is not authorized to access this resource with an explicit deny"}

# Native preflight truth: the Smithy @cors trait of the two native services
# generates one OPTIONS MOCK integration per REST path in the merged API
# (smithy-generated OpenAPI). Each carries the path's real methods and the
# fixed Allow-Headers list, so the table below cannot drift from the native
# contract the browser observes.
# Source deployments now live one level deeper under macos; container builds
# may retain /app/deploy/<entry>. Find the generated contracts in either layout.
_OPENAPI_DIR = next(
    (
        parent / "smithy-generated" / "openapi" / "openapi"
        for parent in Path(__file__).resolve().parents
        if (parent / "smithy-generated" / "openapi" / "openapi").is_dir()
    ),
    Path(__file__).resolve().parents[2] / "smithy-generated" / "openapi" / "openapi",
)
_PREFLIGHT_SPECS = ("ControlPlaneService", "DataLayerService")
_PREFLIGHT_MAX_AGE = "3600"


def _load_mock_preflight(spec_dir: Path = _OPENAPI_DIR) -> dict[str, tuple[str, str]]:
    """Preflight ``(Allow-Methods, Allow-Headers)`` per OpenAPI path.

    Read from the native generated OpenAPI MOCK integrations; paths without an
    OPTIONS operation (or without a default response) are absent, and OPTIONS
    on them keeps routing through the authorizer like any other request.
    """
    table: dict[str, tuple[str, str]] = {}
    for spec_name in _PREFLIGHT_SPECS:
        spec = json.loads((spec_dir / f"{spec_name}.openapi.json").read_text(encoding="utf-8"))
        for path, operations in spec.get("paths", {}).items():
            params = (
                operations.get("options", {})
                .get("x-amazon-apigateway-integration", {})
                .get("responses", {})
                .get("default", {})
                .get("responseParameters", {})
            )
            methods = str(params.get("method.response.header.Access-Control-Allow-Methods", "")).strip("'")
            allow_headers = str(params.get("method.response.header.Access-Control-Allow-Headers", "")).strip("'")
            if methods:
                table[path] = (methods, allow_headers)
    return table


class RouteGroup(Protocol):
    """EP-1 route-group protocol (design.md Decision 1), satisfied structurally.

    The adapter asks each bound group in order: ``match`` claims a raw path,
    ``preflight_response`` answers a CORS preflight for a claimed template,
    ``dispatch`` runs one authorized request through the group's native
    handler. ``ControlPlaneRoutes`` is the first implementation; later groups
    (``SourceRoutes``) register themselves in ``main()`` without adapter
    changes.
    """

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        """Claim one RAW (percent-encoded) path; ``None`` leaves it to the next group."""
        ...

    def preflight_response(self, template: str) -> tuple[int, list[tuple[str, str]], bytes]:
        """Answer a CORS preflight for a template this group has claimed."""
        ...

    def dispatch(
        self,
        method: str,
        raw_path: str,
        query: str,
        headers: dict[str, str],
        body: str,
        template: str,
        raw_params: dict[str, str],
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """Authorize and dispatch one request claimed by ``match``."""
        ...


def _dispatch_authorized(
    *,
    method: str,
    raw_path: str,
    query: str,
    headers: dict[str, str],
    body: str,
    template: str,
    raw_params: dict[str, str],
    allowed_methods: set[str],
    handler: Callable[..., dict],
    log_label: str,
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Authorized Lambda-proxy dispatch shared by route groups.

    Unbound method on a bound template and authorizer denies never reach the
    business handler (API Gateway's 403 bodies); a native handler response
    (``statusCode``/``headers``/``body``) converts to the HTTP triple. Same
    semantics as ``ControlPlaneRoutes.dispatch``.
    """
    if method not in allowed_methods:
        _log.info("no_route method=%s path=%s template=%s", method, raw_path, template)
        return 403, _json_headers(), json.dumps(_MISSING_TOKEN_BODY).encode()

    policy = native_authorizer.handler(build_authorizer_event(method, raw_path, headers, template, raw_params), None)
    effect = (policy.get("policyDocument", {}).get("Statement") or [{}])[0].get("Effect", "Deny")
    if effect != "Allow":
        principal = policy.get("principalId", "")
        _log.info("deny method=%s path=%s template=%s principal=%s", method, raw_path, template, principal)
        return 403, _json_headers(), json.dumps(_EXPLICIT_DENY_BODY).encode()

    event = {
        "resource": template,
        "path": raw_path,
        "httpMethod": method,
        "headers": dict(headers),
        "queryStringParameters": {k: v for k, v in parse_qsl(query, keep_blank_values=True)},
        "pathParameters": {k: unquote(v) for k, v in raw_params.items()},
        "requestContext": {
            "authorizer": {"principalId": policy.get("principalId", ""), **policy.get("context", {})},
            "httpMethod": method,
            "path": raw_path,
            "requestId": str(uuid.uuid4()),
        },
        "body": body,
        "isBase64Encoded": False,
    }
    response = handler(event, None)
    status = int(response.get("statusCode", 500))
    out_headers = [
        (str(k), str(v)) for k, v in (response.get("headers") or {}).items() if k.lower() != "content-length"
    ]
    resp_body = str(response.get("body", "")).encode("utf-8")
    _log.info("%s method=%s path=%s template=%s status=%s", log_label, method, raw_path, template, status)
    return status, out_headers, resp_body


class SourceRoutes:
    """vs-jdbc-source-local sources route group (EP-1 extension, closable).

    Bound only when ``SOURCES_ROUTES`` is enabled. The (template, methods) table
    is read from the native generated ControlPlaneService OpenAPI — every path
    under ``/namespaces/{namespaceId}/sources`` — so the entry keeps no route
    knowledge of its own; each template is bound to the UNMODIFIED
    ``coa_sources.api.sources_handler.handler`` (Lambda-proxy dispatch on
    ``event["resource"]``) behind the same native REQUEST authorizer the
    ontology map and the control-plane group use. Every template must exist in
    the authorizer's own ``_PATH_MAPPING`` with the OpenAPI's methods (startup
    failure on drift), and the ontology-side ``induce/datasources`` path stays
    with the ontology map. Out-of-scope operations keep API Gateway's "Missing
    Authentication Token" 403 without touching the sources handler.
    """

    _OPENAPI_NAME = "ControlPlaneService"
    _TEMPLATE_PREFIX = "/namespaces/{namespaceId}/sources"

    def __init__(self, spec_dir: Path = _OPENAPI_DIR) -> None:
        """Load sources templates from the generated OpenAPI and bind the handler."""
        spec = json.loads((spec_dir / f"{self._OPENAPI_NAME}.openapi.json").read_text(encoding="utf-8"))
        mapping = native_authorizer._PATH_MAPPING  # noqa: SLF001 — native route truth
        self._handlers: dict[str, tuple[set[str], Callable[..., dict]]] = {}
        self._preflight: dict[str, tuple[str, str]] = {}
        for path, operations in spec.get("paths", {}).items():
            if not path.startswith(self._TEMPLATE_PREFIX):
                continue
            methods = {m.upper() for m in operations if m != "options"}
            unmapped = methods - set(mapping.get(path, {}))
            if not mapping.get(path) or unmapped:
                raise SystemExit(f"sources routes not mapped by the native authorizer: {path} {sorted(unmapped)}")
            mock = (
                operations.get("options", {})
                .get("x-amazon-apigateway-integration", {})
                .get("responses", {})
                .get("default", {})
                .get("responseParameters", {})
            )
            self._handlers[path] = (methods, self._load_handler())
            self._preflight[path] = (
                str(mock.get("method.response.header.Access-Control-Allow-Methods", "")).strip("'"),
                str(mock.get("method.response.header.Access-Control-Allow-Headers", "")).strip("'"),
            )
        if not self._handlers:
            raise SystemExit(f"no {self._TEMPLATE_PREFIX} templates in the generated OpenAPI")
        self._templates = sorted(self._handlers, key=lambda t: (-t.count("/"), t))
        self._aliases = CredentialAliasResolver.from_env()
        self._projection = self._load_projection()
        # Ordered response post-processor seam (design.md 决策 1): each entry
        # decides its own applicability; dispatch applies them in order so
        # future response-side extensions join the list instead of new branches.
        self._post_processors: list[ResponsePostProcessor] = []
        if self._aliases is not None:
            self._post_processors.append(self._collapse_response)
        if self._projection is not None:
            self._post_processors.append(self._project_response)
        _log.info(
            "source_routes_bound routes=%s alias=%s projection=%s",
            len(self._templates),
            bool(self._aliases),
            self._projection is not None,
        )

    @staticmethod
    def _load_handler() -> Callable[..., dict]:
        # The native sources Lambda, imported unmodified and lazy so the
        # disabled group keeps the ontology-only assembly unchanged.
        from coa_sources.api import sources_handler

        return sources_handler.handler

    @staticmethod
    def _load_projection() -> InducibleSourceProjection | None:
        """The EP-7 projection when ``INDUCIBLE_PROJECTION`` is on, else ``None``.

        Lazy like the native handler: the flag-off assembly never imports the
        projection module's dependencies.
        """
        if os.getenv("INDUCIBLE_PROJECTION", "").lower() not in {"1", "true", "yes"}:
            return None
        from inducible_projection import InducibleSourceProjection

        return InducibleSourceProjection.from_env()

    def _collapse_response(
        self, _method: str, _template: str, status: int, _raw_params: dict[str, str], resp_body: bytes
    ) -> bytes:
        """vs-jdbc-credential-alias seam: shorten known ARNs on 2xx responses."""
        assert self._aliases is not None
        if 200 <= status < 300:
            return self._aliases.collapse_response(resp_body)
        return resp_body

    def _project_response(
        self, method: str, template: str, status: int, raw_params: dict[str, str], resp_body: bytes
    ) -> bytes:
        """vs-local-inducible-source-projection seam (EP-7): rewrite the list response."""
        assert self._projection is not None
        return self._projection.project_response(method, template, raw_params, status, resp_body)

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        """Match one RAW (percent-encoded) path against the sources templates."""
        wanted = path.split("/")
        for template in self._templates:
            parts = template.split("/")
            if len(parts) != len(wanted):
                continue
            params: dict[str, str] = {}
            found = True
            for part, seg in zip(parts, wanted, strict=False):
                if part.startswith("{") and part.endswith("}"):
                    if seg == "":
                        found = False
                        break
                    params[part[1:-1]] = seg
                elif part != seg:
                    found = False
                    break
            if found:
                return template, params
        return None

    def preflight_response(self, template: str) -> tuple[int, list[tuple[str, str]], bytes]:
        """Answer CORS preflights from the Smithy @cors MOCK integration.

        ``security: []``: 200 + CORS headers, no authorizer, no handler. The
        (methods, headers) pair comes from the same OpenAPI as the templates.
        """
        methods, allow_headers = self._preflight[template]
        headers = [
            ("Access-Control-Allow-Origin", os.environ["ALLOWED_ORIGIN"]),
            ("Access-Control-Allow-Headers", allow_headers),
            ("Access-Control-Allow-Methods", methods),
            ("Access-Control-Max-Age", _PREFLIGHT_MAX_AGE),
        ]
        return 200, headers, b""

    def dispatch(
        self,
        method: str,
        raw_path: str,
        query: str,
        headers: dict[str, str],
        body: str,
        template: str,
        raw_params: dict[str, str],
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """Authorize one sources request and dispatch it to the native handler."""
        allowed, handler = self._handlers[template]
        if self._aliases is not None:
            try:
                body = self._aliases.expand_request(body, unquote(raw_params.get("namespaceId", "")))
            except CredentialAliasError as exc:
                return 400, _json_headers(), json.dumps({"message": str(exc)}).encode("utf-8")
        status, out_headers, resp_body = _dispatch_authorized(
            method=method,
            raw_path=raw_path,
            query=query,
            headers=headers,
            body=body,
            template=template,
            raw_params=raw_params,
            allowed_methods=allowed,
            handler=handler,
            log_label="source_routes",
        )
        for processor in self._post_processors:
            resp_body = processor(method, template, status, raw_params, resp_body)
        return status, out_headers, resp_body


class ControlPlaneRoutes:
    """vs-native-namespace-identity control-plane route group (closable).

    Bound only when ``CONTROL_PLANE_ROUTES`` is enabled. The (template,
    method) pairs reproduce the design.md route list, which mirrors the
    generated ControlPlaneService OpenAPI and the native CDK bindings
    (infra/lib/api-routes.ts): the three combined Lambda handlers dispatch on
    ``event["resource"]`` themselves, so this table only fixes which paths and
    methods may reach them — everything else (out-of-scope operations like
    namespace PUT/DELETE or status PATCH, unknown paths) stays unbound and
    keeps API Gateway's "Missing Authentication Token" 403 without touching a
    business handler. Every bound template must exist in the authorizer's own
    ``_PATH_MAPPING``; a mismatch is a startup failure, so the entry can never
    route a path the native Cedar mapping does not know.
    """

    # template -> (allowed methods, native combined handler loader)
    _BINDINGS: dict[str, tuple[set[str], str]] = {
        "/namespaces": ({"GET", "POST"}, "namespace"),
        "/namespaces/{namespaceId}": ({"GET"}, "namespace"),
        "/roles": ({"GET"}, "platform_roles"),
        "/namespaces/{namespaceId}/roles": ({"GET"}, "namespace_roles"),
        "/namespaces/{namespaceId}/roles/{roleId}": ({"GET"}, "namespace_roles"),
        "/namespaces/{namespaceId}/grants": ({"GET", "POST"}, "grants"),
        "/namespaces/{namespaceId}/grants/{grantId}": ({"DELETE"}, "grants"),
        "/principals/{principalId}/grants": ({"GET"}, "grants"),
        "/grants": ({"GET", "POST"}, "grants"),
        "/grants/{grantId}": ({"DELETE"}, "grants"),
    }

    # The exact Allow-Headers string of the native Smithy @cors MOCK
    # integration (generated ControlPlaneService.openapi.json) — the native
    # web client sends X-Amz-User-Agent and Amz-Sdk-Request on every call.
    _PREFLIGHT_HEADERS = (
        "Amz-Sdk-Invocation-Id,Amz-Sdk-Request,Authorization,Content-Length,"
        "Content-Type,x-amz-content-sha256,X-Amz-User-Agent,X-Amzn-Trace-Id"
    )
    _PREFLIGHT_MAX_AGE = "3600"

    def __init__(self) -> None:
        """Validate bindings against the native authorizer map and load handlers."""
        mapping = native_authorizer._PATH_MAPPING  # noqa: SLF001 — native route truth
        unknown = sorted(set(self._BINDINGS) - set(mapping))
        if unknown:
            raise SystemExit(f"control-plane bindings not mapped by the native authorizer: {unknown}")
        self._handlers: dict[str, tuple[set[str], Callable[..., dict]]] = {
            template: (methods, self._load_handler(kind)) for template, (methods, kind) in self._BINDINGS.items()
        }
        self._templates = sorted(self._handlers, key=lambda t: (-t.count("/"), t))
        _log.info("control_plane_routes_bound routes=%s", len(self._templates))

    @staticmethod
    def _load_handler(kind: str):
        # Native control-plane handlers, imported unmodified and lazy so the
        # disabled group keeps the ontology-only assembly unchanged.
        from coa_control_plane.grants import grants_handler
        from coa_control_plane.namespace import namespace_api_handler
        from coa_control_plane.roles import list_platform_roles_handler, namespace_roles_handler

        loaders = {
            "namespace": namespace_api_handler.handler,
            "platform_roles": list_platform_roles_handler.handler,
            "namespace_roles": namespace_roles_handler.handler,
            "grants": grants_handler.handler,
        }
        return loaders[kind]

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        """Match one RAW (percent-encoded) path against the bound templates."""
        wanted = path.split("/")
        for template in self._templates:
            parts = template.split("/")
            if len(parts) != len(wanted):
                continue
            params: dict[str, str] = {}
            found = True
            for part, seg in zip(parts, wanted, strict=False):
                if part.startswith("{") and part.endswith("}"):
                    if seg == "":
                        found = False
                        break
                    params[part[1:-1]] = seg
                elif part != seg:
                    found = False
                    break
            if found:
                return template, params
        return None

    def preflight_response(self, template: str) -> tuple[int, list[tuple[str, str]], bytes]:
        """Answer CORS preflights from the Smithy @cors MOCK integration.

        ``security: []``: 200 + CORS headers, no authorizer, no handler.
        """
        methods = sorted(self._handlers[template][0])
        headers = [
            ("Access-Control-Allow-Origin", os.environ["ALLOWED_ORIGIN"]),
            ("Access-Control-Allow-Headers", self._PREFLIGHT_HEADERS),
            # The native MOCK lists only the route's real methods (no OPTIONS).
            ("Access-Control-Allow-Methods", ",".join(methods)),
            ("Access-Control-Max-Age", self._PREFLIGHT_MAX_AGE),
        ]
        return 200, headers, b""

    def dispatch(
        self,
        method: str,
        raw_path: str,
        query: str,
        headers: dict[str, str],
        body: str,
        template: str,
        raw_params: dict[str, str],
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """Authorize one control-plane request and dispatch it to its handler."""
        allowed, handler = self._handlers[template]
        if method not in allowed:
            # Bound template, unbound method: the route is not open, so the
            # request never reaches the authorizer or the business handler.
            _log.info("no_route method=%s path=%s template=%s", method, raw_path, template)
            return 403, _json_headers(), json.dumps(_MISSING_TOKEN_BODY).encode()

        policy = native_authorizer.handler(
            build_authorizer_event(method, raw_path, headers, template, raw_params), None
        )
        effect = (policy.get("policyDocument", {}).get("Statement") or [{}])[0].get("Effect", "Deny")
        if effect != "Allow":
            principal = policy.get("principalId", "")
            _log.info("deny method=%s path=%s template=%s principal=%s", method, raw_path, template, principal)
            return 403, _json_headers(), json.dumps(_EXPLICIT_DENY_BODY).encode()

        # REST API v1 delivers DECODED pathParameters to proxy Lambdas; the
        # control-plane handlers use them verbatim (namespaceId/grantId).
        event = {
            "resource": template,
            "path": raw_path,
            "httpMethod": method,
            "headers": dict(headers),
            "queryStringParameters": {k: v for k, v in parse_qsl(query, keep_blank_values=True)},
            "pathParameters": {k: unquote(v) for k, v in raw_params.items()},
            "requestContext": {
                "authorizer": {"principalId": policy.get("principalId", ""), **policy.get("context", {})},
                "httpMethod": method,
                "path": raw_path,
                "requestId": str(uuid.uuid4()),
            },
            "body": body,
            "isBase64Encoded": False,
        }
        response = handler(event, None)
        status = int(response.get("statusCode", 500))
        out_headers = [
            (str(k), str(v)) for k, v in (response.get("headers") or {}).items() if k.lower() != "content-length"
        ]
        resp_body = str(response.get("body", "")).encode("utf-8")
        _log.info("control_plane method=%s path=%s template=%s status=%s", method, raw_path, template, status)
        return status, out_headers, resp_body


class NamespaceCompatServer:
    """Stateless private DataZone/SSM compat listener for namespace creation.

    vs-native-namespace-identity design Decision 2: the native NamespaceService
    calls four SDK operations (SMUSClient CreateProject / CreateProjectMembership
    / DeleteProject and boto3-ssm GetParameter). No existing component in this
    assembly speaks those protocols, so the gap is closed here — same process,
    a private loopback listener, zero persistence. Project ids are derived from
    the namespace UUID itself (the only value the native flow saves is stored
    back into the Namespaces record); the SSM value is the deployment-configured
    service identity reference. Membership/delete answers are minimal protocol
    confirmations, never grants of COA permissions.
    """

    _UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

    def __init__(self) -> None:
        """Bind the private loopback compat listener from the environment."""
        self._domain = os.environ["DATAZONE_DOMAIN_ID"]
        self._ssm_param_name = os.environ["PROJECT_ACCESS_ROLE_ARN_SSM"]
        self._role_arn = os.environ.get(
            "NNI_PROJECT_ACCESS_ROLE_ARN", "arn:aws:iam::000000000000:role/coa-local-project-access"
        )
        host = os.getenv("NNI_COMPAT_HOST", "127.0.0.1")
        port = int(os.getenv("NNI_COMPAT_PORT", "8338"))
        adapter = _CompatHandler
        self.httpd = _NamespaceHTTPServer((host, port), adapter)
        self.httpd.server_ref = self
        self.endpoint = f"http://{host}:{port}"
        _log.info("namespace_compat_listening endpoint=%s", self.endpoint)

    # -- operation handlers ------------------------------------------------

    def create_project(self, body: dict) -> dict:
        """CreateProject: derive the project record from the namespace UUID."""
        self._require_domain(body)
        name = body.get("name")
        if not isinstance(name, str) or not self._UUID_RE.fullmatch(name):
            raise _CompatError("ValidationException", "CreateProject name must be a namespace UUID")
        # Project id derived from the namespace UUID: stable, restorable, and
        # the single reference NamespaceService persists (dataZoneProjectId).
        return {"id": name, "name": name, "domainIdentifier": self._domain}

    def create_project_membership(self, body: dict) -> dict:
        """CreateProjectMembership: validate and confirm the membership call."""
        self._require_domain(body)
        project = body.get("projectIdentifier")
        if not isinstance(project, str) or not self._UUID_RE.fullmatch(project):
            raise _CompatError("ValidationException", "projectIdentifier must be a namespace UUID")
        user = body.get("member", {}).get("userIdentifier")
        if not isinstance(user, str) or not user:
            raise _CompatError("ValidationException", "member.userIdentifier is required")
        return {}

    def delete_project(self, body: dict) -> dict:
        """DeleteProject: validate and confirm; no COA permissions change."""
        self._require_domain(body)
        project = body.get("identifier")
        if not isinstance(project, str) or not self._UUID_RE.fullmatch(project):
            raise _CompatError("ValidationException", "identifier must be a namespace UUID")
        return {}

    def get_parameter(self, body: dict) -> dict:
        """GetParameter: answer the deployed service identity reference."""
        name = body.get("Name")
        if not isinstance(name, str) or not name:
            raise _CompatError("ValidationException", "Name is required")
        if name != self._ssm_param_name:
            raise _CompatError("ParameterNotFound", f"Parameter {name} not found")
        return {
            "Parameter": {
                "Name": name,
                "Type": "String",
                "Value": self._role_arn,
                "Version": 1,
                "ARN": f"arn:aws:ssm:us-east-1:000000000000:parameter{name.replace('/', '/path')}",
                "LastModifiedDate": 0,
            }
        }

    def _require_domain(self, body: dict) -> None:
        if body.get("domainIdentifier") != self._domain:
            raise _CompatError("ValidationException", f"unknown domainIdentifier {body.get('domainIdentifier')!r}")


class _CompatError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _NamespaceHTTPServer(ThreadingHTTPServer):
    server_ref: NamespaceCompatServer


class _CompatHandler(BaseHTTPRequestHandler):
    server: _NamespaceHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "coa-namespace-compat/1.0"

    # SSM GetParameter arrives as AWS JSON 1.1 (X-Amz-Target header).
    _OPERATIONS = {
        "AmazonSSM.GetParameter": "get_parameter",
    }

    # DataZone arrives as rest-json: method + URI template carry the routing
    # (service-2.json protocol "rest-json"); URI params merge into the payload.
    _REST_ROUTES = (
        ("POST", re.compile(r"^/v2/domains/([^/]+)/projects$"), "create_project", ("domainIdentifier",)),
        (
            "POST",
            re.compile(r"^/v2/domains/([^/]+)/projects/([^/]+)/createMembership$"),
            "create_project_membership",
            ("domainIdentifier", "projectIdentifier"),
        ),
        (
            "DELETE",
            re.compile(r"^/v2/domains/([^/]+)/projects/([^/]+)$"),
            "delete_project",
            ("domainIdentifier", "identifier"),
        ),
    )

    def do_POST(self) -> None:  # noqa: N802 — AWS JSON 1.1 POSTs to /, rest-json to its URIs
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        target = self.headers.get("X-Amz-Target", "")
        try:
            if target:
                operation = self._OPERATIONS.get(target)
                if operation is None:
                    raise _CompatError("UnknownOperationException", f"unsupported target {target}")
                result = getattr(self.server.server_ref, operation)(json.loads(raw or "{}"))
            else:
                operation, payload = self._route_rest("POST", self.path, raw)
                result = getattr(self.server.server_ref, operation)(payload)
            self._respond(200, json.dumps(result))
        except _CompatError as exc:
            self._respond(
                400,
                json.dumps({"__type": exc.code, "message": exc.message}),
                extra_type=exc.code,
            )
        except Exception:
            _log.exception("compat_error target=%s", target)
            self._respond(
                500,
                json.dumps({"__type": "InternalFailure", "message": "compat failure"}),
                extra_type="InternalFailure",
            )

    def do_DELETE(self) -> None:  # noqa: N802 — rest-json DeleteProject
        try:
            operation, payload = self._route_rest("DELETE", self.path, "")
            result = getattr(self.server.server_ref, operation)(payload)
            self._respond(200, json.dumps(result))
        except _CompatError as exc:
            self._respond(400, json.dumps({"__type": exc.code, "message": exc.message}), extra_type=exc.code)
        except Exception:
            _log.exception("compat_error path=%s", self.path)
            self._respond(
                500,
                json.dumps({"__type": "InternalFailure", "message": "compat failure"}),
                extra_type="InternalFailure",
            )

    def _route_rest(self, method: str, raw_path: str, raw: str) -> tuple[str, dict]:
        path = raw_path.split("?", 1)[0]
        body = json.loads(raw) if raw else {}
        for route_method, pattern, operation, uri_params in self._REST_ROUTES:
            if route_method != method:
                continue
            match = pattern.fullmatch(path)
            if match:
                payload = dict(body)
                for name, value in zip(uri_params, match.groups(), strict=False):
                    payload[name] = value
                return operation, payload
        raise _CompatError("UnknownOperationException", f"unsupported {method} {path}")

    def _respond(self, status: int, body: str, extra_type: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        if extra_type:
            self.send_header("x-amzn-ErrorType", extra_type)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        _log.debug("compat %s", format % args)


def build_authorizer_event(
    method: str, raw_path: str, headers: dict[str, str], template: str, raw_params: dict[str, str]
) -> dict:
    """Build the REQUEST authorizer event for one request.

    PathParameters arrive decoded (API Gateway hands the authorizer the
    resolved path values), headers lowercased.
    """
    return {
        "type": "REQUEST",
        "methodArn": f"{ARN_PREFIX}/{method}{raw_path}",
        "headers": dict(headers),
        "httpMethod": method,
        "resource": template,
        "pathParameters": {k: unquote(v) for k, v in raw_params.items()},
    }


class ApiGatewayEventAdapter:
    """HTTP -> native Lambda events -> native handlers -> HTTP."""

    def __init__(self, route_groups: list[RouteGroup] | None = None) -> None:
        """Build the ontology route table and register the optional route groups.

        ``route_groups`` are asked in order before the ontology map; each is
        structurally a ``RouteGroup`` (EP-1), so the adapter gains groups
        without new branches (design.md Decision 1).
        """
        # Native proxy routes are the entry's route table. Sorted by descending
        # segment count so a more specific template always wins a tie between
        # templates of the same length (e.g. ``/rules/dry-run`` vs ``/{ruleId}``).
        templates = set(native_proxy._PATH_MAP) | {_SYSTEM_HEALTH}
        self._templates = sorted(templates, key=lambda t: (-t.count("/"), t))
        self._mock_preflight = _load_mock_preflight()
        self._route_groups = list(route_groups or [])
        _log.info(
            "route_table_loaded routes=%s route_groups=%s preflight=%s",
            len(self._templates),
            [type(group).__name__ for group in self._route_groups],
            len(self._mock_preflight),
        )

    # -- routing -----------------------------------------------------------

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        """Match one RAW (still percent-encoded) path against the native templates.

        Returns ``(template, raw_params)`` or None. A raw segment that contains
        a literal ``/`` never matches, mirroring API Gateway routing: an
        unencoded slash in an IRI id is a different route, not a parameter.
        """
        wanted = path.split("/")
        for template in self._templates:
            parts = template.split("/")
            if len(parts) != len(wanted):
                continue
            params: dict[str, str] = {}
            found = True
            for part, seg in zip(parts, wanted, strict=False):
                if part.startswith("{") and part.endswith("}"):
                    if seg == "":
                        found = False
                        break
                    params[part[1:-1]] = seg
                elif part != seg:
                    found = False
                    break
            if found:
                return template, params
        return None

    # -- events ------------------------------------------------------------

    def build_authorizer_event(
        self, method: str, raw_path: str, headers: dict[str, str], template: str, raw_params: dict[str, str]
    ) -> dict:
        """Delegate to the module-level REQUEST authorizer event builder."""
        return build_authorizer_event(method, raw_path, headers, template, raw_params)

    def build_proxy_event(
        self,
        method: str,
        raw_path: str,
        query: str,
        headers: dict[str, str],
        body: str,
        template: str,
        raw_params: dict[str, str],
        auth_context: dict,
    ) -> dict:
        """Build the Lambda proxy event for one request."""
        # Lambda proxy event: pathParameters stay percent-encoded (the proxy's
        # _forward documents and depends on this), headers lowercased.
        params = {k: v for k, v in parse_qsl(query, keep_blank_values=True)}
        return {
            "resource": template,
            "path": raw_path,
            "httpMethod": method,
            "headers": dict(headers),
            "queryStringParameters": params,
            "pathParameters": dict(raw_params),
            "requestContext": {
                "authorizer": {"principalId": auth_context.get("principalId", ""), **auth_context.get("context", {})},
                "httpMethod": method,
                "path": raw_path,
                "requestId": str(uuid.uuid4()),
            },
            "body": body,
            "isBase64Encoded": False,
        }

    # -- dispatch ----------------------------------------------------------

    def handle(
        self, method: str, raw_path: str, query: str, headers: dict[str, str], body: str
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """One full HTTP -> authorize -> proxy -> HTTP round trip.

        Returns ``(status, response_headers, body_bytes)``. Never raises: any
        unexpected adapter failure becomes API Gateway's 500-shaped response,
        while native handler failures already arrive as Deny policies or proxy
        error responses.
        """
        if raw_path == _LOCAL_PING:
            return (
                200,
                [("Content-Type", "application/json")],
                json.dumps({"ok": True, "engineEndpoint": native_proxy.ENDPOINT}).encode(),
            )

        # Route groups (vs-native-namespace-identity control plane,
        # vs-jdbc-source-local sources), in registration order: their templates
        # never overlap the ontology map or each other.
        for group in self._route_groups:
            group_match = group.match(raw_path)
            if group_match is not None:
                template, raw_params = group_match
                if method == "OPTIONS" and "origin" in headers and "access-control-request-method" in headers:
                    return group.preflight_response(template)
                return group.dispatch(method, raw_path, query, headers, body, template, raw_params)

        matched = self.match(raw_path)
        if matched is None:
            _log.info("no_route method=%s path=%s", method, raw_path)
            return 403, _json_headers(), json.dumps(_MISSING_TOKEN_BODY).encode()
        template, raw_params = matched

        # Smithy @cors MOCK integration: like the native REST API, OPTIONS on a
        # @cors path is answered by the gateway itself (security: [] — no
        # authorizer, no handler). Allow-Origin reuses the proxy's own header
        # value so a preflight and its follow-up request always agree.
        if method == "OPTIONS" and template in self._mock_preflight:
            methods, allow_headers = self._mock_preflight[template]
            preflight_headers = [
                ("Access-Control-Allow-Origin", native_proxy._CORS_HEADERS["Access-Control-Allow-Origin"]),
                ("Access-Control-Allow-Methods", methods),
                ("Access-Control-Allow-Headers", allow_headers),
                ("Access-Control-Max-Age", _PREFLIGHT_MAX_AGE),
            ]
            return 200, preflight_headers, b""

        # 1) Native REQUEST authorizer (fails closed: every internal error is
        #    already a Deny policy from the handler itself).
        policy = native_authorizer.handler(
            self.build_authorizer_event(method, raw_path, headers, template, raw_params), None
        )
        effect = (policy.get("policyDocument", {}).get("Statement") or [{}])[0].get("Effect", "Deny")
        if effect != "Allow":
            principal = policy.get("principalId", "")
            _log.info("deny method=%s path=%s template=%s principal=%s", method, raw_path, template, principal)
            return 403, _json_headers(), json.dumps(_EXPLICIT_DENY_BODY).encode()

        # 2) Native Lambda proxy -> Engine -> Lambda proxy response.
        proxy_event = self.build_proxy_event(method, raw_path, query, headers, body, template, raw_params, policy)
        response = native_proxy.handler(proxy_event, None)
        status = int(response.get("statusCode", 500))
        out_headers = [
            (str(k), str(v)) for k, v in (response.get("headers") or {}).items() if k.lower() != "content-length"
        ]
        resp_body = str(response.get("body", "")).encode("utf-8")
        _log.info("forward method=%s path=%s template=%s status=%s", method, raw_path, template, status)
        return status, out_headers, resp_body


def _json_headers() -> list[tuple[str, str]]:
    headers = [("Content-Type", "application/json")]
    allowed_origin = os.environ.get("ALLOWED_ORIGIN")
    if allowed_origin:
        # Native DEFAULT_4XX/5XX gateway responses carry the deployment's
        # allowedOrigin, so a browser can read an authorizer deny's body.
        headers.append(("Access-Control-Allow-Origin", allowed_origin))
    return headers


class _ApiHTTPServer(ThreadingHTTPServer):
    adapter: ApiGatewayEventAdapter


class _Handler(BaseHTTPRequestHandler):
    server: _ApiHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "coa-ontology-local-entry/1.0"

    def _dispatch(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else ""
            headers = {k.lower(): v for k, v in self.headers.items()}
            split = urlsplit(self.path)
            status, out_headers, resp_body = self.server.adapter.handle(
                self.command.upper(), split.path, split.query, headers, body
            )
        except Exception:
            _log.exception("entry_error path=%s", self.path)
            status, out_headers, resp_body = (
                500,
                _json_headers(),
                json.dumps({"message": "Internal server error"}).encode(),
            )
        try:
            self.send_response(status)
            for key, value in out_headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if self.command.upper() != "HEAD":
                self.wfile.write(resp_body)
        except (BrokenPipeError, ConnectionResetError):
            # Client aborted before the receipt — the write-ambiguity case the
            # idempotency cases exercise; the proxy side has its own outcome.
            _log.warning("client_aborted path=%s status=%s", self.path, status)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _dispatch

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        _log.debug("http %s", format % args)


def bind_api(address, adapter):
    """Keep the adapter private to this listener."""
    server = _ApiHTTPServer(address, _Handler)
    server.adapter = adapter
    return server


def build_api(stack):
    """Build the generic listeners and register cleanup before serving."""
    """Validate required environment, bind optional groups, and serve the entry."""
    missing = [
        var
        for var in (
            "ONTOLOGY_ENGINE_ENDPOINT",
            "JWKS_ISSUER",
            "AWS_REGION",
            "RESOURCE_ROLE_MAPPINGS_TABLE_NAME",
            "ROLES_TABLE_NAME",
            "NAMESPACES_TABLE_NAME",
        )
        if not os.getenv(var)
    ]
    if missing:
        raise SystemExit(f"api_entry: missing required environment: {', '.join(missing)}")

    compat: NamespaceCompatServer | None = None
    route_groups: list[RouteGroup] = []
    if os.getenv("CONTROL_PLANE_ROUTES", "").lower() in {"1", "true", "yes"}:
        cp_missing = [
            var
            for var in (
                "ALLOWED_ORIGIN",
                "NAMESPACES_TABLE",
                "ROLES_TABLE",
                "RESOURCE_ROLE_MAPPINGS_TABLE",
                "DATAZONE_DOMAIN_ID",
                "PROJECT_ACCESS_ROLE_ARN_SSM",
            )
            if not os.getenv(var)
        ]
        if cp_missing:
            raise SystemExit(f"api_entry: control-plane routes require environment: {', '.join(cp_missing)}")
        route_groups.append(ControlPlaneRoutes())
        compat = NamespaceCompatServer()
        stack.callback(compat.httpd.server_close)

    if os.getenv("SOURCES_ROUTES", "").lower() in {"1", "true", "yes"}:
        sources_missing = [
            var
            for var in (
                "ALLOWED_ORIGIN",
                "SOURCES_TABLE",
                "SOURCE_SCAN_JOBS_TABLE",
                "NAMESPACES_TABLE",
                "IDEMPOTENCY_TABLE",
                "BUCKET_NAME",
            )
            if not os.getenv(var)
        ]
        if sources_missing:
            raise SystemExit(f"api_entry: sources routes require environment: {', '.join(sources_missing)}")
        if os.getenv("SDM_DISPATCH", "").lower() in {"1", "true", "yes"}:
            # vs-ontology-012 (4.1): the same sources templates dispatch through
            # the SDM routing wrapper. The import is the deploy-local SDM
            # connector package — the entry process must carry deploy/shared/sdm-connector
            # on its path, which the script sets alongside the flag.
            from sdm_connector.dispatch import SdmDispatchRoutes

            route_groups.append(SdmDispatchRoutes())
        else:
            route_groups.append(SourceRoutes())

    if os.getenv("ONTOLOGY_PREFIX_ROUTES", "").lower() in {"1", "true", "yes"}:
        from ontology_prefix_routes import OntologyPrefixRoutes

        prefix_missing = [
            var for var in ("ALLOWED_ORIGIN", "NAMESPACES_TABLE", "DYNAMODB_TABLE", "AWS_REGION") if not os.getenv(var)
        ]
        if prefix_missing:
            raise SystemExit(f"api_entry: ontology prefix routes require environment: {', '.join(prefix_missing)}")
        route_groups.append(OntologyPrefixRoutes())

    adapter = ApiGatewayEventAdapter(route_groups)
    server = bind_api((LISTEN_HOST, LISTEN_PORT), adapter)
    stack.callback(server.server_close)
    _log.info(
        "api_entry_listening host=%s port=%s engine=%s issuer=%s compat=%s",
        LISTEN_HOST,
        LISTEN_PORT,
        native_proxy.ENDPOINT,
        os.getenv("JWKS_ISSUER", ""),
        compat.endpoint if compat else "disabled",
    )
    return server, compat.httpd if compat else None


def main() -> None:
    """Serve the standalone API and its optional compatibility listener."""
    from contextlib import ExitStack

    with ExitStack() as stack:
        server, compat = build_api(stack)
        if compat:
            threading.Thread(target=compat.serve_forever, name="namespace-compat", daemon=True).start()
            stack.callback(compat.shutdown)
        server.serve_forever()


if __name__ == "__main__":
    main()
