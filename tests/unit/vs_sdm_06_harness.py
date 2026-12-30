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

VS-SDM-014 — the serve's execution route is the whole-plan pushdown backend:
one SQL submission per approved plan to the canned :class:`SqlFixtureService`
on the formal SQL path, both participants echoed back, zero model rowset
reads. Fault injection (502, echo drift, slow submission, revocation timing)
lives on the service and the probes, not on page readers or sessions.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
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
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.readiness import (  # noqa: E402
    READY_FLAG_FIELD,
    ActivationCoordinator,
    ReadinessRecordStore,
)
from sdm_connector.registry import ConnectorRegistry  # noqa: E402
from sdm_connector.sql_pushdown import SdmPushdownEngine  # noqa: E402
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
    QUERY_REF,
    SRC,
    TABLE,
    QueryFixtureServer,
    SqlFixtureService,
    build_binding,
    build_manifest_entry,
    make_protocol_reader,
    make_sql_client,
    sql_envelope,
)
from vs_sdm_05_harness import (  # noqa: E402
    ALLOWED_CLIENTS,
    APPROVED_COLUMNS,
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
JOIN_BOTH_COUNTS_SQL = (
    f"SELECT r.materials_id, count(*) AS row_cnt, count(m.id) AS matched_cnt FROM {DATABASE}.{TABLE} r "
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


def build_primary_rowset() -> list[dict[str, Any]]:
    """The synthetic requirement snapshot behind the canned join answers.

    Two matters only: ``M-0001`` (the matched side) and ``M-0002`` (the
    null side). This rowset plus ``build_companion_rowset`` is the whole
    per-model baseline the federated deliveries are compared against.
    """
    return [
        {"id": 1, "materials_id": "M-0001"},
        {"id": 2, "materials_id": "M-0002"},
    ]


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
        "primaryKey": ("id",),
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
            "queryPath": f"/api/v1/semantic/{COMPANION_TABLE}/query",
        },
    }


def respond_join_inner(service: SqlFixtureService) -> None:
    """The canned INNER JOIN answer: both P-0001/P-0002 rows ride M-0001."""
    service.respond_default(
        200,
        sql_envelope(
            ("id", "materials_id", "materials_name"),
            [
                {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
                {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
            ],
        ),
    )


def respond_join_left(service: SqlFixtureService) -> None:
    """The canned LEFT JOIN answer: M-0002 stays unmatched with null companion columns."""
    service.respond_default(
        200,
        sql_envelope(
            ("id", "materials_id", "materials_name"),
            [
                {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
                {"id": 1, "materials_id": "M-0001", "materials_name": "螺栓"},
                {"id": 2, "materials_id": "M-0002", "materials_name": None},
            ],
        ),
    )


def respond_join_count(service: SqlFixtureService) -> None:
    """The canned grouped count answer: M-0001 counts 2, M-0002 counts 0."""
    service.respond_default(
        200,
        sql_envelope(
            ("materials_id", "material_cnt"),
            [{"materials_id": "M-0001", "material_cnt": 2}, {"materials_id": "M-0002", "material_cnt": 0}],
        ),
    )


class CountingPushdown(SdmPushdownEngine):
    """The real engine plus a release counter the lifecycle assertions read."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


class BackendTracker:
    """A backend factory recording every engine it created and its closure."""

    def __init__(self, server: QueryFixtureServer) -> None:
        self.engines: list[CountingPushdown] = []
        self._client = make_sql_client(server)

    def __call__(self) -> CountingPushdown:
        engine = CountingPushdown(client=self._client)
        self.engines.append(engine)
        return engine

    @property
    def all_closed(self) -> bool:
        return all(engine.closed == 1 for engine in self.engines)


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
        federation: bool = True,
        query_budget_s: float = 30.0,
        snapshot_basis: str = SNAPSHOT_BASIS,
        audit: list[dict[str, Any]] | None = None,
        backend_factory: Any | None = None,
        service: SqlFixtureService | None = None,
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
        self.service = service if service is not None else SqlFixtureService()
        self.service.attach(server)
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

        if backend_factory is None:
            client = make_sql_client(server)
            backend_factory = lambda: SdmPushdownEngine(client=client)  # noqa: E731 — one backend per execution
        strategy = SdmSqlStrategy(
            sql_generator=self.writer,
            firewall=SQLFirewall(cedar_authorizer=NullCedarAuthorizer()),
            binding=build_binding(server.endpoint),
            manifest_entry=trust.entry,
            protocol_reader=make_protocol_reader(server, self.resolutions),
            snapshot_basis=snapshot_basis,
            probe_factory=self._probe_factory,
            activation_reader=self._active_release,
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
    """A fixture server with the canned SQL service and its activated federated serve."""
    loopback = QueryFixtureServer()
    companion_only = kwargs.pop("companion", None)
    trust = FederationTrust(tmp_path, loopback.endpoint)
    trust.activate(**({"companion": companion_only} if companion_only is not None else {}))
    stack = FederationServeStack(trust, loopback, writer=writer or StubSqlWriter(), **kwargs)
    return loopback, stack
