# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.1: the gate routes on the ASGI raw path, segment by segment.

The raw path is split before any decoding so a client that fully encodes each
segment may carry ``%2F`` inside an identifier (OntologyId may contain
slashes); every segment is decoded exactly once and invalid escapes are a
modeled 400 before any route or credential work. Submit/poll identifier
consistency, illegal encodings and alias conflicts are pinned here through the
real ASGI app, driven with byte-exact request targets.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from coa_local_control_plane.app import GateServices, LocalApiApp
from coa_local_control_plane.auditing import AuditLog
from coa_local_control_plane.cli import OperationRunner
from coa_local_control_plane.config import LocalApiSettings
from coa_local_control_plane.contract import (
    PathEncodingError,
    build_route_table,
    decode_path_params,
    extract_path_params,
    split_raw_path,
    strict_decode_segment,
)
from coa_local_control_plane.handlers import OperationResult
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_auth.oidc_token import VerifiedAccessToken

OPENAPI_DIR = Path(__file__).resolve().parents[3] / "smithy-generated" / "openapi" / "openapi"
WEB_ORIGIN = "http://127.0.0.1:8911"
API_HOSTPORT = "127.0.0.1:8912"
NS = "11111111-2222-3333-4444-555555555555"


# ---------------------------------------------------------------------------
# Unit: strict single decode and raw segmentation


def test_strict_decode_segment_single_decode():
    assert strict_decode_segment("a%2Fb") == "a/b"
    assert strict_decode_segment("a%252Fb") == "a%2Fb"  # decode once: literal stays literal
    assert strict_decode_segment("urn%3Aexample%3Ax") == "urn:example:x"
    assert strict_decode_segment("v1%23ClassA") == "v1#ClassA"
    assert strict_decode_segment("plain") == "plain"


def test_strict_decode_segment_rejects_invalid_escapes():
    for bad in ("%ZZ", "abc%", "a%2", "%"):
        with pytest.raises(PathEncodingError):
            strict_decode_segment(bad)
    with pytest.raises(PathEncodingError):
        strict_decode_segment("%FF")  # not valid UTF-8


def test_split_raw_path_segments_before_decoding():
    raw_path, raw_segments, decoded = split_raw_path(b"/namespaces/ns1/ontologies")
    assert raw_path == "/namespaces/ns1/ontologies"
    assert raw_segments == ["namespaces", "ns1", "ontologies"]
    assert decoded == raw_segments
    raw_path, raw_segments, decoded = split_raw_path(b"/namespaces/ns1/ontologies/a%2Fb/ingest-status/j%251")
    assert raw_segments[3] == "a%2Fb" and decoded[3] == "a/b"
    assert raw_segments[5] == "j%251" and decoded[5] == "j%1"
    # Query strings never reach the path, and empty segments are preserved
    # (they cannot match a template literal, so double slashes stay 404s).
    _, segments, _ = split_raw_path(b"/namespaces/ns1//ontologies")
    assert segments == ["namespaces", "ns1", "", "ontologies"]
    raw_path, segments, decoded = split_raw_path("/")
    assert raw_path == "/" and segments == [] and decoded == []


def test_decode_path_params_decodes_each_value_once():
    raw_params = extract_path_params(
        "/namespaces/{namespaceId}/ontologies/{ontologyId}/ingest-status/{jobId}",
        "/namespaces/ns1/ontologies/http%3A%2F%2Fexample.org%2Fa/ingest-status/j%251",
    )
    assert decode_path_params(raw_params or {}) == {
        "namespaceId": "ns1",
        "ontologyId": "http://example.org/a",
        "jobId": "j%1",
    }


# ---------------------------------------------------------------------------
# Driving the real ASGI app with byte-exact request targets


class _Sink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class FakeValidator:
    def validate(self, header: str | None) -> Any:
        return VerifiedAccessToken(
            issuer="http://127.0.0.1:8081/realms/coa-local-test",
            subject="sub-123",
            client_id="coa-local-web",
            audience="coa-local-api",
            expires_at=4102444800,
            namespaces=None,
        )


class FakeIdentityProvider:
    def resolve(self, verified: Any) -> Any:
        return RequestIdentity(principal=PrincipalIdentity(user_id="bob"), namespaces=None)


class RecordingRunner:
    """Record gate inputs and echo the identifiers the tests assert on."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return OperationResult(status=200, body={"echo": dict(kwargs["path_params"])}, counters={})


class NotProvisionedRunner:
    """The real runner shape: ontology POST validation then fail-closed."""

    def __init__(self) -> None:
        self._runner = OperationRunner(deps=None, grants_dao=None, executor=ThreadPoolExecutor(max_workers=1))

    async def __call__(self, **kwargs: Any) -> Any:
        return await self._runner.run(**kwargs)


def _settings() -> LocalApiSettings:
    return LocalApiSettings(
        host="127.0.0.1",
        port=8912,
        web_origin=WEB_ORIGIN,
        web_client_id="coa-local-web",
        api_audience="coa-local-api",
        oidc_config_path=Path("/tmp/oidc.json"),
        trust_config_path=Path("/tmp/trust.json"),
        namespaces_table="ns-test",
        openapi_dir=OPENAPI_DIR,
    )


def _app(runner: Any) -> LocalApiApp:
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    services = GateServices(
        validator=FakeValidator(),
        identity_provider=FakeIdentityProvider(),
        bindings=bindings,
        operation_runner=runner,
        audit=AuditLog(_Sink()),
    )
    return LocalApiApp(_settings(), services)


def _raw_request(
    app: LocalApiApp,
    method: str,
    target: bytes,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], dict[str, Any]]:
    """Drive the ASGI app with a byte-exact request target (path, no query)."""
    raw_path = target.split(b"?", 1)[0]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "raw_path": raw_path,
        "path": unquote(raw_path.decode("latin-1")),
        "query_string": target.split(b"?", 1)[1] if b"?" in target else b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {"Host": API_HOSTPORT}).items()],
        "server": ("127.0.0.1", 8912),
        "client": ("127.0.0.1", 50000),
        "scheme": "http",
    }
    sent_body = {"done": False}

    async def receive() -> dict[str, Any]:
        if sent_body["done"]:
            return {"type": "http.disconnect"}
        sent_body["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    messages: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    chunks = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    parsed: dict[str, Any] = json.loads(chunks) if chunks else {}
    return start["status"], {k.decode(): v.decode() for k, v in start.get("headers", [])}, parsed


# ---------------------------------------------------------------------------
# Identifier consistency under fully encoded segments


def test_submit_and_poll_identifiers_survive_encoded_slashes():
    runner = RecordingRunner()
    app = _app(runner)
    ontology_id = "http://example.org/retail/class-A"  # contains slashes
    job_id = "urn:uuid:7b2e1c3a-9d4f-4e5b-8c6a-1f2e3d4c5b6a"  # URN with colons
    encoded_oid = ontology_id.replace(":", "%3A").replace("/", "%2F")
    encoded_job = job_id.replace(":", "%3A")

    status, _headers, body = _raw_request(
        app,
        "POST",
        f"/namespaces/{NS}/ontologies/{encoded_oid}/ingest-from-s3".encode(),
        headers={"Host": API_HOSTPORT, "Authorization": "Bearer test", "Content-Type": "application/json"},
        body=json.dumps({"s3Key": "ontology-uploads/x/1/model.ttl", "format": "turtle"}).encode(),
    )
    assert status == 200  # recording stub echoes; the gate routed and dispatched
    submit_call = runner.calls[-1]
    assert submit_call["path_params"]["ontologyId"] == ontology_id
    assert submit_call["path_params"]["namespaceId"] == NS

    status, _headers, body = _raw_request(
        app,
        "GET",
        f"/namespaces/{NS}/ontologies/{encoded_oid}/ingest-status/{encoded_job}".encode(),
        headers={"Host": API_HOSTPORT, "Authorization": "Bearer test"},
    )
    poll_call = runner.calls[-1]
    assert status == 200
    assert poll_call["path_params"]["ontologyId"] == ontology_id == submit_call["path_params"]["ontologyId"]
    assert poll_call["path_params"]["jobId"] == job_id
    # Submit and poll carry byte-identical identifiers.
    assert submit_call["path_params"]["ontologyId"] == poll_call["path_params"]["ontologyId"]


def test_fragment_and_percent_literals_round_trip():
    runner = RecordingRunner()
    app = _app(runner)
    # Fragment "v1#ClassA" encoded as %23, and a literal "%" encoded as %25:
    # each decodes exactly once.
    job_id = "job%231"  # client means the literal text "job%231"? No: raw %23 -> "#"
    encoded = job_id.replace("%", "%25")  # the identifier itself contains "%23"
    _status, _headers, body = _raw_request(
        app,
        "GET",
        f"/namespaces/{NS}/ontologies/x/ingest-status/{encoded}".encode(),
        headers={"Host": API_HOSTPORT, "Authorization": "Bearer test"},
    )
    assert runner.calls[-1]["path_params"]["jobId"] == job_id


def test_graph_class_uri_query_passes_encoded_iri_unchanged_to_the_runner():
    runner = RecordingRunner()
    app = _app(runner)
    uri = "http://example.org/retail#Customer"
    encoded_uri = uri.replace(":", "%3A").replace("/", "%2F").replace("#", "%23")
    target = f"/namespaces/{NS}/graph/class?uri={encoded_uri}".encode()
    _status, _headers, _body = _raw_request(
        app, "GET", target, headers={"Host": API_HOSTPORT, "Authorization": "Bearer test"}
    )
    call = runner.calls[-1]
    assert call["binding"].operation_id == "GetGraphClass"
    assert call["query_params"]["uri"] == uri


# ---------------------------------------------------------------------------
# Illegal encodings and non-aliasing


@pytest.mark.parametrize("bad_target", [b"/namespaces/ns1/roles/%ZZ", b"/roles/abc%", b"/roles/a%FFb"])
def test_illegal_percent_encoding_is_400_before_credentials(bad_target: bytes):
    validator_calls = {"n": 0}

    class CountingValidator(FakeValidator):
        def validate(self, header: str | None) -> Any:  # noqa: D102
            validator_calls["n"] += 1
            return super().validate(header)

    app = _app(RecordingRunner())
    app._services.validator = CountingValidator()
    status, headers, body = _raw_request(app, "GET", bad_target)
    assert status == 400
    assert headers.get("x-amzn-errortype") == "ValidationError"
    assert validator_calls["n"] == 0  # refused before any credential work


def test_encoded_slash_in_literal_positions_stays_404():
    app = _app(RecordingRunner())
    # 'ontologies%2Fupload-url' is one segment, not the upload-url route.
    status, _headers, _body = _raw_request(
        app,
        "POST",
        b"/namespaces/" + NS.encode() + b"/ontologies%2Fupload-url",
        headers={"Host": API_HOSTPORT, "Authorization": "Bearer test", "Content-Type": "application/json"},
        body=b"{}",
    )
    assert status == 404


# ---------------------------------------------------------------------------
# Body canonicalization: alias conflicts and unknown control fields are 400


def _post_ontology_body(app: LocalApiApp, path_tail: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    target = f"/namespaces/{NS}/{path_tail}".encode()
    status, _headers, body = _raw_request(
        app,
        "POST",
        target,
        headers={"Host": API_HOSTPORT, "Authorization": "Bearer test", "Content-Type": "application/json"},
        body=json.dumps(payload).encode(),
    )
    return status, body


def test_alias_conflict_is_a_modeled_400():
    app = _app(NotProvisionedRunner())
    status, body = _post_ontology_body(
        app,
        "ontologies/upload-url",
        {"filename": "model.ttl", "content_type": "text/turtle", "contentType": "text/turtle"},
    )
    assert status == 400
    assert "contentType" in body["message"]


def test_unknown_control_field_is_a_modeled_400():
    app = _app(NotProvisionedRunner())
    status, body = _post_ontology_body(
        app,
        "ontologies/upload-url",
        {"filename": "model.ttl", "bucket": "attacker-bucket"},
    )
    assert status == 400
    assert "bucket" in body["message"]


def test_canonical_aliases_pass_validation_then_fail_closed():
    app = _app(NotProvisionedRunner())
    # Only aliases: accepted by the shape validator, then the unprovisioned
    # ontology dispatch fails closed with 503 instead of half-serving.
    status, body = _post_ontology_body(
        app,
        "ontologies/upload-url",
        {"filename": "model.ttl", "content_type": "text/turtle"},
    )
    assert status == 503
    assert body["message"] == "The ontology operations are not configured on this entry."

    # Canonical Smithy names only: same fail-closed outcome.
    status, _body = _post_ontology_body(
        app,
        "ontologies/upload-url",
        {"filename": "model.ttl", "contentType": "text/turtle"},
    )
    assert status == 503


def test_s3_key_alias_conflict_rejected_on_ingest_from_s3():
    app = _app(NotProvisionedRunner())
    status, body = _post_ontology_body(
        app,
        "ontologies/x/ingest-from-s3",
        {"s3Key": "ontology-uploads/a/1/m.ttl", "s3_key": "ontology-uploads/a/1/m.ttl", "format": "turtle"},
    )
    assert status == 400
    assert "s3Key" in body["message"]


def test_non_object_body_is_400():
    app = _app(NotProvisionedRunner())
    status, body = _post_ontology_body(app, "ontologies/upload-url", ["not", "an", "object"])
    assert status == 400
    assert "JSON object" in body["message"]
