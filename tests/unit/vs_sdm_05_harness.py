# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 harness: the SQL serve app in process over the 04 fixture server.

The serve's admission pipeline runs against the same seam ``build_http_identity``
provides at startup — a stub validator and identity provider with the same
contract, wrapped by the production ``_AdmittedValidator`` /
``_AdmittedIdentityProvider`` so refusal mapping is the real one. The
coordinator's trust sources are the real file-backed registry, version
manifest, binding manifest and readiness store; only the sources-table row
reader, the federation branch and the cleanup writer are stubs, standing in
for the DynamoDB row and the native handler the deployment wiring uses.

The SQL writer is the deployment-provided seam: a stub carrying the writer
protocol (``generate`` / ``correct`` / ``generate_from_context``) with a test-fixed
statement, so the chain under test is the real ``SdmSqlStrategy`` →
``NLtoSQLStrategy`` → ``SQLFirewall`` → ``SdmQueryExecutor`` → fixture-server path.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "sdm-connector"
_TESTS_DIR = Path(__file__).resolve().parent

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

import os  # noqa: E402

os.environ.setdefault("AWS_REGION", "us-east-1")

from coa_mcp import backend_dispatch, backend_extension, server  # noqa: E402
from coa_mcp.clients.context_manager import ContextManagerError  # noqa: E402
from coa_mcp.config import MCPConfig  # noqa: E402
from coa_mcp.local_auth.identity import PrincipalIdentity  # noqa: E402
from coa_mcp.local_auth.oidc_identity import RequestIdentity  # noqa: E402
from coa_mcp.local_auth.oidc_token import LocalOidcError  # noqa: E402
from coa_mcp.local_auth.service import Decision  # noqa: E402
from coa_mcp.local_query_serve import _AdmittedIdentityProvider, _AdmittedValidator  # noqa: E402
from coa_serve.local_query_app import LocalQueryServeDeps, loopback_allowed_hosts  # noqa: E402
from coa_serve.local_serve import DeferredDependency  # noqa: E402
from coa_serve.orchestrator import Orchestrator  # noqa: E402
from coa_serve.tier2.cedar_authorizer import NullCedarAuthorizer  # noqa: E402
from coa_serve.tier2.sql_firewall import SQLFirewall  # noqa: E402
from coa_serve.tier2.strategy import StructuredQueryTier  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.readiness import (  # noqa: E402
    READY_FLAG_FIELD,
    ActivationCoordinator,
    ReadinessRecordStore,
)
from sdm_connector.registry import ConnectorRegistry  # noqa: E402
from sdm_connector.scope_resolution import (  # noqa: E402
    ScopeEvidenceUnavailable,
    ScopeResolver,
    SubjectGrant,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine  # noqa: E402
from sdm_connector.sql_serve import SdmSqlStrategy, SqlServeApp  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402

# The 04 harness pins the fixture contract the serve reads through.
from vs_sdm_04_harness import (  # noqa: E402
    ACTIVE_RELEASE,
    AGGREGATE_SQL,  # noqa: F401 - re-exported for the slice's suites
    ARN,
    CODE,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    QUERY_BEARER,  # noqa: F401 - re-exported for the slice's suites
    QUERY_PATH,  # noqa: F401 - re-exported for the slice's suites
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    TABLE,
    QueryFixtureServer,
    SqlFixtureService,
    build_binding,
    build_binding_candidate,
    build_manifest_entry,
    build_rowset,
    make_protocol_reader,
    make_sql_client,
    sql_envelope,
)

pytestmark = pytest.mark.unit

SERVE_PORT = 8903
SERVE_ORIGIN = f"http://127.0.0.1:{SERVE_PORT}"
TEST_CLIENT = "coa-local-mcp"
TEST_TOKEN_VALUE = "sdm05-serve-token"
TEST_SUBJECT = "user-sdm-05"
SNAPSHOT_BASIS = "batch-2026-12-26"
PROPOSAL_ID = "prop-sdm-05-hub"
STRUCTURAL_FINGERPRINT = "sha256:05fingerprint"
ONTOLOGY_PREFIX = "http://coa.local/sdm/"
SUBJECT_TEMPLATE = "http://coa.local/sdm/item/{id}"
APPROVED_COLUMNS = ("id", "materials_id", *DETAIL_COLUMNS, "materials_type")
CREDENTIAL_ENV = {
    "SDM_CREDENTIAL_SDM_METADATA": METADATA_VALUE,
    "SDM_CREDENTIAL_SDM_QUERY": QUERY_VALUE,
}
ALLOWED_CLIENTS = frozenset({TEST_CLIENT})


# -- admission stubs (the build_http_identity seam) ---------------------------


class StubValidator:
    """Bearer → token, with a revocation switch the tests flip mid-flight."""

    def __init__(self) -> None:
        self.accept = True
        self.headers: list[str] = []

    def validate(self, header: str) -> Any:
        self.headers.append(header)
        if not self.accept or header != f"Bearer {TEST_TOKEN_VALUE}":
            raise LocalOidcError("token rejected by the trusted issuer configuration")
        return SimpleNamespace(client_id=TEST_CLIENT)


class StubIdentityProvider:
    """Token → identity: one subject bound to the target namespace."""

    def __init__(self, namespace: str = NS, *, bound: bool = True) -> None:
        self.namespace = namespace
        self.bound = bound
        self.resolved: list[Any] = []

    def resolve(self, token: Any) -> Any:
        self.resolved.append(token)
        if not self.bound:
            raise PermissionError("subject carries no local binding")
        namespace = self.namespace
        bound = self.bound
        return SimpleNamespace(
            principal=SimpleNamespace(user_id=TEST_SUBJECT),
            allows_namespace=lambda candidate: candidate == namespace and bound,
        )


class StubCedar:
    """Cedar ``query`` decisions with a per-request deny switch."""

    def __init__(self) -> None:
        self.allowed = True
        self.calls: list[tuple[str, str]] = []

    def __call__(self) -> StubCedar:
        return self

    def require(self, principal: Any, action: str, namespace: str) -> Any:
        self.calls.append((action, namespace))
        return SimpleNamespace(allowed=self.allowed)


class ControlledProbe:
    """The executor's authorization probe: re-runs admission for one request."""

    def __init__(self, bearer_header: str, namespace: str, stack: ServeStack) -> None:
        self._bearer = bearer_header
        self._namespace = namespace
        self._stack = stack
        self.calls = 0
        self.revoked = False

    def __call__(self) -> None:
        self.calls += 1
        if self.revoked:
            raise PermissionError("grant withdrawn")
        validator, provider, cedar = self._stack.validator, self._stack.provider, self._stack.cedar
        token = validator.validate(self._bearer)
        if getattr(token, "client_id", "") not in ALLOWED_CLIENTS:
            raise PermissionError("client_not_permitted_for_query")
        identity = provider.resolve(token)
        if not identity.allows_namespace(self._namespace):
            raise PermissionError("namespace_not_allowed")
        decision = cedar.require(identity.principal, "query", self._namespace)
        if not getattr(decision, "allowed", False):
            raise PermissionError("cedar_denied")


class StubSqlWriter:
    """The deployment-provided SQL writer seam with a test-fixed statement."""

    def __init__(self, sql: str = DETAIL_SQL, *, error: str | None = None) -> None:
        self.sql = sql
        self.error = error
        self.generate_calls: list[dict[str, Any]] = []
        self.correct_calls: list[Any] = []

    async def generate(self, question: str, **kwargs: Any) -> Any:
        self.generate_calls.append({"question": question, "namespace": kwargs.get("namespace")})
        return self._result()

    async def correct(self, question: str, ddl_context: str = "", **kwargs: Any) -> tuple[str, float]:
        self.correct_calls.append(kwargs.get("execution_error"))
        return self.sql, 0.9

    async def generate_from_context(self, question: str, ddl_context: str = "", **kwargs: Any) -> tuple[str, float]:
        return self.sql, 0.9

    def _result(self) -> Any:
        return SimpleNamespace(
            sql=self.sql,
            error=self.error,
            confidence=0.93,
            retrieved_tables=[TABLE],
            expanded_tables=[TABLE],
            trace_steps=[],
            data_source_id=SRC,
            ddl_context="",
            table_sources={},
            table_candidates={},
            unmapped_terms=[],
        )


# -- scope evidence stubs (EP8.1 providers, dict-backed and per-test mutable) --


SCOPE_POLICY_REF = "fixture-row-policy"
SCOPE_VALID_UNTIL = 4102444800.0  # 2100-01-01 — far beyond any replay


def fixture_grant(
    columns: tuple[str, ...],
    *,
    policy: str = SCOPE_POLICY_REF,
    version: str = "v1",
    valid_until: float | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """One subject grant record a stub provider serves; tests mutate the dict."""
    return {
        "readableColumns": list(columns),
        "rowPolicyRef": policy,
        "source": "fixture-subject-store",
        "authorizationVersion": version,
        "validUntil": SCOPE_VALID_UNTIL if valid_until is None else valid_until,
        **extra,
    }


def fixture_credential(
    columns: tuple[str, ...],
    *,
    policy: str = SCOPE_POLICY_REF,
    version: str = "v1",
    valid_until: float | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """One credential scope record a stub provider serves; tests mutate the dict."""
    return {
        "reachableColumns": list(columns),
        "rowPolicyRef": policy,
        "source": "fixture-credential-store",
        "credentialVersion": version,
        "validUntil": SCOPE_VALID_UNTIL if valid_until is None else valid_until,
        **extra,
    }


class StubSubjectScopeProvider:
    """Dict-backed subject grants, re-read per request and mutable per test."""

    def __init__(self, grants: dict[tuple[str, str, str], dict[str, Any]]) -> None:
        self.grants = grants

    def subject_grant(self, subject: str, namespace_id: str, model_code: str) -> SubjectGrant:
        """The grant for one lookup key, or the unavailable signal."""
        record = self.grants.get((subject, namespace_id, model_code))
        if record is None:
            raise ScopeEvidenceUnavailable(f"no fixture grant for subject {subject!r} on model {model_code!r}")
        return SubjectGrant(
            model_code=model_code,
            readable_columns=frozenset(record["readableColumns"]),
            row_policy_ref=str(record.get("rowPolicyRef", "")),
            source=str(record.get("source", "")),
            authorization_version=str(record.get("authorizationVersion", "")),
            valid_until=float(record.get("validUntil", SCOPE_VALID_UNTIL)),
            detail_read=bool(record.get("detailRead", True)),
        )


class StubCredentialScopeProvider:
    """Dict-backed credential scopes, re-read per request and mutable per test."""

    def __init__(self, scopes: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.scopes = scopes

    def credential_scope(self, namespace_id: str, model_code: str) -> Any:
        """The scope for one lookup key, or the unavailable signal."""
        from sdm_connector.scope_resolution import CredentialScope

        record = self.scopes.get((namespace_id, model_code))
        if record is None:
            raise ScopeEvidenceUnavailable(f"no fixture credential scope for model {model_code!r}")
        return CredentialScope(
            model_code=model_code,
            reachable_columns=frozenset(record["reachableColumns"]),
            row_policy_ref=str(record.get("rowPolicyRef", "")),
            source=str(record.get("source", "")),
            credential_version=str(record.get("credentialVersion", "")),
            valid_until=float(record.get("validUntil", SCOPE_VALID_UNTIL)),
        )


def fixture_scope_resolver(
    subject_grants: dict[tuple[str, str, str], dict[str, Any]],
    credential_scopes: dict[tuple[str, str], dict[str, Any]],
) -> ScopeResolver:
    """A resolver over two mutable dict-backed providers."""
    return ScopeResolver(
        subject_provider=StubSubjectScopeProvider(subject_grants),
        credential_provider=StubCredentialScopeProvider(credential_scopes),
    )


# -- trust state (real file-backed stores, stubbed row + branch) ---------------


def build_candidate(
    entry: dict[str, Any], *, release: str = ACTIVE_RELEASE, approved: tuple[str, ...] = APPROVED_COLUMNS
) -> dict[str, Any]:
    """A verified binding candidate citing the entry's discovery snapshot.

    The executor-relevant surface (composite key, digest, release) comes from
    the 04 harness builder; the binding manifest's remaining required fields
    (proposal identity, mapping surface, approved columns) complete it.
    """
    candidate = dict(build_binding_candidate(entry, release=release))
    candidate.update(
        {
            "foreignKeys": [{"column": "materials_id", "refTable": "item_material", "refColumn": "id"}],
            "proposalId": PROPOSAL_ID,
            "structuralFingerprint": STRUCTURAL_FINGERPRINT,
            "ontologyPrefix": ONTOLOGY_PREFIX,
            "subjectTemplate": SUBJECT_TEMPLATE,
            "approvedColumns": list(approved),
        }
    )
    return candidate


class TrustState:
    """One source's file-backed deployment trust state and its coordinator."""

    def __init__(self, tmp_path: Path, endpoint: str, *, query_ref: str | None = QUERY_REF) -> None:
        connector: dict[str, Any] = {
            "type": "sdm",
            "arn": ARN,
            "endpoint": endpoint,
            "database": DATABASE,
            "namespaces": [NS],
            "metadataCredentialRef": METADATA_REF,
        }
        if query_ref is not None:
            connector["queryCredentialRef"] = query_ref
        registry_path = tmp_path / "sdm-connectors.json"
        registry_path.write_text(json.dumps({"connectors": {"sdm-gz": connector}}), encoding="utf-8")
        self.registry = ConnectorRegistry.from_path(registry_path)
        self.versions = VersionManifest(tmp_path / "version-manifest.json")
        self.entry = self.versions.record(build_manifest_entry(endpoint))
        self.bindings = BindingManifest(tmp_path / "binding-manifest.json")
        self.candidate = self.bindings.record_candidate(build_candidate(self.entry))
        self.records = ReadinessRecordStore(tmp_path / "readiness.json")
        self.source_row: dict[str, Any] = {
            "PK": f"NS#{NS}",
            "SK": f"SRC#{SRC}",
            "datasourceId": SRC,
            "configuration": json.dumps({"connectorFunctionArn": ARN, "databaseName": DATABASE, "tableFilter": ""}),
            READY_FLAG_FIELD: True,
        }
        self.federation_calls: list[tuple[str, str, str]] = []
        self.cleanup_calls: list[tuple[str, str]] = []
        self.federation_result: dict[str, Any] = {READY_FLAG_FIELD: True}
        self.cleanup_raises: BaseException | None = None
        self.coordinator = ActivationCoordinator(
            registry=self.registry,
            version_manifest=self.versions,
            binding_manifest=self.bindings,
            readiness_store=self.records,
            sources_reader=self._sources_reader,
            federation_runner=self._federation_runner,
            queryable_writer=self._cleanup_writer,
        )

    def _sources_reader(self, namespace_id: str, source_id: str) -> dict[str, Any] | None:
        if (namespace_id, source_id) == (NS, SRC):
            return self.source_row
        return None

    def _federation_runner(self, namespace_id: str, source_id: str, datasource_id: str) -> dict[str, Any]:
        self.federation_calls.append((namespace_id, source_id, datasource_id))
        self.source_row[READY_FLAG_FIELD] = self.federation_result.get(READY_FLAG_FIELD) is True
        return dict(self.federation_result)

    def _cleanup_writer(self, namespace_id: str, source_id: str) -> None:
        self.cleanup_calls.append((namespace_id, source_id))
        if self.cleanup_raises is not None:
            raise self.cleanup_raises
        self.source_row[READY_FLAG_FIELD] = False


# -- the serve stack -----------------------------------------------------------


class ServeStack:
    """The assembled SqlServeApp plus every lever its suites control.

    VS-SDM-014 — the strategy's execution route is the whole-plan pushdown
    backend over the fixture server's formal SQL path; the rowset page reader
    and the in-process compute engine no longer exist.
    """

    def __init__(
        self,
        trust: TrustState,
        server: QueryFixtureServer,
        *,
        writer: StubSqlWriter | None = None,
        query_budget_s: float = 30.0,
        snapshot_basis: str = SNAPSHOT_BASIS,
        audit: list[dict[str, Any]] | None = None,
        validator: StubValidator | None = None,
        backend_factory: Any | None = None,
    ) -> None:
        self.trust = trust
        self.validator = validator or StubValidator()
        self.provider = StubIdentityProvider()
        self.cedar = StubCedar()
        self.writer = writer or StubSqlWriter()
        self.resolutions: list[str] = []
        self.audit: list[dict[str, Any]] = audit if audit is not None else []
        self.probes: list[ControlledProbe] = []
        # EP8.1 — the fixture grants the test subject the whole approved set,
        # so existing replays behave exactly as before; a suite narrows a
        # record in these dicts to prove the refusal paths.
        self.subject_grants: dict[tuple[str, str, str], dict[str, Any]] = {
            (TEST_SUBJECT, NS, CODE): fixture_grant(APPROVED_COLUMNS),
        }
        self.credential_scopes: dict[tuple[str, str], dict[str, Any]] = {
            (NS, CODE): fixture_credential(APPROVED_COLUMNS),
        }
        if backend_factory is None:
            client = make_sql_client(server)
            backend_factory = lambda: SdmPushdownEngine(client=client)  # noqa: E731 — one backend per execution
        strategy = SdmSqlStrategy(
            sql_generator=self.writer,
            # The firewall's Cedar *policy* layer is the NullCedarAuthorizer seam
            # (the deployment's own escape hatch); admission and the executor's
            # probe carry the real per-request decisions here.
            firewall=SQLFirewall(cedar_authorizer=NullCedarAuthorizer()),
            binding=build_binding(server.endpoint),
            manifest_entry=trust.entry,
            protocol_reader=make_protocol_reader(server, self.resolutions),
            snapshot_basis=snapshot_basis,
            probe_factory=self._probe_factory,
            activation_reader=self._active_release,
            backend_factory=backend_factory,
            scope_resolver=fixture_scope_resolver(self.subject_grants, self.credential_scopes),
        )
        orchestrator = Orchestrator(
            metric_resolver=DeferredDependency("metric_resolver"),
            knowledge_retriever=DeferredDependency("knowledge_retriever"),
            structured_query_tier=StructuredQueryTier(strategies=[strategy]),
        )
        deps = LocalQueryServeDeps(
            validator=_AdmittedValidator(self.validator),
            identity_provider_factory=lambda: _AdmittedIdentityProvider(self.provider),
            authorization_service_factory=self.cedar,
            orchestrator=orchestrator,
            executor=ThreadPoolExecutor(max_workers=2, thread_name_prefix="coa-sdm-sql-test"),
            request_timeout_s=10.0,
            query_budget_s=query_budget_s,
            allowed_clients=ALLOWED_CLIENTS,
            audit_sink=self.audit.append,
        )
        self.app = SqlServeApp(
            deps,
            allowed_hosts=loopback_allowed_hosts("127.0.0.1", SERVE_PORT),
            coordinator=trust.coordinator,
            source_id=SRC,
            model_code=CODE,
            approved_table=str(trust.entry["table"]),
        )

    def _probe_factory(self, bearer_header: str, namespace: str) -> ControlledProbe:
        probe = ControlledProbe(bearer_header, namespace, self)
        self.probes.append(probe)
        return probe

    def _active_release(self) -> str | None:
        """The deployment's active release, as the verified readiness record reports it."""
        record = self.trust.coordinator.verify(NS, SRC, CODE)
        return str(record["fingerprint"]["release"])

    def revoke_probes(self) -> None:
        """Revoke every probe built so far — a mid-flight withdrawal."""
        for probe in self.probes:
            probe.revoked = True


async def post_invoke(
    stack: ServeStack,
    payload: dict[str, Any],
    *,
    token: str | None = TEST_TOKEN_VALUE,
) -> httpx.Response:
    """One /invoke request against the in-process app; headers as the transport sees them."""
    headers: dict[str, str] = {"host": f"127.0.0.1:{SERVE_PORT}"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    transport = httpx.ASGITransport(app=stack.app)
    async with httpx.AsyncClient(transport=transport, base_url=SERVE_ORIGIN) as client:
        return await client.post("/invoke", json=payload, headers=headers)


def sql_payload(
    query: str = "按物料明细列出材料需求",
    *,
    namespace: str = NS,
    options: dict[str, Any] | None = None,
    drop_options: tuple[str, ...] = (),
    profile: Any = None,
) -> dict[str, Any]:
    """The payload shape the MCP execute_query forwards for a pinned SQL request."""
    resolved = {"strategy": "nl_to_sql", "tierOverride": 2, "mode": "standard"}
    resolved.update(options or {})
    for key in drop_options:
        resolved.pop(key, None)
    payload: dict[str, Any] = {"query": query, "namespace": namespace, "options": resolved}
    if profile is not None:
        payload["profile"] = profile
    return payload


def serve_body(response: httpx.Response) -> dict[str, Any]:
    """The JSON body every /invoke answer carries (controlled errors ride HTTP 200)."""
    assert response.status_code == 200, response.text
    return response.json()


def refusal_body(response: httpx.Response) -> dict[str, Any]:
    """The controlled error envelope: a >=400 statusCode inside an HTTP 200 body."""
    body = serve_body(response)
    assert isinstance(body.get("statusCode"), int) and body["statusCode"] >= 400, body
    return body


def stage_outcomes(stack: ServeStack) -> list[tuple[str | None, str | None]]:
    """The audit trail this stack recorded, as (outcome, stage) pairs."""
    return [(record.get("outcome"), record.get("stage")) for record in stack.audit]


class ServeBackedClient:
    """A ``QueryInvokeClient`` over the in-process SqlServeApp, recording payloads.

    Same protocol as the production client: ``invoke(payload, bearer_token)``
    returns the serve body verbatim, and a non-200 answer — the serve's
    admission-stage denial rides the HTTP status, not a controlled 200 body —
    maps onto the production client's caller-safe 503, so ``_raise_for_cm_error``
    and the dispatch error mapping see exactly what they see over the wire.
    """

    def __init__(self, stack: ServeStack) -> None:
        self.stack = stack
        self.payloads: list[dict[str, Any]] = []
        self.token_lengths: list[int] = []

    async def invoke(
        self, payload: dict[str, Any], bearer_token: str, *, runtime_session_id: str | None = None
    ) -> dict:
        self.payloads.append(payload)
        self.token_lengths.append(len(bearer_token))
        response = await post_invoke(self.stack, payload, token=bearer_token.removeprefix("Bearer "))
        if response.status_code != 200:
            raise ContextManagerError(503, "The service is unavailable.")
        body = response.json()
        if not isinstance(body, dict):
            raise ContextManagerError(502, "The service is unavailable.")
        return body


def run(coro: Any) -> Any:
    """Run one coroutine for tests that prefer the sync style."""
    return asyncio.run(coro)


# -- MCP route helpers (shared by the route/pages/shutdown suites) --------------

MCP_QUESTION = "按物料明细列出材料需求"


class RouteStubValidator:
    """Accepts any bearer and records the header; the serve's own validator judges again."""

    def __init__(self) -> None:
        self.calls: list[str | None] = []

    def validate(self, header: str | None, *, allowed_clients: frozenset[str] | None = None) -> object:
        self.calls.append(header)
        return object()


class RouteStubProvider:
    """The extension-side identity: one principal, no token domain restriction."""

    def resolve(self, token: object) -> RequestIdentity:
        return RequestIdentity(principal=PrincipalIdentity(user_id="alice"), namespaces=None)


class RouteStubService:
    """The extension-side Cedar: allow every judged action."""

    def require(self, identity: object, action: str, domain: str, **kwargs: object) -> Decision:
        return Decision(code="ALLOWED", allowed=True, global_roles=[], resource_roles=[])


class RecordingContext:
    """A request context recording the lifecycle notifications the handler emits."""

    def __init__(self, token: str = TEST_TOKEN_VALUE) -> None:
        request = type("R", (), {"headers": {"authorization": f"Bearer {token}"}})()
        self.request_context = type("RC", (), {"request": request})()
        self.notifications: list[tuple[float | None, str]] = []

    async def report_progress(self, progress: float, message: str | None = None) -> None:
        self.notifications.append((progress, message or ""))

    async def info(self, message: str) -> None:
        self.notifications.append((None, message))

    async def debug(self, message: str) -> None:
        self.notifications.append((None, message))


@pytest.fixture()
def reset_dispatch() -> Iterator[None]:
    yield
    backend_dispatch.reset_selector()
    backend_extension._STATE = None


@pytest.fixture()
def no_native_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> object:
        raise AssertionError("the native default client must never run for a routed SQL request")

    monkeypatch.setattr(server, "_get_cm_client", refuse)


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    recording: list[dict[str, Any]] = []

    def record(caller: Any, tool: str, namespace: str | None, **kwargs: Any) -> None:
        recording.append({"tool": tool, "namespace": namespace, "user_id": caller.user_id, **kwargs})

    monkeypatch.setattr(server, "log_tool_invocation", record)
    return recording


def install_sql_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, client: ServeBackedClient, *, namespaces: str = NS
) -> None:
    """The original registration point; the extension's identity stack is stubbed."""
    for name in (
        "SCL_MCPX_OIDC_CONFIG",
        "SCL_MCPX_TRUST_CONFIG",
        "SCL_MCPX_STATE_DIR",
        "SCL_MCPX_SQL_ENDPOINT",
        "SCL_MCPX_SQL_NAMESPACES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COA_AUTH_ENDPOINT", "http://127.0.0.1:8123")
    monkeypatch.setenv("COA_AUTH_ENDPOINT_PORT", "8123")
    monkeypatch.setenv("COA_AUTH_REGION", "us-east-1")
    monkeypatch.setenv("COA_AUTH_ROLES_TABLE", "Roles")
    monkeypatch.setenv("COA_AUTH_RRM_TABLE", "RRM")
    monkeypatch.setenv("COA_AUTH_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("COA_AUTH_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("COA_VS01_READER_USER", "reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "pw")
    monkeypatch.setattr(
        backend_extension, "build_http_identity", lambda **kwargs: (RouteStubValidator(), lambda: RouteStubProvider())
    )
    monkeypatch.setattr(backend_extension, "build_explicit_service", lambda endpoint: RouteStubService())
    (tmp_path / "state").mkdir(exist_ok=True)
    config = MCPConfig(
        mcpx_oidc_config=Path("/tmp/coa-mcpx/oidc.json"),
        mcpx_trust_config=Path("/tmp/coa-mcpx/trust.json"),
        mcpx_state_dir=tmp_path / "state",
        mcpx_sql_endpoint="http://127.0.0.1:8903/invoke",
        mcpx_sql_namespaces=namespaces,
    )
    assert backend_extension.install(config, query_client_factory=lambda: client) is True


def serving_stack(tmp_path: Path) -> tuple[Any, ServeStack]:
    """A fixture server with the standard 501-row snapshot and its activated serve."""
    loopback = fixture_server()
    trust = TrustState(tmp_path, loopback.endpoint)
    activated(trust)
    return loopback, ServeStack(trust, loopback)


async def run_query(ctx: RecordingContext, question: str = MCP_QUESTION, namespace: str = NS, **kwargs: Any) -> Any:
    """One native query tool call with the pinned SQL matrix."""
    base: dict[str, Any] = {"strategy": "nl_to_sql", "tierOverride": 2, "mode": "standard"}
    base.update(kwargs)
    return await server.query(ctx, question, namespace, **base)


def activated(trust: TrustState) -> dict[str, Any]:
    """Activate the fixture model and return the published readiness record."""
    return trust.coordinator.activate(NS, SRC, CODE)


DETAIL_TYPES = {"materials_name": "Utf8", "copy_cnt": "Int64", "material_necessity": "Boolean"}


def canned_detail(rows: int) -> list[dict[str, Any]]:
    """The SDM-computed detail projection over the first ``rows`` snapshot rows."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(rows)]


def attach_canned_sql(server: QueryFixtureServer, *, rows: int = 501) -> SqlFixtureService:
    """A canned SQL service answering the standard detail projection on ``server``.

    VS-SDM-014 — the serve's execution route submits whole approved plans to
    the formal SQL path; every stack-backed suite reads its delivery answers
    from this service and can override ``respond_default`` per test.
    """
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, canned_detail(rows), types=DETAIL_TYPES))
    service.attach(server)
    server.sql_service = service  # type: ignore[attr-defined]
    return service


def fixture_server(rows: int = 501) -> QueryFixtureServer:
    """A fixture server carrying the standard snapshot and its canned SQL service."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(rows)
    attach_canned_sql(server, rows=rows)
    return server
