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
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

# The native handlers import heavy packages (FastAPI, boto3, cedarpy). Import
# failure here is a startup failure — the assembly blocks readiness by design.
from coa_control_plane.authorization import handler as native_authorizer
from coa_ontology import api_proxy_handler as native_proxy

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


class ApiGatewayEventAdapter:
    """HTTP -> native Lambda events -> native handlers -> HTTP."""

    def __init__(self) -> None:
        """Build the ontology route table from the native proxy map."""
        # Native proxy routes are the entry's route table. Sorted by descending
        # segment count so a more specific template always wins a tie between
        # templates of the same length (e.g. ``/rules/dry-run`` vs ``/{ruleId}``).
        templates = set(native_proxy._PATH_MAP) | {_SYSTEM_HEALTH}
        self._templates = sorted(templates, key=lambda t: (-t.count("/"), t))
        _log.info("route_table_loaded routes=%s", len(self._templates))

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
        """Build the Lambda proxy event for one request.

        Lambda proxy event: pathParameters stay percent-encoded (the proxy's
        _forward documents and depends on this), headers lowercased.
        """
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

        matched = self.match(raw_path)
        if matched is None:
            _log.info("no_route method=%s path=%s", method, raw_path)
            return 403, _json_headers(), json.dumps(_MISSING_TOKEN_BODY).encode()
        template, raw_params = matched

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
    return [("Content-Type", "application/json")]


class _Handler(BaseHTTPRequestHandler):
    adapter: ApiGatewayEventAdapter
    protocol_version = "HTTP/1.1"
    server_version = "coa-ontology-local-entry/1.0"

    def _dispatch(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else ""
            headers = {k.lower(): v for k, v in self.headers.items()}
            split = urlsplit(self.path)
            status, out_headers, resp_body = self.adapter.handle(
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


def main() -> None:
    """Validate required environment and serve the ontology entry."""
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
    adapter = ApiGatewayEventAdapter()
    _Handler.adapter = adapter
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), _Handler)
    _log.info(
        "api_entry_listening host=%s port=%s engine=%s issuer=%s",
        LISTEN_HOST,
        LISTEN_PORT,
        native_proxy.ENDPOINT,
        os.getenv("JWKS_ISSUER", ""),
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
