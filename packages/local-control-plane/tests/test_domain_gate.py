# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.4: the per-request domain gate for ontology and local-model routes.

Every request names a namespace UUID. The ordered pipeline — bearer/web-client
token, identity binding, UUID validation, token domain restrictions, the
strong METADATA read, Cedar on the Ontology resource with the trusted
``namespaceStatus`` — must terminate at the right stage and never reach the
business handler after a refusal. The tests use the real seed policies and the
VS-POC-01 fixture grants, plus a recording local-model processor that proves
the no-business-call property.
"""

from __future__ import annotations

import json
import uuid as uuid_module
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from coa_authorization.policy_evaluator import load_seed_policy
from coa_local_control_plane.app import GateServices, LocalApiApp
from coa_local_control_plane.auditing import AuditLog
from coa_local_control_plane.cli import OntologyDeps, OperationRunner
from coa_local_control_plane.config import LocalApiSettings
from coa_local_control_plane.contract import build_route_table
from coa_local_control_plane.handlers import OperationResult
from coa_local_control_plane.local_model import build_local_model_processors, ensure_local_model_routes
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import GroupRecord, InMemoryIdentityProvider, PrincipalRecord, TrustConfig
from coa_mcp.local_auth.oidc_identity import RequestIdentity
from coa_mcp.local_auth.oidc_token import (
    JwksUnavailableError,
    LocalOidcError,
    VerifiedAccessToken,
)
from coa_mcp.local_auth.service import AuthorizationService

OPENAPI_DIR = Path(__file__).resolve().parents[3] / "smithy-generated" / "openapi" / "openapi"
WEB_ORIGIN = "http://127.0.0.1:8911"
API_HOSTPORT = "127.0.0.1:8912"
R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID
OTHER = str(uuid_module.uuid4())

BUSINESS_MSG = "The ontology operations are not configured on this entry."


# ---------------------------------------------------------------------------
# In-memory backends


def _seed_items() -> dict[tuple[str, str], str]:
    items: dict[tuple[str, str], str] = {}
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        items[(partition, f"ROLE#{role_id}")] = load_seed_policy(filename.removesuffix(".cedar"))
    return items


class GrantsBackend:
    """In-memory grant + policy tables keyed by native keys (VS-POC-01 fixtures)."""

    def __init__(self, *, grant_table_missing: bool = False, policy_table_missing: bool = False) -> None:
        self.grants = {}
        for spec in fixtures.GRANTS:
            item = fixtures.build_grant_item(spec)
            self.grants[(item["PK"], item["SK"])] = item
        self.policies = _seed_items()
        self.grant_table_missing = grant_table_missing
        self.policy_table_missing = policy_table_missing

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        key = params.expression_values.get(":pk")
        return [dict(item) for (_, _), item in self.grants.items() if item.get("principalKey") == key]

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        if self.grant_table_missing:
            raise RuntimeError("grant table missing")
        return self.grants.get((key["PK"], key["SK"]))


class _PolicyDAO:
    def __init__(self, backend: GrantsBackend) -> None:
        self._backend = backend

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        if self._backend.policy_table_missing:
            raise RuntimeError("policy table missing")
        text = self._backend.policies.get((key["PK"], key["SK"]))
        return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": text} if text is not None else None


class NamespacesDAO:
    """In-memory Namespaces table: METADATA strong reads with configured statuses."""

    def __init__(self, statuses: dict[str, str]) -> None:
        self.statuses = statuses
        self.reads = 0
        self.fail = False

    def get(self, key: dict[str, Any], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        self.reads += 1
        if self.fail:
            raise RuntimeError("table unreadable")
        namespace_uuid = key["PK"][len("NS#") :]
        status = self.statuses.get(namespace_uuid)
        if status is None:
            return None
        return {"PK": key["PK"], "SK": "METADATA", "status": status}


class _Sink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class FakeValidator:
    """Programmatic bearer validation outcome."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls = 0

    def validate(self, header: str | None) -> Any:
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeIdentityProvider:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def resolve(self, verified: Any) -> Any:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class BusinessRecorder:
    """Record whether the business handler ran, and with which domain state."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def local_model_get_class(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        state = kwargs["namespace_state"]
        return OperationResult(status=200, body={"called": True, "status": state.status}, counters={})


def _verified(client_id: str = "coa-local-web") -> VerifiedAccessToken:
    return VerifiedAccessToken(
        issuer="http://127.0.0.1:8081/realms/coa-local-test",
        subject="sub-123",
        client_id=client_id,
        audience="coa-local-api",
        expires_at=4102444800,
        namespaces=None,
    )


def _identity(alias: str = "alice", restrictions: tuple[str, ...] | None = None) -> RequestIdentity:
    config = TrustConfig(
        principals={
            p.alias: PrincipalRecord(user_id=p.user_id, email=p.email, email_verified=bool(p.email), enabled=True)
            for p in fixtures.PRINCIPALS
        },
        groups={"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))},
    )
    resolved = InMemoryIdentityProvider(config, alias).resolve()
    return RequestIdentity(principal=resolved, namespaces=restrictions)


def _app(
    *,
    validator: FakeValidator,
    identity_provider: FakeIdentityProvider,
    namespaces: NamespacesDAO,
    backend: GrantsBackend,
    recorder: BusinessRecorder,
) -> LocalApiApp:
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    ensure_local_model_routes(bindings, processors)
    # Override one processor with the business recorder (registered shape kept).
    processors["LocalModelGetClass"] = recorder.local_model_get_class
    authz = AuthorizationService(candidate_dao=backend, base_dao=backend, policy_dao=_PolicyDAO(backend))
    services = GateServices(
        validator=validator,
        identity_provider=identity_provider,
        bindings=bindings,
        operation_runner=OperationRunner(
            deps=None,
            grants_dao=None,
            executor=ThreadPoolExecutor(max_workers=1),
            local_model_processors=processors,
            ontology_deps=OntologyDeps(authz=authz, namespaces_dao=namespaces),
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


def _get_class_target(namespace: str, uri: str = "http%3A%2F%2Fexample.org%2FCustomer") -> bytes:
    return f"/namespaces/{namespace}/local-model/registrations/reg-1/class?uri={uri}".encode()


# ---------------------------------------------------------------------------
# Stage termination: tokens


def test_invalid_bearer_token_401_before_any_domain_work():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(LocalOidcError("bad token")),
        identity_provider=FakeIdentityProvider(_identity()),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, headers, _body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 401
    assert headers.get("www-authenticate") == "Bearer"
    assert namespaces.reads == 0 and recorder.calls == []


def test_mcp_only_token_rejected_by_the_web_client_gate():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified(client_id="coa-local-mcp")),
        identity_provider=FakeIdentityProvider(_identity()),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _headers, _body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 401
    assert namespaces.reads == 0 and recorder.calls == []


def test_jwks_unavailable_503_at_the_identity_stage():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(JwksUnavailableError("jwks down")),
        identity_provider=FakeIdentityProvider(_identity()),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _headers, body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 503
    assert namespaces.reads == 0 and recorder.calls == []


def test_disabled_principal_403_before_domain_reads():
    from coa_mcp.local_auth.oidc_identity import IdentityDeniedError

    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(IdentityDeniedError("disabled")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _headers, _body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 403
    assert namespaces.reads == 0 and recorder.calls == []


# ---------------------------------------------------------------------------
# Stage termination: domain UUID, restrictions, state


def test_malformed_namespace_uuid_400():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity()),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _headers, _body = _raw_request(app, "GET", _get_class_target("not-a-uuid"), headers=_auth())
    assert status == 400
    assert namespaces.reads == 0 and recorder.calls == []


def test_token_domain_restriction_403_before_the_state_read():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE", L: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice", restrictions=(L,))),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _headers, _body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 403
    # The restriction check precedes any state or authorization read.
    assert namespaces.reads == 0 and recorder.calls == []


def test_placeholder_domain_404_without_content_leak():
    recorder = BusinessRecorder()
    # R is a provisioning placeholder (PENDING), L has no METADATA at all.
    namespaces = NamespacesDAO({R: "PENDING"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 404
    status, _h, _b = _raw_request(app, "GET", _get_class_target(L), headers=_auth())
    assert status == 404
    assert recorder.calls == []


def test_deleting_domain_serves_no_content():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "DELETING"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 404 and recorder.calls == []


def test_namespace_state_read_failure_503_stops_the_request():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    namespaces.fail = True
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 503 and recorder.calls == []


# ---------------------------------------------------------------------------
# Cedar with the trusted status


def test_active_domain_read_reaches_the_business_handler():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _h, body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 200 and body["called"] is True and body["status"] == "ACTIVE"
    assert len(recorder.calls) == 1


def test_archived_domain_read_allowed_write_denied():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ARCHIVED"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    # Read: the policy allows ontology reads on an archived domain.
    status, _h, body = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 200 and body["status"] == "ARCHIVED"
    # Write: the trusted ARCHIVED context makes default.cedar forbid manageOntology.
    target = f"/namespaces/{R}/ontologies/upload-url".encode()
    status, _h, _b = _raw_request(
        app,
        "POST",
        target,
        headers=_auth(),
        body=json.dumps({"filename": "m.ttl", "contentType": "text/turtle"}).encode(),
    )
    assert status == 403
    assert len(recorder.calls) == 1  # only the earlier read reached the handler


def test_active_domain_write_passes_the_gate_then_fails_closed():
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=BusinessRecorder(),
    )
    target = f"/namespaces/{R}/ontologies/upload-url".encode()
    status, _h, body = _raw_request(
        app,
        "POST",
        target,
        headers=_auth(),
        body=json.dumps({"filename": "m.ttl", "contentType": "text/turtle"}).encode(),
    )
    # The write is authorized (Owner, ACTIVE); the storage-backed handler
    # arrives with group 3, so the entry fails closed instead of half-serving.
    assert status == 503 and body["message"] == BUSINESS_MSG


def test_cedar_deny_403_without_any_business_call():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("frank")),
        namespaces=namespaces,
        backend=GrantsBackend(),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 403 and recorder.calls == []


def test_authorization_backend_failure_503():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(grant_table_missing=True),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 503 and recorder.calls == []


def test_policy_snapshot_failure_503():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ACTIVE"})
    app = _app(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        namespaces=namespaces,
        backend=GrantsBackend(policy_table_missing=True),
        recorder=recorder,
    )
    status, _h, _b = _raw_request(app, "GET", _get_class_target(R), headers=_auth())
    assert status == 503 and recorder.calls == []


def test_audit_lines_carry_the_stage_and_reason():
    recorder = BusinessRecorder()
    namespaces = NamespacesDAO({R: "ARCHIVED"})
    sink = _Sink()
    bindings = build_route_table(OPENAPI_DIR, management=True, ontology=True)
    processors = build_local_model_processors()
    ensure_local_model_routes(bindings, processors)
    processors["LocalModelGetClass"] = recorder.local_model_get_class
    backend = GrantsBackend()
    authz = AuthorizationService(candidate_dao=backend, base_dao=backend, policy_dao=_PolicyDAO(backend))
    services = GateServices(
        validator=FakeValidator(_verified()),
        identity_provider=FakeIdentityProvider(_identity("alice")),
        bindings=bindings,
        operation_runner=OperationRunner(
            deps=None,
            grants_dao=None,
            executor=ThreadPoolExecutor(max_workers=1),
            local_model_processors=processors,
            ontology_deps=OntologyDeps(authz=authz, namespaces_dao=namespaces),
        ).run,
        audit=AuditLog(sink),
    )
    app = LocalApiApp(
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
    _raw_request(
        app,
        "POST",
        f"/namespaces/{R}/ontologies/upload-url".encode(),
        headers=_auth(),
        body=json.dumps({"filename": "m.ttl"}).encode(),
    )
    denied = [r for r in sink.records if r["status"] == 403]
    assert denied, "the archived write must be audited as a denial"
    assert denied[-1]["reason"] == "cedar-denied"
    assert denied[-1]["operation"] == "GetOntologyUploadUrl"
