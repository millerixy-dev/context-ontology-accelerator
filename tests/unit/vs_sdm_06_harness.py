# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-06 harness: the federated SQL serve over the 04 fixture contract.

The serve stack mirrors :mod:`vs_sdm_05_harness` — same admission stubs, the
same real file-backed trust stores — with one more discovered model
(``S00018M`` over ``item_material``) and the EP6 federation assembly wired in.
The primary model stays the desensitized S00017H contract the earlier slices
discovered; its binding candidate carries the 05 harness's verified relation
``materials_id -> item_material.id``. The companion's candidate declares the
mirror relation ``materials_id -> item_material_requirement.materials_id``,
which is the approved relation the tested joins need — either direction alone
would prove a join pair, and here only the mirror one matches ``ON``.

Page reads run over a stub reader with canned per-path rowsets (the synthetic
matter/material snapshot), so fault injection (502, revocation timing) is
deterministic; sessions run through a recording wrapper over the real
``LocalSqlEngine`` so every ``register`` and ``close`` is observable.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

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

from coa_mcp.local_query_serve import _AdmittedIdentityProvider, _AdmittedValidator  # noqa: E402
from coa_serve.local_query_app import LocalQueryServeDeps, loopback_allowed_hosts  # noqa: E402
from coa_serve.local_serve import DeferredDependency  # noqa: E402
from coa_serve.orchestrator import Orchestrator  # noqa: E402
from coa_serve.tier2.cedar_authorizer import NullCedarAuthorizer  # noqa: E402
from coa_serve.tier2.sql_firewall import SQLFirewall  # noqa: E402
from coa_serve.tier2.strategy import StructuredQueryTier  # noqa: E402
from sdm_connector.api_client import SdmApiError  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.credentials import SdmCredentialResolver  # noqa: E402
from sdm_connector.readiness import (  # noqa: E402
    READY_FLAG_FIELD,
    ActivationCoordinator,
    ReadinessRecordStore,
)
from sdm_connector.registry import ConnectorRegistry  # noqa: E402
from sdm_connector.sql_engine import LocalSqlEngine  # noqa: E402
from sdm_connector.sql_serve import (  # noqa: E402
    FederatedAssembly,
    FederatedModel,
    SdmSqlStrategy,
    SqlServeApp,
)
from sdm_connector.version_manifest import VersionManifest, contract_digest  # noqa: E402

# The 04 harness pins the fixture contract the serve reads through; the 05
# harness carries the serve stubs and the verified primary candidate this
# slice reuses unchanged.
from vs_sdm_04_harness import (  # noqa: E402
    ARN,
    CODE,
    DATABASE,
    METADATA_REF,
    NS,
    QUERY_PATH,
    QUERY_REF,
    QUERY_VALUE,
    SRC,
    TABLE,
    QueryFixtureServer,
    build_binding,
    build_manifest_entry,
    build_rowset,
    make_protocol_reader,
)
from vs_sdm_05_harness import (  # noqa: E402
    ALLOWED_CLIENTS,
    APPROVED_COLUMNS,
    CREDENTIAL_ENV,
    ONTOLOGY_PREFIX,
    PROPOSAL_ID,
    SERVE_PORT,
    SNAPSHOT_BASIS,
    STRUCTURAL_FINGERPRINT,
    SUBJECT_TEMPLATE,
    TEST_SUBJECT,
    ControlledProbe,
    StubCedar,
    StubIdentityProvider,
    StubSqlWriter,
    StubValidator,
    build_candidate,
    fixture_credential,
    fixture_grant,
    fixture_scope_resolver,
)

pytestmark = pytest.mark.unit

COMPANION_CODE = "S00018M"
COMPANION_TABLE = "item_material"
COMPANION_QUERY_PATH = "/api/v1/semantic/item_material/query"
COMPANION_VERSION = "v1"
COMPANION_RELEASE = "S00018M-v1"
COMPANION_CHECKSUM = "sha256:" + "b" * 64
COMPANION_COLUMN_SPECS = (
    ("id", "VARCHAR"),
    ("materials_id", "VARCHAR"),
    ("materials_name", "VARCHAR"),
    ("warehouse_code", "VARCHAR"),
)
COMPANION_APPROVED = ("id", "materials_id", "materials_name")
COMPANION_ORDER_KEYS = ("id",)

PRIMARY_JOIN_COLUMN = "materials_id"
COMPANION_JOIN_COLUMN = "materials_id"

JOIN_INNER_SQL = (
    f"SELECT r.id, r.materials_id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.id"
)
JOIN_LEFT_SQL = (
    f"SELECT r.id, r.materials_id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"LEFT JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id "
    f"ORDER BY r.id, m.id"
)
JOIN_COUNT_SQL = (
    f"SELECT r.materials_id, count(m.id) AS material_cnt FROM {DATABASE}.{TABLE} r "
    f"LEFT JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id "
    f"GROUP BY r.materials_id ORDER BY r.materials_id"
)
JOIN_NO_FK_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_name ORDER BY r.id"
)
JOIN_CROSS_DB_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN other_db.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.id"
)
JOIN_UNKNOWN_SQL = (
    f"SELECT r.id, s.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.item_supplier s ON r.materials_id = s.materials_id ORDER BY r.id"
)
JOIN_CARTESIAN_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r, {DATABASE}.{COMPANION_TABLE} m "
    f"WHERE r.materials_id = m.materials_id ORDER BY r.id"
)
JOIN_STAR_SQL = (
    f"SELECT * FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.id"
)
JOIN_UNQUALIFIED_ON_SQL = (
    f"SELECT r.id, m.materials_name FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = materials_id ORDER BY r.id"
)
JOIN_UNAUTHORIZED_SQL = (
    f"SELECT r.id, m.warehouse_code FROM {DATABASE}.{TABLE} r "
    f"JOIN {DATABASE}.{COMPANION_TABLE} m ON r.materials_id = m.materials_id ORDER BY r.id"
)


def build_companion_rowset() -> list[dict[str, Any]]:
    """The synthetic material snapshot: two batches of the same material.

    Matter ``M-0001`` carries two material rows whose business values repeat
    (the multiplicity probe); matter ``M-0002`` carries none (the null-side
    probe). The order key ``id`` stays unique across the rowset.
    """
    return [
        {"id": "P-0001", "materials_id": "M-0001", "materials_name": "螺栓", "warehouse_code": "WH01"},
        {"id": "P-0002", "materials_id": "M-0001", "materials_name": "螺栓", "warehouse_code": "WH02"},
    ]


def default_rowsets() -> dict[str, list[dict[str, Any]]]:
    """The canned rowsets both stub page readers serve, keyed by query path."""
    return {QUERY_PATH: build_rowset(2), COMPANION_QUERY_PATH: build_companion_rowset()}


def build_companion_entry() -> dict[str, Any]:
    """The version-manifest entry for the companion model's published contract."""
    entry = {
        "namespaceId": NS,
        "sourceId": SRC,
        "modelId": "model-s00018m",
        "viewId": COMPANION_CODE,
        "code": COMPANION_CODE,
        "publishedVersion": COMPANION_VERSION,
        "checksum": COMPANION_CHECKSUM,
        "table": COMPANION_TABLE,
        "granularity": "material-batch",
        "hubField": "materials_id",
        "queryProtocol": companion_protocol()["apiProtocol"],
        "columns": [
            {"ordinal": ordinal, "name": name, "dataType": data_type, "role": "attribute"}
            for ordinal, (name, data_type) in enumerate(COMPANION_COLUMN_SPECS, start=1)
        ],
    }
    entry["contractDigest"] = contract_digest(entry)
    return entry


def build_companion_candidate(entry: dict[str, Any]) -> dict[str, Any]:
    """The companion model's approved candidate, declaring the mirror relation."""
    return {
        "namespaceId": NS,
        "sourceId": SRC,
        "code": COMPANION_CODE,
        "modelVersion": COMPANION_VERSION,
        "tableId": f"{DATABASE}.{COMPANION_TABLE}",
        "discoveryDigest": entry["contractDigest"],
        "primaryKey": list(COMPANION_ORDER_KEYS),
        "foreignKeys": [{"column": COMPANION_JOIN_COLUMN, "refTable": TABLE, "refColumn": PRIMARY_JOIN_COLUMN}],
        "proposalId": PROPOSAL_ID,
        "structuralFingerprint": STRUCTURAL_FINGERPRINT,
        "ontologyPrefix": ONTOLOGY_PREFIX,
        "subjectTemplate": SUBJECT_TEMPLATE,
        "approvedColumns": list(COMPANION_APPROVED),
        "release": COMPANION_RELEASE,
    }


def companion_protocol() -> dict[str, Any]:
    """The companion model's live api-protocol document."""
    return {
        "viewId": COMPANION_CODE,
        "code": COMPANION_CODE,
        "publishedVersion": COMPANION_VERSION,
        "checksum": COMPANION_CHECKSUM,
        "status": "PUBLISHED",
        "apiProtocol": {
            "queryPath": COMPANION_QUERY_PATH,
            "defaultPageSize": 100,
            "maxPageSize": 500,
            "sortRequired": True,
            "pageEndSemantics": "page-returned-rows",
        },
    }


class StubRowReader:
    """A page reader over canned per-path rowsets with fault and probe hooks."""

    def __init__(
        self,
        rowsets: dict[str, list[dict[str, Any]]],
        *,
        fail_on: dict[str, int] | None = None,
        batch_for: dict[str, str] | None = None,
        slow_on: dict[str, float] | None = None,
        columns_for: dict[str, tuple[str, ...]] | None = None,
        on_page_served: Callable[[str, int], None] | None = None,
    ) -> None:
        self.rowsets = rowsets
        self.fail_on = dict(fail_on or {})
        self.batch_for = dict(batch_for or {})
        self.slow_on = dict(slow_on or {})
        self.columns_for = dict(columns_for or {})
        self.on_page_served = on_page_served
        self.requests: list[tuple[str, int, str, str]] = []

    def read_page(self, query_path: str, *, page: int, page_size: int, sort: str, batch: str) -> dict[str, Any]:
        self.requests.append((query_path, page, sort, batch))
        if self.fail_on.get(query_path) == page:
            raise SdmApiError("query", 502, "SDM rejected the request")
        if query_path in self.slow_on:
            time.sleep(self.slow_on[query_path])
        rows = self.rowsets.get(query_path, [])
        allowed = self.columns_for.get(query_path)
        if allowed is not None:
            # The query credential restricts the returned columns before delivery.
            rows = [{key: row[key] for key in allowed if key in row} for row in rows]
        served = rows[(page - 1) * page_size : page * page_size]
        if self.on_page_served is not None:
            self.on_page_served(query_path, page)
        return {
            "version": COMPANION_VERSION if query_path == COMPANION_QUERY_PATH else "v3",
            "checksum": COMPANION_CHECKSUM if query_path == COMPANION_QUERY_PATH else "sha256:primary",
            "batch": self.batch_for.get(query_path, batch),
            "page": page,
            "pageSize": page_size,
            "rows": served,
        }


class RecordingSession:
    """A session wrapper over the real engine, recording register and close."""

    def __init__(self, execute_raises: Exception | None = None) -> None:
        self._engine = LocalSqlEngine()
        self._execute_raises = execute_raises
        self.registered: list[tuple[str, list[tuple[str, str]], int]] = []
        self.executed: list[str] = []
        self.closed = False

    def register(self, relation: str, schema_columns: list[tuple[str, str]], rows: list[dict[str, Any]]) -> None:
        self.registered.append((relation, [(name, data_type) for name, data_type in schema_columns], len(rows)))
        self._engine.register(relation, schema_columns, rows)

    def execute(self, statement: str, *, limit_rows: int, deadline: float | None = None) -> Any:
        self.executed.append(statement)
        if self._execute_raises is not None:
            raise self._execute_raises
        return self._engine.execute(statement, limit_rows=limit_rows, deadline=deadline)

    def close(self) -> None:
        self.closed = True
        self._engine.close()


class RecordingSessionFactory:
    """Hands each execution its own recording session."""

    def __init__(self, execute_raises: Exception | None = None) -> None:
        self._execute_raises = execute_raises
        self.sessions: list[RecordingSession] = []

    def __call__(self) -> RecordingSession:
        session = RecordingSession(execute_raises=self._execute_raises)
        self.sessions.append(session)
        return session

    @property
    def registered_relations(self) -> list[str]:
        return [relation for session in self.sessions for relation, _, _ in session.registered]

    @property
    def all_closed(self) -> bool:
        return all(session.closed for session in self.sessions)


class FederationTrust:
    """One source's file-backed trust state with two discovered models."""

    def __init__(self, tmp_path: Path, endpoint: str) -> None:
        connector: dict[str, Any] = {
            "type": "sdm",
            "arn": ARN,
            "endpoint": endpoint,
            "database": DATABASE,
            "namespaces": [NS],
            "metadataCredentialRef": METADATA_REF,
            "queryCredentialRef": QUERY_REF,
        }
        registry_path = tmp_path / "sdm-connectors.json"
        registry_path.write_text(json.dumps({"connectors": {"sdm-gz": connector}}), encoding="utf-8")
        self.registry = ConnectorRegistry.from_path(registry_path)
        self.versions = VersionManifest(tmp_path / "version-manifest.json")
        self.entry = self.versions.record(build_manifest_entry(endpoint))
        self.companion_entry = self.versions.record(build_companion_entry())
        self.bindings = BindingManifest(tmp_path / "binding-manifest.json")
        self.candidate = self.bindings.record_candidate(build_candidate(self.entry))
        self.companion_candidate = self.bindings.record_candidate(build_companion_candidate(self.companion_entry))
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

    def activate(self, *, companion: bool = True) -> None:
        """Activate both models (or only the primary when ``companion`` is false)."""
        self.coordinator.activate(NS, SRC, CODE)
        if companion:
            self.coordinator.activate(NS, SRC, COMPANION_CODE)


class FederationServeStack:
    """The assembled federated SqlServeApp plus every lever its suites control."""

    def __init__(
        self,
        trust: FederationTrust,
        server: QueryFixtureServer,
        *,
        writer: StubSqlWriter,
        rowsets: dict[str, list[dict[str, Any]]] | None = None,
        fail_on: dict[str, int] | None = None,
        batch_for: dict[str, str] | None = None,
        slow_on: dict[str, float] | None = None,
        columns_for: dict[str, tuple[str, ...]] | None = None,
        on_page_served: Callable[[str, int], None] | None = None,
        federation: bool = True,
        query_budget_s: float = 30.0,
        snapshot_basis: str = SNAPSHOT_BASIS,
        audit: list[dict[str, Any]] | None = None,
        session_factory: RecordingSessionFactory | None = None,
        max_full_rows: int = 50_000,
        backend_factory: Any | None = None,
    ) -> None:
        self.trust = trust
        self.validator = StubValidator()
        self.provider = StubIdentityProvider()
        self.cedar = StubCedar()
        self.writer = writer
        self.resolutions: list[str] = []
        self.audit: list[dict[str, Any]] = audit if audit is not None else []
        self.probes: list[ControlledProbe] = []
        # EP8.1 — one independent evidence record per participant model; the
        # fixture grants the test subject each model's whole approved set.
        self.subject_grants: dict[tuple[str, str, str], dict[str, Any]] = {
            (TEST_SUBJECT, NS, CODE): fixture_grant(APPROVED_COLUMNS),
            (TEST_SUBJECT, NS, COMPANION_CODE): fixture_grant(COMPANION_APPROVED),
        }
        self.credential_scopes: dict[tuple[str, str], dict[str, Any]] = {
            (NS, CODE): fixture_credential(APPROVED_COLUMNS),
            (NS, COMPANION_CODE): fixture_credential(COMPANION_APPROVED),
        }
        self.reader = StubRowReader(
            rowsets or default_rowsets(),
            fail_on=fail_on,
            batch_for=batch_for,
            slow_on=slow_on,
            columns_for=columns_for
            if columns_for is not None
            else {
                QUERY_PATH: APPROVED_COLUMNS,
                COMPANION_QUERY_PATH: COMPANION_APPROVED,
            },
            on_page_served=on_page_served,
        )
        self.session_factory = session_factory or RecordingSessionFactory()
        self.companion_protocol_doc = companion_protocol()

        federation_arg = None
        model_codes = None
        approved_tables = None
        if federation:
            federation_arg = FederatedAssembly(
                primary_candidate_reader=lambda: trust.bindings.candidate(NS, SRC, CODE),
                companions=(
                    FederatedModel(
                        code=COMPANION_CODE,
                        manifest_entry=trust.companion_entry,
                        protocol_reader=lambda: self.companion_protocol_doc,
                        activation_reader=self._companion_release,
                        candidate_reader=lambda: trust.bindings.candidate(NS, SRC, COMPANION_CODE),
                    ),
                ),
            )
            model_codes = (CODE, COMPANION_CODE)
            approved_tables = (str(trust.entry["table"]), COMPANION_TABLE)

        strategy = SdmSqlStrategy(
            sql_generator=self.writer,
            firewall=SQLFirewall(cedar_authorizer=NullCedarAuthorizer()),
            binding=build_binding(server.endpoint),
            manifest_entry=trust.entry,
            protocol_reader=make_protocol_reader(server, self.resolutions),
            credential_resolver=SdmCredentialResolver(environ=dict(CREDENTIAL_ENV)),
            snapshot_basis=snapshot_basis,
            page_reader_factory=self._page_reader_factory,
            probe_factory=self._probe_factory,
            activation_reader=self._active_release,
            session_factory=self.session_factory,
            max_full_rows=max_full_rows,
            federation=federation_arg,
            backend_factory=backend_factory,
            scope_resolver=fixture_scope_resolver(self.subject_grants, self.credential_scopes),
        )
        orchestrator = Orchestrator(
            metric_resolver=DeferredDependency("metric_resolver"),
            knowledge_retriever=DeferredDependency("knowledge_retriever"),
            structured_query_tier=StructuredQueryTier(strategies=[strategy]),
        )
        self.orchestrator = orchestrator
        deps = LocalQueryServeDeps(
            validator=_AdmittedValidator(self.validator),
            identity_provider_factory=lambda: _AdmittedIdentityProvider(self.provider),
            authorization_service_factory=self.cedar,
            orchestrator=orchestrator,
            executor=ThreadPoolExecutor(max_workers=2, thread_name_prefix="coa-sdm-sql-06-test"),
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
            model_codes=model_codes,
            approved_tables=approved_tables,
        )

    def _page_reader_factory(self, bearer: str) -> StubRowReader:
        assert bearer == f"Bearer {QUERY_VALUE}"
        return self.reader

    def _probe_factory(self, bearer_header: str, namespace: str) -> ControlledProbe:
        probe = ControlledProbe(bearer_header, namespace, self)
        self.probes.append(probe)
        return probe

    def _active_release(self) -> str | None:
        record = self.trust.coordinator.verify(NS, SRC, CODE)
        return str(record["fingerprint"]["release"])

    def _companion_release(self) -> str | None:
        record = self.trust.coordinator.verify(NS, SRC, COMPANION_CODE)
        return str(record["fingerprint"]["release"])

    def revoke_probes(self) -> None:
        for probe in self.probes:
            probe.revoked = True


def federation_stack(
    tmp_path: Path, writer: StubSqlWriter | None = None, **kwargs: Any
) -> tuple[QueryFixtureServer, FederationServeStack]:
    """A fixture server with the synthetic snapshot and its activated federated serve."""
    loopback = QueryFixtureServer()
    loopback.httpd.rows = build_rowset(2)
    companion_only = kwargs.pop("companion", None)
    trust = FederationTrust(tmp_path, loopback.endpoint)
    trust.activate(**({"companion": companion_only} if companion_only is not None else {}))
    stack = FederationServeStack(trust, loopback, writer=writer or StubSqlWriter(), **kwargs)
    return loopback, stack
