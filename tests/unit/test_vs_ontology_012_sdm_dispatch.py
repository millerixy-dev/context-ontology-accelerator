# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the VS-ONTOLOGY-012 console-side SDM dispatch (task 4.1).

Pinned behaviors: the routing decision (create bodies carrying
``customConnectorConfiguration`` forward; per-source operations forward
exactly when the stored row is CUSTOM_CONNECTOR; the namespace list stays
native and never reads a row), the relay contract (Authorization relayed,
hop-by-hop headers dropped, the entry's own 4xx/5xx relayed as its response),
the 502-no-native-fallback invariant when the dedicated entry is unreachable,
and the ``SdmDispatchRoutes`` binding over the private ``_load_handler`` seam.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_ENTRY_SCRIPT = _DEPLOY_DIR / "api_entry.py"

if not _ENTRY_SCRIPT.exists() or not (_SDM_DIR / "sdm_connector").exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ or deploy/shared/sdm-connector/ is absent from this checkout",
        allow_module_level=True,
    )

os.environ.setdefault("ONTOLOGY_ENGINE_ENDPOINT", "http://127.0.0.1:8336")
os.environ.setdefault("JWKS_ISSUER", "http://127.0.0.1:8081/realms/coa-local-test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:5173")
os.environ.setdefault("SOURCES_TABLE", "vs-onto-012-dispatch-sources")
os.environ.setdefault("SOURCE_SCAN_JOBS_TABLE", "vs-onto-012-dispatch-scan-jobs")
os.environ.setdefault("NAMESPACES_TABLE", "vs-onto-012-dispatch-namespaces")
os.environ.setdefault("IDEMPOTENCY_TABLE", "vs-onto-012-dispatch-idempotency")
os.environ.setdefault("BUCKET_NAME", "vs-onto-012-dispatch-bucket")
for _path in (str(_DEPLOY_DIR), str(_SDM_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_entry = _load("api_entry", _ENTRY_SCRIPT)
from sdm_connector import dispatch as dispatch_mod  # noqa: E402 — deploy-local module, path set above
from sdm_connector.dispatch import ConnectorRowReader, EntryUnreachableError, SdmDispatch  # noqa: E402

CREATE_TEMPLATE = "/namespaces/{namespaceId}/sources"
SCAN_TEMPLATE = "/namespaces/{namespaceId}/sources/{sourceId}/scan"
LIST_TEMPLATE = "/namespaces/{namespaceId}/sources"
NS = "33333333-3333-4333-8333-333333333333"
SRC = "66666666-6666-4666-8666-666666666666"
ENTRY_URL = "http://127.0.0.1:8345"


def _event(template: str, method: str, params: dict[str, str] | None = None, body: str | None = None) -> dict[str, Any]:
    return {
        "resource": template,
        "path": template.replace("{namespaceId}", NS).replace("{sourceId}", SRC),
        "httpMethod": method,
        "headers": {"authorization": "Bearer relay-me", "host": "127.0.0.1:8337", "content-length": "41"},
        "queryStringParameters": {"limit": "10"},
        "pathParameters": params or {},
        "requestContext": {"authorizer": {"principalId": "steward"}},
        "body": body,
        "isBase64Encoded": False,
    }


class _Rows(ConnectorRowReader):
    """Row-reader stand-in recording whether it was consulted at all."""

    def __init__(self, verdict: bool) -> None:
        super().__init__("")
        self.verdict = verdict
        self.asked: list[tuple[str, str]] = []

    def is_custom_connector(self, namespace_id: str, source_id: str) -> bool:
        self.asked.append((namespace_id, source_id))
        return self.verdict


class _Native:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        self.calls.append(event)
        return {
            "statusCode": 200,
            "headers": {"content-type": "application/json"},
            "body": json.dumps({"native": True}),
        }


_CANNED = {"statusCode": 201, "headers": {"content-type": "application/json"}, "body": '{"forwarded": true}'}


def _patch_forward(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[dict[str, Any]],
    result: dict[str, Any] | None,
    error: Exception | None = None,
):
    def fake(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if error is not None:
            raise error
        assert result is not None
        return result

    monkeypatch.setattr(dispatch_mod, "forward_request", fake)


def test_create_with_custom_connector_configuration_forwards(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps(
        {"name": "sdm-gz", "databaseSource": {"customConnectorConfiguration": {"connectorFunctionArn": "arn"}}}
    )
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    response = wrapper.handle(_event(CREATE_TEMPLATE, "POST", {"namespaceId": NS}, body), None)

    assert response == _CANNED
    assert native.calls == []
    assert rows.asked == []
    forwarded = calls[0]
    assert forwarded["entry"] == ENTRY_URL
    assert forwarded["method"] == "POST"
    assert forwarded["raw_path"] == f"/namespaces/{NS}/sources"
    assert forwarded["query"] == "limit=10"
    assert forwarded["headers"]["authorization"] == "Bearer relay-me"
    assert forwarded["body"] == body


def test_wrapper_answers_the_lambda_proxy_call_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """api_entry._dispatch_authorized invokes handlers as callables — the
    wrapper must dispatch through ``wrapper(event, context)``, not only
    through the explicit ``handle`` method."""
    body = json.dumps(
        {"name": "sdm-gz", "databaseSource": {"customConnectorConfiguration": {"connectorFunctionArn": "arn"}}}
    )
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    assert wrapper(_event(CREATE_TEMPLATE, "POST", {"namespaceId": NS}, body), None) == _CANNED
    assert native.calls == []


def test_guard_wrapper_answers_the_lambda_proxy_call_contract() -> None:
    """The dedicated entry's guard rides the same dispatch: ``handler(event,
    context)`` must reach the guard, not raise ``TypeError``. An unresolvable
    ARN keeps the guard's own refusal, proving the callable path runs guard
    logic before the native handler."""
    from sdm_connector.guard import BindingGuard
    from sdm_connector.registry import RegistryRefusal

    class _RefusingRegistry:
        def resolve(self, *_args: Any) -> None:
            raise RegistryRefusal("connector-not-registered", "stub refusal")

    native = _Native()
    calls: list[dict[str, Any]] = []
    guard = BindingGuard(_RefusingRegistry(), native)
    body = json.dumps(
        {"name": "sdm", "sourceType": "DATABASE", "databaseSource": {"customConnectorConfiguration": {"a": 1}}}
    )

    response = guard(_event(CREATE_TEMPLATE, "POST", {"namespaceId": NS}, body), None)

    assert response["statusCode"] == 403
    assert native.calls == []
    assert calls == []


def test_create_with_glue_configuration_stays_native(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"name": "orders", "databaseSource": {"glueConfiguration": {"glueDatabaseName": "orders"}}})
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    response = wrapper.handle(_event(CREATE_TEMPLATE, "POST", {"namespaceId": NS}, body), None)

    assert response["body"] == json.dumps({"native": True})
    assert native.calls != []
    assert calls == []


def test_create_without_database_source_stays_native(monkeypatch: pytest.MonkeyPatch) -> None:
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    wrapper.handle(_event(CREATE_TEMPLATE, "POST", {"namespaceId": NS}, '{"name": "plain"}'), None)

    assert native.calls != []
    assert calls == []


def test_per_source_custom_connector_row_forwards(monkeypatch: pytest.MonkeyPatch) -> None:
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    wrapper.handle(_event(SCAN_TEMPLATE, "GET", {"namespaceId": NS, "sourceId": SRC}), None)

    assert native.calls == []
    assert rows.asked == [(NS, SRC)]
    assert calls[0]["raw_path"] == f"/namespaces/{NS}/sources/{SRC}/scan"


def test_per_source_glue_row_stays_native(monkeypatch: pytest.MonkeyPatch) -> None:
    native, rows = _Native(), _Rows(False)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    wrapper.handle(_event(SCAN_TEMPLATE, "GET", {"namespaceId": NS, "sourceId": SRC}), None)

    assert native.calls != []
    assert calls == []


def test_list_stays_native_without_reading_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, _CANNED)

    wrapper.handle(_event(LIST_TEMPLATE, "GET", {"namespaceId": NS}), None)

    assert native.calls != []
    assert calls == []
    assert rows.asked == []


def test_unreachable_entry_answers_502_without_native_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    native, rows = _Native(), _Rows(True)
    calls: list[dict[str, Any]] = []
    wrapper = SdmDispatch(ENTRY_URL, native, rows)
    _patch_forward(monkeypatch, calls, None, error=EntryUnreachableError("connection refused"))

    response = wrapper.handle(_event(SCAN_TEMPLATE, "GET", {"namespaceId": NS, "sourceId": SRC}), None)

    assert response["statusCode"] == 502
    assert "error" in json.loads(response["body"])
    assert native.calls == []


class _EchoHandler(BaseHTTPRequestHandler):
    """Answers every request with the method, relayed auth header and path."""

    def _respond(self) -> None:
        payload = json.dumps({"method": self.command, "auth": self.headers.get("Authorization"), "path": self.path})
        self.send_response(200 if "refuse" not in self.path else 403)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())

    do_GET = _respond
    do_POST = _respond
    do_PUT = _respond

    def log_message(self, *_args: Any) -> None:
        pass


def _echo_server() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_forward_request_relays_loopback_response_and_auth() -> None:
    server, base = _echo_server()
    try:
        response = dispatch_mod.forward_request(
            entry=base,
            method="GET",
            raw_path=f"/namespaces/{NS}/sources/{SRC}/scan",
            query="limit=10",
            headers={"authorization": "Bearer relay-me", "host": base, "content-length": "0"},
            body="",
            timeout=5,
        )
    finally:
        server.shutdown()
    assert response["statusCode"] == 200
    echoed = json.loads(response["body"])
    assert echoed["auth"] == "Bearer relay-me"
    assert echoed["path"] == f"/namespaces/{NS}/sources/{SRC}/scan?limit=10"


def test_forward_request_relays_the_entrys_own_4xx() -> None:
    server, base = _echo_server()
    try:
        response = dispatch_mod.forward_request(
            entry=base,
            method="GET",
            raw_path="/refuse",
            query="",
            headers={"authorization": "Bearer relay-me"},
            body="",
            timeout=5,
        )
    finally:
        server.shutdown()
    assert response["statusCode"] == 403


def test_forward_request_raises_on_unreachable_entry() -> None:
    server, base = _echo_server()
    port = server.server_address[1]
    server.shutdown()
    server.server_close()
    with pytest.raises(EntryUnreachableError):
        dispatch_mod.forward_request(
            entry=base,
            method="GET",
            raw_path="/namespaces/n/sources",
            query="",
            headers={},
            body="",
            timeout=2,
        )
    assert port  # the closed loopback port is what made the relay fail


def _moto_table(resource: Any, name: str) -> None:
    resource.create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def test_row_reader_reports_custom_connector_rows() -> None:
    with mock_aws():
        import boto3

        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table_name = "vs-onto-012-row-reader"
        _moto_table(resource, table_name)
        table = resource.Table(table_name)
        table.put_item(
            Item={"PK": f"NS#{NS}", "SK": f"SRC#{SRC}", "sourceId": SRC, "sourceSubType": "CUSTOM_CONNECTOR"}
        )
        glue_id = "11111111-1111-4111-8111-111111111111"
        table.put_item(
            Item={"PK": f"NS#{NS}", "SK": f"SRC#{glue_id}", "sourceId": glue_id, "sourceSubType": "GLUE_DATABASE"}
        )

        reader = ConnectorRowReader(table_name)
        assert reader.is_custom_connector(NS, SRC) is True
        assert reader.is_custom_connector(NS, glue_id) is False
        assert reader.is_custom_connector(NS, "00000000-0000-4000-8000-000000000000") is False


def test_routes_bind_every_template_with_the_dispatch_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDM_DISPATCH_ENTRY", ENTRY_URL)
    routes = dispatch_mod.SdmDispatchRoutes()
    from coa_sources.api import sources_handler

    unwrapped = [t for t, (_m, h) in routes._handlers.items() if not isinstance(h, SdmDispatch)]
    assert unwrapped == []
    for _m, handler in routes._handlers.values():
        assert cast("SdmDispatch", handler)._native is sources_handler.handler


def test_routes_refuse_to_start_without_the_entry_url() -> None:
    saved = os.environ.pop("SDM_DISPATCH_ENTRY", None)
    try:
        with pytest.raises(SystemExit, match="SDM_DISPATCH_ENTRY"):
            dispatch_mod.SdmDispatchRoutes()
    finally:
        if saved is not None:
            os.environ["SDM_DISPATCH_ENTRY"] = saved
