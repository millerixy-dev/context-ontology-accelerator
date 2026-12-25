# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Namespace ontology-prefix routes for vs-console-induce-prefix-reuse.

An optional entry route group (the EP-1 ``RouteGroup`` protocol, closable like
``ControlPlaneRoutes``/``SourceRoutes``) serving three paths from one shared
binding store ([ontology_prefix_binding.py](ontology_prefix_binding.py)):

* ``GET /namespaces/{namespaceId}/ontology-prefix`` — management read for the
  namespace settings page; the native authorizer maps it to ``viewNamespace``
  on the namespace, so a domain-scoped principal reads its own space.
* ``PUT /namespaces/{namespaceId}/ontology-prefix`` — the explicit confirm.
  The authorizer maps it to ``manageNamespace`` on the namespace; on top of
  that the handler enforces the platform-level rule namespace creation uses:
  a ``platform-admin`` global role AND an unrestricted token (a token whose
  namespace claim narrows domains is rejected before any business read).
* ``GET /namespaces/{namespaceId}/induce/ontology-prefix`` — the read every
  Induce dialog uses; mapped to ``manageOntology`` like the native induce
  routes, so a user who may induce can read the prefix without namespace
  management or detail rights.

The three (template, method) pairs are injected into the native authorizer's
``_PATH_MAPPING`` at startup — the mappings reuse existing Cedar actions on
existing resource types, so no Cedar schema or seed policy changes. Startup
fails when the required storage bindings (namespaces table for the binding
store, engine table for the pre-confirm checks) are missing, never degrades.
Flag-off assemblies never import this module.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import Callable
from urllib.parse import parse_qsl, unquote

from coa_control_plane.authorization import handler as native_authorizer

_log = logging.getLogger("ontology_prefix_routes")

# The authorizer context joins the principal's global roles with commas
# (authorization/handler.py auth_context). The confirm rule mirrors namespace
# creation: only a platform-wide administrator may confirm.
_PLATFORM_ADMIN_ROLE = "platform-admin"

# The local namespace-restriction claim aliases (VS-AUTH-02 contract; kept in
# sync with coa_mcp.local_auth.oidc_token NAMESPACE_ALIASES). Missing or empty
# means unrestricted; any non-empty list narrows — even for platform admins.
_NAMESPACE_CLAIM_ALIASES = ("namespaces", "custom:namespaces", "scl_namespaces")

_AUTHORIZER_MAPPINGS: dict[str, dict[str, tuple[str, str]]] = {
    "/namespaces/{namespaceId}/ontology-prefix": {
        "GET": ("viewNamespace", "Namespace"),
        "PUT": ("manageNamespace", "Namespace"),
    },
    "/namespaces/{namespaceId}/induce/ontology-prefix": {
        "GET": ("manageOntology", "Ontology"),
    },
}

# The exact Allow-Headers string the control-plane group's Smithy @cors MOCK
# integration serves; the settings page and Induce dialog call with plain
# fetch (Authorization + JSON content type), which this list covers.
_PREFLIGHT_HEADERS = (
    "Amz-Sdk-Invocation-Id,Amz-Sdk-Request,Authorization,Content-Length,"
    "Content-Type,x-amz-content-sha256,X-Amz-User-Agent,X-Amzn-Trace-Id"
)
_PREFLIGHT_MAX_AGE = "3600"

_MANAGEMENT_TEMPLATE = "/namespaces/{namespaceId}/ontology-prefix"
_INDUCER_TEMPLATE = "/namespaces/{namespaceId}/induce/ontology-prefix"

# Same bodies the entry reproduces from API Gateway for its other groups.
_MISSING_TOKEN_BODY = {"message": "Missing Authentication Token"}
_EXPLICIT_DENY_BODY = {"message": "User is not authorized to access this resource with an explicit deny"}


def _arn_prefix() -> str:
    return os.getenv("API_ENTRY_ARN_PREFIX", "arn:aws:execute-api:us-east-1:000000000000:coa-ontology-local/prod")


def _build_authorizer_event(
    method: str, raw_path: str, headers: dict[str, str], template: str, raw_params: dict[str, str]
) -> dict:
    """The REQUEST authorizer event, same shape the entry builds for its groups.

    PathParameters arrive decoded (API Gateway hands the authorizer the
    resolved values), headers lowercased.
    """
    return {
        "type": "REQUEST",
        "methodArn": f"{_arn_prefix()}/{method}{raw_path}",
        "headers": dict(headers),
        "httpMethod": method,
        "resource": template,
        "pathParameters": {k: unquote(v) for k, v in raw_params.items()},
    }


def _token_is_restricted(headers: dict[str, str]) -> bool:
    """True when the Bearer token narrows the caller to explicit namespaces.

    The entry's authorizer has already verified the JWT's signature and
    registered claims moments earlier in this same request; the payload is
    decoded here only to read the local restriction claim, never to grant
    anything. Unreadable or malformed payloads fail closed as restricted.
    """
    auth = headers.get("authorization") or ""
    parts = auth.split(".")
    if len(parts) < 2 or not auth:
        return True
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except Exception:
        return True
    if not isinstance(claims, dict):
        return True
    for alias in _NAMESPACE_CLAIM_ALIASES:
        value = claims.get(alias)
        if value is None:
            continue
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            if value:
                return True
        else:
            return True
    return False


def _json_headers() -> list[tuple[str, str]]:
    headers = [("Content-Type", "application/json")]
    allowed_origin = os.environ.get("ALLOWED_ORIGIN")
    if allowed_origin:
        headers.append(("Access-Control-Allow-Origin", allowed_origin))
    return headers


def _response(status: int, body: dict) -> tuple[int, list[tuple[str, str]], bytes]:
    return status, _json_headers(), json.dumps(body).encode("utf-8")


class OntologyPrefixRoutes:
    """The prefix route group: one binding store behind three authorized paths."""

    def __init__(self) -> None:
        """Inject the authorizer mappings, validate storage env, load the store."""
        mapping = native_authorizer._PATH_MAPPING  # noqa: SLF001 — native route truth
        for path, methods in _AUTHORIZER_MAPPINGS.items():
            existing = mapping.get(path)
            if existing is None:
                mapping[path] = dict(methods)
            elif existing != methods:
                raise SystemExit(f"prefix routes: authorizer mapping drift for {path}: {existing}")
        missing = [
            var for var in ("NAMESPACES_TABLE", "DYNAMODB_TABLE", "AWS_REGION", "ALLOWED_ORIGIN") if not os.getenv(var)
        ]
        if missing:
            raise SystemExit(f"ontology prefix routes require environment: {', '.join(missing)}")
        self._handlers: dict[str, tuple[frozenset[str], Callable[[str, dict], tuple[int, dict]]]] = {
            _MANAGEMENT_TEMPLATE: (frozenset({"GET", "PUT"}), self._management_route),
            _INDUCER_TEMPLATE: (frozenset({"GET"}), self._inducer_route),
        }
        self._templates = sorted(self._handlers)
        _log.info(
            "ontology_prefix_routes_bound routes=%s namespaces_table=%s engine_table=%s",
            len(self._templates),
            os.environ["NAMESPACES_TABLE"],
            os.environ["DYNAMODB_TABLE"],
        )

    # -- RouteGroup protocol ---------------------------------------------------

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        """Match one RAW (percent-encoded) path against the prefix templates."""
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
        """Answer CORS preflights for the claimed templates (plain fetch clients)."""
        methods = sorted(self._handlers[template][0])
        headers = [
            ("Access-Control-Allow-Origin", os.environ["ALLOWED_ORIGIN"]),
            ("Access-Control-Allow-Headers", _PREFLIGHT_HEADERS),
            ("Access-Control-Allow-Methods", ",".join(methods)),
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
        """Authorize one prefix request and run its in-process handler."""
        allowed, handler = self._handlers[template]
        if method not in allowed:
            _log.info("no_route method=%s path=%s template=%s", method, raw_path, template)
            return _response(403, _MISSING_TOKEN_BODY)

        policy = native_authorizer.handler(
            _build_authorizer_event(method, raw_path, headers, template, raw_params), None
        )
        effect = (policy.get("policyDocument", {}).get("Statement") or [{}])[0].get("Effect", "Deny")
        if effect != "Allow":
            principal = policy.get("principalId", "")
            _log.info("deny method=%s path=%s template=%s principal=%s", method, raw_path, template, principal)
            return _response(403, _EXPLICIT_DENY_BODY)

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
            },
            "body": body,
        }
        status, resp = handler(method, event)
        _log.info("ontology_prefix method=%s path=%s template=%s status=%s", method, raw_path, template, status)
        return status, _json_headers(), json.dumps(resp).encode("utf-8")

    # -- in-process handlers -----------------------------------------------------

    def _management_route(self, method: str, event: dict) -> tuple[int, dict]:
        namespace_id = unquote(event["pathParameters"].get("namespaceId", ""))
        auth_context = event["requestContext"]["authorizer"]
        if method == "GET":
            # The authorizer already decided viewNamespace for this namespace.
            return _read_binding_response(namespace_id)

        # PUT — the confirm. Beyond the authorizer's manageNamespace verdict
        # the confirm rule mirrors namespace creation: a platform-admin global
        # role and an unrestricted token, both checked BEFORE any business
        # read or write (spec: 撤权重试重新判权,拒绝时不披露已保存值).
        roles = {role.strip() for role in str(auth_context.get("globalRoles", "")).split(",") if role.strip()}
        if _PLATFORM_ADMIN_ROLE not in roles:
            return 403, {"message": "Access denied for this namespace."}
        if _token_is_restricted(event["headers"]):
            return 403, {"message": "Access denied for this namespace."}

        try:
            payload = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError:
            return 400, {"message": "Invalid JSON body."}
        if not isinstance(payload, dict):
            return 400, {"message": "Invalid JSON body."}
        raw_prefix = payload.get("ontologyUriPrefix", payload.get("ontology_uri_prefix"))
        subject = str(auth_context.get("userId") or auth_context.get("principalId") or "")
        from ontology_prefix_binding import (
            BindingUnavailable,
            NamespaceMissing,
            PrefixConflict,
            _namespaces_table,
            normalize_ontology_uri_prefix,
            resolve_confirmation,
        )

        try:
            prefix = normalize_ontology_uri_prefix(raw_prefix)
        except ValueError as exc:
            return 400, {"message": str(exc)}
        try:
            _outcome, binding = resolve_confirmation(_namespaces_table(), namespace_id, prefix, subject)
        except NamespaceMissing:
            return 404, {"message": f"Namespace '{namespace_id}' not found."}
        except PrefixConflict as exc:
            return 409, {"message": exc.message, "reason": exc.reason}
        except BindingUnavailable:
            return 503, {"message": "The prefix binding store is not readable right now."}
        _log.info("prefix_confirmed namespace=%s subject=%s prefix=%s", namespace_id, subject, prefix)
        return 200, _binding_view(binding)

    def _inducer_route(self, _method: str, event: dict) -> tuple[int, dict]:
        namespace_id = unquote(event["pathParameters"].get("namespaceId", ""))
        return _read_binding_response(namespace_id)


def _read_binding_response(namespace_id: str) -> tuple[int, dict]:
    from ontology_prefix_binding import BindingUnavailable, _namespaces_table, read_binding

    try:
        binding = read_binding(_namespaces_table(), namespace_id)
    except BindingUnavailable as exc:
        _log.warning("prefix_read_failed namespace=%s error=%s", namespace_id, exc)
        return 503, {"message": "The prefix binding store is not readable right now."}
    return 200, _binding_view(binding)


def _binding_view(binding: dict[str, str] | None) -> dict:
    """The wire shape both the settings page and the Induce dialog read."""
    if not binding:
        return {"status": "unconfigured"}
    return {
        "status": "confirmed",
        "ontologyUriPrefix": binding.get("prefix", ""),
        "confirmedBy": binding.get("confirmedBy", ""),
        "confirmedAt": binding.get("confirmedAt", ""),
    }
