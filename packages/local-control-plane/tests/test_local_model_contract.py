# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.2: the eight local-model operations' contract layer.

Pins what the contract layer itself owns: independent operation identities and
bindings, request-shape validation (registration disambiguation, the two
revision inputs, pagination bounds, release and deployment bodies), the
release-page active-version rule (null activeReleaseId and updateSeq 0 before
the first deployment), deployment terminal states, and the startup refusals
(route conflict, missing authorization mapping, missing processor). Unknown
paths stay 404 and wrong methods 405 through the shared gate. The
storage-backed response bodies arrive with the persistence integration
(groups 3-4); until then the processors fail closed with 503.
"""

from __future__ import annotations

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
    ContractError,
    build_route_table,
    extract_path_params,
    normalize_path,
)
from coa_local_control_plane.local_model import (
    DEFAULT_PAGE_RESULTS,
    DEPLOYMENT_STATES,
    INITIAL_UPDATE_SEQ,
    LOCAL_MODEL_OPERATIONS,
    build_local_model_processors,
    canonicalize_deployment_create,
    canonicalize_release_create,
    canonicalize_revision_create,
    ensure_local_model_routes,
    is_deployment_terminal,
    local_model_bindings,
    releases_page,
    validate_pagination,
)
from coa_mcp.local_auth.identity import PrincipalIdentity
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_auth.oidc_token import VerifiedAccessToken

OPENAPI_DIR = Path(__file__).resolve().parents[3] / "smithy-generated" / "openapi" / "openapi"
WEB_ORIGIN = "http://127.0.0.1:8911"
API_HOSTPORT = "127.0.0.1:8912"
NS = "11111111-2222-3333-4444-555555555555"


# ---------------------------------------------------------------------------
# Bindings, conflict and startup refusals


def test_eight_operations_with_independent_identities():
    assert len(LOCAL_MODEL_OPERATIONS) == 8
    ids = {op.operation_id for op in LOCAL_MODEL_OPERATIONS}
    assert all(op_id.startswith("LocalModel") for op_id in ids)  # not native operation ids
    actions = {op.action for op in LOCAL_MODEL_OPERATIONS}
    assert actions == {"viewOntology", "manageOntology"}
    posts = {op.operation_id for op in LOCAL_MODEL_OPERATIONS if op.method == "POST"}
    assert posts == {"LocalModelCreateRevision", "LocalModelCreateRelease", "LocalModelCreateDeployment"}


def test_bindings_are_explicit_and_match_templates():
    bindings = local_model_bindings()
    assert len(bindings) == 8
    for binding in bindings:
        params = tuple(
            segment[1:-1]
            for segment in binding.raw_path.strip("/").split("/")
            if segment.startswith("{") and segment.endswith("}")
        )
        assert binding.param_names == params
        assert extract_path_params(binding.raw_path, binding.raw_path.replace("{namespaceId}", NS)) is not None


def test_route_conflict_with_native_binding_refuses_startup():
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    ensure_local_model_routes(bindings, processors)  # the real assembly is conflict-free
    # A synthetic collision: a native binding already occupies a local-model key.
    from coa_local_control_plane.contract import OperationBinding

    forged = dict(build_route_table(OPENAPI_DIR, management=True))
    forged["POST /namespaces/{}/local-model/releases"] = OperationBinding(
        operation_id="ForgedNative",
        method="POST",
        raw_path="/namespaces/{namespaceId}/local-model/releases",
        normalized_path=normalize_path("/namespaces/{namespaceId}/local-model/releases"),
        param_names=(),
        required_params=(),
        action="manageOntology",
        resource_type="Ontology",
    )
    with pytest.raises(ContractError, match="route conflict"):
        ensure_local_model_routes(forged, processors)


def test_missing_processor_refuses_startup():
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    incomplete = {k: v for k, v in processors.items() if k != "LocalModelCreateRelease"}
    with pytest.raises(ContractError, match="LocalModelCreateRelease has no processor"):
        ensure_local_model_routes(bindings, incomplete)


def test_missing_authorization_mapping_refuses_startup(monkeypatch: pytest.MonkeyPatch):
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    # Forge one local-model binding without its authorization mapping.

    import coa_local_control_plane.local_model as lm_module
    from coa_local_control_plane.contract import OperationBinding

    forged = [
        OperationBinding(
            operation_id=binding.operation_id,
            method=binding.method,
            raw_path=binding.raw_path,
            normalized_path=binding.normalized_path,
            param_names=binding.param_names,
            required_params=binding.required_params,
            action="" if binding.operation_id == "LocalModelCreateRelease" else binding.action,
            resource_type=binding.resource_type,
        )
        for binding in local_model_bindings()
    ]
    monkeypatch.setattr(lm_module, "local_model_bindings", lambda: tuple(forged))
    with pytest.raises(ContractError, match="authorization mapping"):
        ensure_local_model_routes(bindings, processors)


# ---------------------------------------------------------------------------
# Request-shape validation


def test_pagination_bounds_and_defaults():
    assert validate_pagination({}) == (DEFAULT_PAGE_RESULTS, None)
    assert validate_pagination({"maxResults": "1"}) == (1, None)
    assert validate_pagination({"maxResults": "100", "nextToken": "t"}) == (100, "t")
    for bad in ("0", "101", "-3", "abc"):
        with pytest.raises(Exception, match="maxResults"):
            validate_pagination({"maxResults": bad})


def test_registration_disambiguation_requires_uri():
    processors = build_local_model_processors()
    from coa_local_control_plane.handlers import OperationError

    with pytest.raises(OperationError) as exc:
        processors["LocalModelGetClass"](query_params={}, path_params={"registrationId": "reg-1"})
    assert exc.value.status == 400
    assert "uri" in exc.value.message
    with pytest.raises(OperationError) as exc:
        processors["LocalModelGetClass"](
            query_params={"uri": "http://example.org/Customer"}, path_params={"registrationId": "reg-1"}
        )
    assert exc.value.status == 503  # validation passed; storage handler arrives with group 3/4


def test_two_revision_inputs_must_be_complete_pairs():
    ok_a = canonicalize_revision_create({"registrationId": "reg-1", "clientToken": "c1"})
    assert ok_a == {"registrationId": "reg-1", "clientToken": "c1"}
    ok_b = canonicalize_revision_create(
        {"registrationId": "reg-1", "clientToken": "c1", "baseRevisionId": "rev-1", "s3Key": "k"}
    )
    assert ok_b["baseRevisionId"] == "rev-1" and ok_b["s3Key"] == "k"
    with pytest.raises(Exception, match="together"):
        canonicalize_revision_create({"registrationId": "reg-1", "clientToken": "c1", "baseRevisionId": "rev-1"})
    with pytest.raises(Exception, match="together"):
        canonicalize_revision_create({"registrationId": "reg-1", "clientToken": "c1", "s3Key": "k"})
    with pytest.raises(Exception, match="registrationId"):
        canonicalize_revision_create({"clientToken": "c1"})
    with pytest.raises(Exception, match="clientToken"):
        canonicalize_revision_create({"registrationId": "reg-1"})


def test_release_creation_requires_non_empty_revision_set():
    assert canonicalize_release_create({"revisionIds": ["r1", "r2"], "clientToken": "c"})["revisionIds"] == ["r1", "r2"]
    with pytest.raises(Exception, match="non-empty list"):
        canonicalize_release_create({"revisionIds": [], "clientToken": "c"})
    with pytest.raises(Exception, match="non-empty"):
        canonicalize_release_create({"revisionIds": ["r1", ""], "clientToken": "c"})
    with pytest.raises(Exception, match="clientToken"):
        canonicalize_release_create({"revisionIds": ["r1"]})


def test_deployment_creation_requires_release_id_and_non_negative_seq():
    ok = canonicalize_deployment_create({"releaseId": "rel-1", "expectedSeq": 2, "clientToken": "c"})
    assert ok == {"releaseId": "rel-1", "expectedSeq": 2, "clientToken": "c"}
    assert canonicalize_deployment_create({"releaseId": "rel-1", "expectedSeq": 0, "clientToken": "c"})
    for bad_seq in (-1, 1.5, True, "2"):
        with pytest.raises(Exception, match="expectedSeq"):
            canonicalize_deployment_create({"releaseId": "rel-1", "expectedSeq": bad_seq, "clientToken": "c"})


# ---------------------------------------------------------------------------
# Release-page active-version rule and deployment terminal states


def test_release_page_before_first_deployment_is_null_and_zero():
    page = releases_page([])
    assert page["activeReleaseId"] is None
    assert page["updateSeq"] == INITIAL_UPDATE_SEQ == 0
    assert "nextToken" not in page
    page = releases_page([{"releaseId": "rel-1"}], next_token="t2", active_release_id="rel-1", update_seq=3)
    assert page["activeReleaseId"] == "rel-1" and page["updateSeq"] == 3 and page["nextToken"] == "t2"


def test_deployment_states_and_terminality():
    assert DEPLOYMENT_STATES == ("pending", "running", "completed", "failed")
    assert not is_deployment_terminal("pending")
    assert not is_deployment_terminal("running")
    assert is_deployment_terminal("completed")
    assert is_deployment_terminal("failed")
    assert not is_deployment_terminal("")  # unknown states are not terminal


# ---------------------------------------------------------------------------
# Through the gate: dispatch, 404, 405


class _Sink:
    def write(self, record: dict[str, Any]) -> None:
        self.records = getattr(self, "records", [])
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


def _app() -> LocalApiApp:
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    ensure_local_model_routes(bindings, processors)
    services = GateServices(
        validator=FakeValidator(),
        identity_provider=FakeIdentityProvider(),
        bindings=bindings,
        operation_runner=OperationRunner(
            deps=None,
            grants_dao=None,
            executor=ThreadPoolExecutor(max_workers=1),
            local_model_processors=processors,
        ).run,
        audit=AuditLog(_Sink()),
    )
    return LocalApiApp(
        LocalApiSettings(
            host="127.0.0.1",
            port=8912,
            web_origin=WEB_ORIGIN,
            web_client_id="coa-local-web",
            api_audience="coa-local-api",
            oidc_config_path=Path("/tmp/oidc.json"),
            trust_config_path=Path("/tmp/trust.json"),
            namespaces_table="ns-test",
            openapi_dir=OPENAPI_DIR,
        ),
        services,
    )


def _raw_request(
    app: LocalApiApp,
    method: str,
    target: bytes,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], dict[str, Any]]:
    import asyncio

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
    sent = {"done": False}

    async def receive() -> dict[str, Any]:
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    messages: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    chunks = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    parsed: dict[str, Any] = json.loads(chunks) if chunks else {}
    return start["status"], {k.decode(): v.decode() for k, v in start.get("headers", [])}, parsed


def _auth() -> dict[str, str]:
    return {"Host": API_HOSTPORT, "Authorization": "Bearer test", "Content-Type": "application/json"}


def test_all_eight_routes_dispatch_through_the_gate():
    app = _app()
    cases = [
        ("GET", f"/namespaces/{NS}/local-model/revisions".encode(), None),
        ("POST", f"/namespaces/{NS}/local-model/revisions".encode(), {"registrationId": "reg-1", "clientToken": "c"}),
        ("GET", f"/namespaces/{NS}/local-model/releases".encode(), None),
        ("POST", f"/namespaces/{NS}/local-model/releases".encode(), {"revisionIds": ["r1"], "clientToken": "c"}),
        ("GET", f"/namespaces/{NS}/local-model/releases/rel-1".encode(), None),
        (
            "POST",
            f"/namespaces/{NS}/local-model/deployments".encode(),
            {"releaseId": "rel-1", "expectedSeq": 0, "clientToken": "c"},
        ),
        ("GET", f"/namespaces/{NS}/local-model/deployments/dep-1".encode(), None),
        (
            "GET",
            f"/namespaces/{NS}/local-model/registrations/reg-1/class?uri=http%3A%2F%2Fexample.org%2FCustomer".encode(),
            None,
        ),
    ]
    for method, target, payload in cases:
        status, _headers, body = _raw_request(
            app, method, target, headers=_auth(), body=json.dumps(payload).encode() if payload else b""
        )
        assert status == 503, f"{method} {target} should fail closed, got {status}: {body}"
        assert body["message"] == "The local-model operations are not configured on this entry.", (
            f"{method} {target}: {body}"
        )


def test_invalid_shapes_through_the_gate_are_400():
    app = _app()
    status, _h, body = _raw_request(
        app,
        "POST",
        f"/namespaces/{NS}/local-model/revisions".encode(),
        headers=_auth(),
        body=json.dumps({"registrationId": "reg-1", "clientToken": "c", "baseRevisionId": "rev-1"}).encode(),
    )
    assert status == 400 and "together" in body["message"]
    status, _h, body = _raw_request(
        app,
        "GET",
        f"/namespaces/{NS}/local-model/releases?maxResults=101".encode(),
        headers=_auth(),
    )
    assert status == 400 and "maxResults" in body["message"]
    status, _h, body = _raw_request(
        app,
        "GET",
        f"/namespaces/{NS}/local-model/registrations/reg-1/class".encode(),
        headers=_auth(),
    )
    assert status == 400 and "uri" in body["message"]


def test_local_model_unknown_path_404_and_wrong_method_405():
    app = _app()
    # Unknown path under the mounted prefix.
    status, _h, _b = _raw_request(app, "GET", f"/namespaces/{NS}/local-model/unknown".encode(), headers=_auth())
    assert status == 404
    # Registered path, wrong method: 405 with the exact Allow list.
    releases_path = f"/namespaces/{NS}/local-model/releases".encode()
    status, headers, _b = _raw_request(app, "DELETE", releases_path, headers=_auth())
    assert status == 405
    assert headers.get("allow") == "GET, POST"
    # Wrong method on a path that exists only for GET.
    status, headers, _b = _raw_request(
        app, "POST", f"/namespaces/{NS}/local-model/deployments/dep-1".encode(), headers=_auth(), body=b"{}"
    )
    assert status == 405 and headers.get("allow") == "GET"


def test_ontology_dispatch_still_works_alongside_local_model():
    app = _app()
    status, _h, body = _raw_request(
        app,
        "POST",
        f"/namespaces/{NS}/ontologies/upload-url".encode(),
        headers=_auth(),
        body=json.dumps({"filename": "m.ttl", "content_type": "text/turtle", "contentType": "text/turtle"}).encode(),
    )
    assert status == 400 and "contentType" in body["message"]
