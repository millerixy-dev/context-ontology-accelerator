# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""DataZone asset-compatible endpoint for vs-jdbc-source-local (design.md Decision 6, EP-6).

The native discovery write path (``metadata_writer.write_to_datazone``), the
native table listing / review / metadata-update routes, the re-scan merge
baseline reader and the namespace service all speak to SageMaker Unified
Catalog through a plain boto3 ``datazone`` client. This process answers the
subset of the rest-json protocol this assembly actually reaches, so the native
code runs unchanged with ``AWS_ENDPOINT_URL_DATAZONE`` pointed here:

    POST /v2/domains/{d}/assets                        CreateAsset
    POST /v2/domains/{d}/assets/{id}/revisions         CreateAssetRevision
    GET  /v2/domains/{d}/assets/{id}                   GetAsset      (formsOutput inline)
    DELETE /v2/domains/{d}/assets/{id}                 DeleteAsset
    POST /v2/domains/{d}/search                        Search        (domain+project-scoped, name match)
    POST /v2/domains/{d}/projects                      CreateProject (namespace flow)
    POST /v2/domains/{d}/projects/{p}/createMembership CreateProjectMembership
    DELETE /v2/domains/{d}/projects/{p}                DeleteProject

Assets persist in a dedicated ExtendDB table (PK = assetId) so review state
survives restarts. Asset reads (get/revise/delete/search) are domain-scoped
like real DataZone: a foreign ``domainIdentifier`` sees nothing. Project
semantics mirror the in-entry NNI compat listener
(project id derived from the namespace UUID), so ONE DataZone endpoint URL
serves both the control-plane namespace flow and the sources routes. SSM keeps
its own URL (``AWS_ENDPOINT_URL_SSM`` stays on the NNI listener).

Binds 127.0.0.1 only. Asset payloads carry technical metadata — no credentials —
and request bodies are never logged.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import uuid
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

LISTEN_HOST = os.getenv("DATAZONE_ENDPOINT_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("DATAZONE_ENDPOINT_PORT", "8340"))
DDB_ENDPOINT = os.getenv("AWS_ENDPOINT_URL_DYNAMODB", "http://127.0.0.1:18080")
ASSETS_TABLE = os.getenv("DATAZONE_ASSETS_TABLE", "vs-onto-engine-local-datazone-assets")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
DDB_KEY = os.getenv("VS_ONTO_ENGINE_LOCAL_DDB_KEY", "AKIAIOSFODNN7EXAMPLE")
DDB_SECRET = os.getenv("VS_ONTO_ENGINE_LOCAL_DDB_SECRET", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")

# DataZone caps Search at 50 per page; mirrors smus.py's client-side limit.
MAX_RESULTS_LIMIT = 50

logger = logging.getLogger("datazone_endpoint")

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# The rest-json routes the assembly reaches. Method, URI template, operation
# name, and the URI-captured members to merge into the payload (botocore puts
# URI-bound members in the request for rest-json, so handlers see one dict).
_ROUTES: tuple[tuple[str, re.Pattern[str], str, tuple[str, ...]], ...] = (
    ("POST", re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/assets$"), "create_asset", ()),
    (
        "POST",
        re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/assets/(?P<identifier>[^/]+)/revisions$"),
        "create_asset_revision",
        (),
    ),
    ("GET", re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/assets/(?P<identifier>[^/]+)$"), "get_asset", ()),
    (
        "DELETE",
        re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/assets/(?P<identifier>[^/]+)$"),
        "delete_asset",
        (),
    ),
    ("POST", re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/search$"), "search", ()),
    ("POST", re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/projects$"), "create_project", ()),
    (
        "POST",
        re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/projects/(?P<projectIdentifier>[^/]+)/createMembership$"),
        "create_project_membership",
        (),
    ),
    (
        "DELETE",
        re.compile(r"^/v2/domains/(?P<domainIdentifier>[^/]+)/projects/(?P<identifier>[^/]+)$"),
        "delete_project",
        (),
    ),
)


class EndpointError(Exception):
    """A protocol-shaped refusal (message goes back as a DataZone error)."""

    def __init__(self, code: str, message: str, status: int = 400):
        """Carry the botocore error code, message text and HTTP status."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class AssetStore:
    """Asset persistence on the assembly's ExtendDB (DynamoDB-compatible).

    One item per asset, ``PK = assetId``. ``forms`` is the verbatim formsInput
    list the native writer sent, returned verbatim as ``formsOutput`` — the
    native readers (``_scl_form_content`` / ``deserialize_form``) parse the
    ``content`` JSON strings themselves, so the endpoint never interprets them.
    A process-wide lock serializes DynamoDB access: the local workload is one
    scan at a time and a per-request client would cost more than the lock.
    """

    def __init__(self, endpoint: str | None, table_name: str) -> None:
        """Bind one DynamoDB resource; ``None`` keeps the ambient endpoint chain (tests/moto)."""
        self._config = Config(retries={"max_attempts": 2}, connect_timeout=5, read_timeout=30)
        self._endpoint = endpoint
        self._table_name = table_name
        self._resource = boto3.resource(
            "dynamodb",
            region_name=AWS_REGION,
            endpoint_url=endpoint,
            aws_access_key_id=DDB_KEY,
            aws_secret_access_key=DDB_SECRET,
            config=self._config,
        )
        self._table = self._resource.Table(table_name)
        self._lock = threading.Lock()

    def ensure_table(self) -> None:
        """Create the asset table when absent (idempotent) and wait until active."""
        try:
            self._table.meta.client.create_table(
                TableName=self._table_name,
                KeySchema=[{"AttributeName": "assetId", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "assetId", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            waiter = self._table.meta.client.get_waiter("table_exists")
            waiter.wait(TableName=self._table_name, WaiterConfig={"Delay": 0.5, "MaxAttempts": 40})
            logger.info("assets_table_ready table=%s", self._table_name)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceInUseException":
                raise
            logger.info("assets_table_exists table=%s", self._table_name)

    def create_asset(self, payload: dict) -> dict:
        """Create an asset; the id is a fresh UUID, the name is caller-supplied."""
        name = payload.get("name")
        if not isinstance(name, str) or not name:
            raise EndpointError("ValidationException", "CreateAsset requires a name")
        project = payload.get("owningProjectIdentifier")
        if not isinstance(project, str) or not project:
            raise EndpointError("ValidationException", "CreateAsset requires owningProjectIdentifier")
        asset_id = str(uuid.uuid4())
        item = {
            "assetId": asset_id,
            "domainId": payload.get("domainIdentifier", ""),
            "projectId": project,
            "name": name,
            "typeIdentifier": payload.get("typeIdentifier", ""),
            "description": payload.get("description", ""),
            "forms": list(payload.get("formsInput") or []),
            "revision": 1,
        }
        with self._lock:
            self._table.put_item(Item=item)
        return self._asset_output(item)

    def create_asset_revision(self, payload: dict) -> dict:
        """Publish a revision: same id, bumped revision number, replaced forms."""
        asset_id = payload.get("identifier")
        if not isinstance(asset_id, str) or not asset_id:
            raise EndpointError("ValidationException", "CreateAssetRevision requires identifier")
        with self._lock:
            existing = self._table.get_item(Key={"assetId": asset_id}).get("Item")
            if not existing:
                raise EndpointError("ResourceNotFoundException", f"Asset {asset_id} not found", status=404)
            self._require_domain(existing, payload, asset_id)
            updated = {
                "assetId": asset_id,
                "domainId": existing.get("domainId", payload.get("domainIdentifier", "")),
                "projectId": existing.get("projectId", ""),
                "name": payload.get("name") or existing.get("name", ""),
                "typeIdentifier": existing.get("typeIdentifier", ""),
                "description": payload.get("description", existing.get("description", "")),
                "forms": list(payload.get("formsInput") or existing.get("forms") or []),
                "revision": int(existing.get("revision", 1)) + 1,
            }
            self._table.put_item(Item=updated)
        return self._asset_output(updated)

    @staticmethod
    def _require_domain(existing: dict, payload: dict, asset_id: str) -> None:
        """DataZone is domain-scoped: another domain's asset id is simply not found."""
        domain = payload.get("domainIdentifier", "")
        if domain and existing.get("domainId", "") != domain:
            raise EndpointError("ResourceNotFoundException", f"Asset {asset_id} not found", status=404)

    def get_asset(self, payload: dict) -> dict:
        """Return the asset payload, ``formsOutput`` inline."""
        asset_id = payload.get("identifier")
        if not isinstance(asset_id, str) or not asset_id:
            raise EndpointError("ValidationException", "GetAsset requires identifier")
        with self._lock:
            item = self._table.get_item(Key={"assetId": asset_id}).get("Item")
        if not item:
            raise EndpointError("ResourceNotFoundException", f"Asset {asset_id} not found", status=404)
        self._require_domain(item, payload, asset_id)
        return self._asset_output(item)

    def delete_asset(self, payload: dict) -> dict:
        """Delete the asset; a missing id is a 404 ResourceNotFound."""
        asset_id = payload.get("identifier")
        if not isinstance(asset_id, str) or not asset_id:
            raise EndpointError("ValidationException", "DeleteAsset requires identifier")
        with self._lock:
            existing = self._table.get_item(Key={"assetId": asset_id}).get("Item")
            if not existing:
                raise EndpointError("ResourceNotFoundException", f"Asset {asset_id} not found", status=404)
            self._require_domain(existing, payload, asset_id)
            self._table.delete_item(Key={"assetId": asset_id})
        return {}

    def search(self, payload: dict) -> dict:
        """Domain+project-scoped substring match over asset names, offset-token pages."""
        domain = payload.get("domainIdentifier", "")
        project = payload.get("owningProjectIdentifier")
        if not isinstance(project, str) or not project:
            raise EndpointError("ValidationException", "Search requires owningProjectIdentifier")
        try:
            max_results = int(payload.get("maxResults", 50))
        except (TypeError, ValueError):
            raise EndpointError("ValidationException", "Search maxResults must be an integer") from None
        max_results = max(1, min(max_results, MAX_RESULTS_LIMIT))
        text = payload.get("searchText") or ""
        search_in = [entry.get("attribute") for entry in (payload.get("searchIn") or []) if isinstance(entry, dict)]
        include_forms = "FORMS" in (payload.get("additionalAttributes") or [])
        with self._lock:
            items: list[dict] = []
            scan_kwargs: dict = {"ConsistentRead": True}
            while True:
                response = self._table.scan(**scan_kwargs)
                items.extend(response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                scan_kwargs["ExclusiveStartKey"] = last_key
        matched = []
        for item in items:
            if domain and item.get("domainId", "") != domain:
                continue
            if item.get("projectId") != project:
                continue
            # The native callers match names (DS# prefix or exact-name lookups);
            # a substring match over the matched attributes covers both.
            haystacks = [str(item.get("name", ""))]
            if search_in and "name" not in search_in:
                haystacks = [str(item.get(attr, "")) for attr in search_in if attr != "name"]
            if text and not any(text in hay for hay in haystacks):
                continue
            matched.append(item)
        matched.sort(key=lambda item: str(item.get("name", "")))
        offset = _decode_token(payload.get("nextToken"))
        page = matched[offset : offset + max_results]
        out_items = []
        for item in page:
            asset_item = {
                "identifier": item["assetId"],
                "name": item.get("name", ""),
                "owningProjectId": item.get("projectId", project),
                "typeIdentifier": item.get("typeIdentifier", ""),
                "description": item.get("description", ""),
            }
            if include_forms:
                asset_item["additionalAttributes"] = {
                    "formsOutput": [self._form_output(form) for form in item.get("forms") or []]
                }
            out_items.append({"assetItem": asset_item})
        result: dict = {"items": out_items, "totalMatchCount": len(matched)}
        if offset + max_results < len(matched):
            result["nextToken"] = _encode_token(offset + max_results)
        return result

    @staticmethod
    def _asset_output(item: dict) -> dict:
        return {
            "id": item["assetId"],
            "name": item.get("name", ""),
            "typeIdentifier": item.get("typeIdentifier", ""),
            "description": item.get("description", ""),
            "owningProjectId": item.get("projectId", ""),
            "revision": str(item.get("revision", 1)),
            "formsOutput": [AssetStore._form_output(form) for form in item.get("forms") or []],
        }

    @staticmethod
    def _form_output(form: dict) -> dict:
        """Real DataZone emits forms with ``typeName``; the input's ``typeIdentifier`` renames."""
        out = {"formName": form.get("formName", ""), "content": form.get("content", "")}
        if form.get("typeIdentifier"):
            out["typeName"] = form["typeIdentifier"]
        return out


def _encode_token(offset: int) -> str:
    """Opaque offset cursor for Search pagination."""
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def _decode_token(token: str | None) -> int:
    """Decode a Search cursor; an unreadable one is a ValidationException."""
    if not token:
        return 0
    try:
        return max(0, int(base64.urlsafe_b64decode(token.encode()).decode()))
    except Exception:
        raise EndpointError("ValidationException", "Invalid nextToken") from None


class AssetProjectOps:
    """Namespace-flow project operations, mirroring the NNI compat listener.

    ``create_project`` derives the project id from the namespace UUID (the only
    value the native NamespaceService persists, as ``dataZoneProjectId``);
    membership/delete answers are minimal protocol confirmations, never grants.
    """

    @staticmethod
    def create_project(payload: dict) -> dict:
        """CreateProject: derive the project record from the namespace UUID."""
        domain = payload.get("domainIdentifier")
        name = payload.get("name")
        if not isinstance(name, str) or not _UUID_RE.fullmatch(name):
            raise EndpointError("ValidationException", "CreateProject name must be a namespace UUID")
        return {"id": name, "name": name, "domainIdentifier": domain}

    @staticmethod
    def create_project_membership(payload: dict) -> dict:
        """CreateProjectMembership: validate and confirm the membership call."""
        project = payload.get("projectIdentifier")
        if not isinstance(project, str) or not _UUID_RE.fullmatch(project):
            raise EndpointError("ValidationException", "CreateProjectMembership project must be a namespace UUID")
        member = payload.get("member")
        if not isinstance(member, dict) or not member.get("userIdentifier"):
            raise EndpointError("ValidationException", "member.userIdentifier is required")
        return {}

    @staticmethod
    def delete_project(payload: dict) -> dict:
        """DeleteProject: validate and confirm; no COA permissions change."""
        project = payload.get("identifier")
        if not isinstance(project, str) or not _UUID_RE.fullmatch(project):
            raise EndpointError("ValidationException", "DeleteProject identifier must be a namespace UUID")
        return {}


class Handler(BaseHTTPRequestHandler):
    """Serve the rest-json route table from ``self.server.store``; log nothing per-request."""

    protocol_version = "HTTP/1.1"
    server_version = "coa-datazone-assets/1.0"

    def do_GET(self) -> None:  # noqa: N802 — rest-json GETs (GetAsset)
        """Dispatch one rest-json GET."""
        self._dispatch("GET", self.path, "")

    def do_POST(self) -> None:  # noqa: N802 — rest-json POSTs
        """Dispatch one rest-json POST with its JSON body."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        self._dispatch("POST", self.path, raw)

    def do_DELETE(self) -> None:  # noqa: N802 — rest-json DELETEs (DeleteAsset / DeleteProject)
        """Dispatch one rest-json DELETE."""
        self._dispatch("DELETE", self.path, "")

    def _dispatch(self, method: str, raw_path: str, raw: str) -> None:
        """Route, run the operation, answer rest-json success or a shaped error."""
        path = raw_path.split("?", 1)[0]
        try:
            payload = json.loads(raw) if raw else {}
            if not isinstance(payload, dict):
                raise EndpointError("ValidationException", "request body must be a JSON object")
            operation, uri_params = self._route(method, path)
            payload.update(uri_params)
            store = self.server.store  # type: ignore[attr-defined]
            handler = getattr(store, operation, None) or getattr(AssetProjectOps, operation)
            result = handler(payload)
            self._respond(200, json.dumps(result))
        except EndpointError as exc:
            self._respond(exc.status, json.dumps({"__type": exc.code, "message": exc.message}), exc.code)
        except Exception:
            logger.exception("endpoint_error method=%s path=%s", method, path)
            self._respond(
                500,
                json.dumps({"__type": "InternalFailure", "message": "endpoint failure"}),
                "InternalFailure",
            )

    def _route(self, method: str, path: str) -> tuple[str, dict]:
        """Match one route table entry; unknown paths raise UnknownOperation."""
        for route_method, pattern, operation, _ in _ROUTES:
            if route_method != method:
                continue
            match = pattern.fullmatch(path)
            if match:
                return operation, {k: v for k, v in match.groupdict().items()}
        raise EndpointError("UnknownOperationException", f"unsupported {method} {path}")

    def _respond(self, status: int, body: str, error_type: str | None = None) -> None:
        """Write one JSON response, tagging botocore errors via x-amzn-ErrorType."""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if error_type:
            self.send_header("x-amzn-ErrorType", error_type)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        """Emit the base class access line through this module's logger."""
        logger.info("datazone_endpoint %s", format % args)


def self_check(store: AssetStore) -> None:
    """One-shot wire self-check: create, search, read, revise, delete an asset.

    Fails loudly at startup when ExtendDB is unreachable or a response shape
    drifts, matching the assembly's readiness behavior.
    """
    project = str(uuid.UUID(int=0))
    probe = "DS#selfcheck-probe:selfcheck.table"
    created = store.create_asset(
        {
            "domainIdentifier": "selfcheck-domain",
            "owningProjectIdentifier": project,
            "name": probe,
            "typeIdentifier": "selfcheck",
            "formsInput": [{"formName": "selfcheck", "content": "{}", "typeIdentifier": "selfcheck"}],
        }
    )
    asset_id = created["id"]
    try:
        found = store.search({"owningProjectIdentifier": project, "searchText": "selfcheck-probe", "maxResults": 10})
        if not any(item["assetItem"]["identifier"] == asset_id for item in found["items"]):
            raise RuntimeError("self-check search did not return the probe asset")
        detail = store.get_asset({"identifier": asset_id})
        if not detail.get("formsOutput"):
            raise RuntimeError("self-check get_asset returned no formsOutput")
        store.create_asset_revision({"identifier": asset_id, "name": probe, "description": "revised"})
        store.delete_asset({"identifier": asset_id})
    except Exception:
        try:
            store.delete_asset({"identifier": asset_id})
        except Exception:
            logger.exception("self_check_cleanup_failed asset=%s", asset_id)
        raise
    logger.info("self_check_ok")


def build_assets() -> ThreadingHTTPServer:
    """Ensure the table, run the wire self-check, serve forever."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(message)s")
    store = AssetStore(DDB_ENDPOINT, ASSETS_TABLE)
    store.ensure_table()
    self_check(store)
    httpd = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    httpd.store = store  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    logger.info("datazone_assets_listening endpoint=http://%s:%d table=%s", LISTEN_HOST, LISTEN_PORT, ASSETS_TABLE)
    return httpd


def main() -> None:
    """Serve the standalone asset endpoint."""
    with build_assets() as httpd, suppress(KeyboardInterrupt):
        httpd.serve_forever()


if __name__ == "__main__":
    main()
