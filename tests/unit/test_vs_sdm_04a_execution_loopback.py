# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04A tasks 2.1-2.3 — the executed approval loopback.

The executor's approve step re-checks the recorded binding candidate before
any business read: identity and version against the discovery manifest, the
immutable snapshot reference, the approved key inside the published contract
and inside this request's credential and grant, and the candidate release
being the deployment's active one. VS-SDM-014 removed the paged read, so the
composite key no longer gates SQL execution: an approval key outside the
contract, an empty key or a credential without the key columns submit the
approved plan once, the caller's ORDER BY — not the candidate's key order — is
the submitted order, and no model rowset page is read. The full 501-row
acceptance questions run end to end over the real publish chain: discovery
records the snapshot, publish records the candidate citing it, and losing
activation after the SQL result arrived stops delivery.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("RESOURCE_PREFIX", "vs")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")

# isort: off

import vs_sdm_03_harness as harness  # noqa: E402
from vs_sdm_03_harness import (  # noqa: E402
    CODE,
    MATERIAL_ROWS,
    MODEL_VERSION,
    ONTOLOGY_PREFIX,
    TABLE_ID,
    TABLE_NAME,
    TARGET_TABLE,
)

# isort: on

from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, verify_keys  # noqa: E402
from sdm_connector.binding_workflow import BindingWorkflow, NativeSources, plan_foreign_keys  # noqa: E402
from sdm_connector.query_executor import SdmExecutionFailed, SdmExecutionRefused  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402
from vs_sdm_04_harness import (  # noqa: E402
    AGGREGATE_SQL,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    SRC,
    QueryFixtureServer,
    SqlFixtureService,
    build_rowset,
    make_context,
    make_executor,
    sql_envelope,
)

MATTER_TABLE_ID = f"{harness.DATABASE}.{TARGET_TABLE}"
OUTBOUND_VERIFIED = {"column": "matter_id", "targetTable": TARGET_TABLE, "targetColumn": "id", "status": "VERIFIED"}
KNOWN_TARGETS = {TARGET_TABLE: ("id", "name")}

SEED_TURTLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://coa.local/sdm/> a owl:Ontology ; rdfs:label "sdm seed baseline" .
<http://coa.local/sdm/SeedPlaceHolder> a owl:Class ; rdfs:label "SeedPlaceHolder" .
"""


def _evidence() -> Any:
    from vs_sdm_03_harness import GRANULARITY, VISIBLE_COLUMNS
    from vs_sdm_03_harness import MODEL_VERSION as PUBLISH_VERSION

    return verify_keys(
        ("id", "materials_id"),
        MATERIAL_ROWS,
        visible_columns=VISIBLE_COLUMNS,
        hub_field="id",
        model_version=PUBLISH_VERSION,
        granularity=GRANULARITY,
        evidence_source=SDM_KEY_ATTESTATION,
    )


def _publish_chain(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The real 02+03 chain: discovery snapshot, approval, recorded candidate."""
    from sdm_connector.binding_manifest import BindingManifest as Manifest

    with harness.binding_stack(monkeypatch, tmp_path) as stack:
        workflow = BindingWorkflow(NativeSources(stack.sources_handler.handler))
        evidence = _evidence()
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id=TABLE_ID, evidence=evidence)
        workflow.register_foreign_keys(
            namespace_id=NS,
            source_id=SRC,
            table_id=TABLE_ID,
            plan=plan_foreign_keys(
                {"outbound": [OUTBOUND_VERIFIED], "inbound": []}, table_name=TABLE_NAME, known_targets=KNOWN_TARGETS
            ),
        )
        harness.approve_table(stack, TABLE_ID)
        harness.approve_table(stack, MATTER_TABLE_ID)
        domain = harness.AcceptanceDomain(tmp_path / "acceptance")
        domain.seed_active_release("baseline", SEED_TURTLE)
        manifest = Manifest(tmp_path / "binding-manifest.json")
        candidate = workflow.publish_candidate(
            namespace_id=NS,
            source_id=SRC,
            code=CODE,
            table_name=TABLE_NAME,
            evidence=evidence,
            rows=MATERIAL_ROWS,
            ontology_prefix=ONTOLOGY_PREFIX,
            catalog_reader=harness.ApprovedCatalogReader(stack),
            inducer=harness.InProcessInducer(),
            deployer=domain,
            manifest=manifest,
            snapshot=harness.discovery_snapshot(tmp_path / "manifest.json"),
        )
        return {
            "stack": stack,
            "domain": domain,
            "candidate": candidate,
            "recorded": manifest.candidate(NS, SRC, CODE),
            "manifest_entry": VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, CODE),
        }


def _loopback(chain: dict[str, Any], rows: int = 501) -> tuple[QueryFixtureServer, dict[str, Any]]:
    """A rowset server plus the activation pointer the approval must follow."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(rows)
    return server, {"active": None}


def _row_reads(server: QueryFixtureServer) -> int:
    return len(server.business_requests())


def _canned_detail(server: QueryFixtureServer, rows: int = 1) -> SqlFixtureService:
    """A SQL service answering the detail projection over ``rows`` snapshot rows."""
    service = SqlFixtureService()
    service.respond_default(
        200,
        sql_envelope(
            DETAIL_COLUMNS, [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(rows)]
        ),
    )
    service.attach(server)
    return service


@pytest.mark.asyncio
async def test_an_approval_without_the_snapshot_reference_refuses(tmp_path: Any) -> None:
    """A candidate that cites no discovery digest is not an executable approval."""
    server = QueryFixtureServer()
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "discoveryDigest": ""}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "missing-approval-reference"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_an_approval_citing_a_drifted_snapshot_refuses(tmp_path: Any) -> None:
    """An approval recorded against another checksum of this version refuses."""
    server = QueryFixtureServer()
    from vs_sdm_04_harness import build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    from vs_sdm_04_harness import build_binding_candidate

    candidate = {**build_binding_candidate(entry), "discoveryDigest": "e" * 64}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "approval-reference-drift"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_an_approval_from_another_scope_or_version_refuses(tmp_path: Any) -> None:
    """Cross-source, cross-namespace and version-drifted approvals all refuse."""
    server = QueryFixtureServer()
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    base = build_binding_candidate(entry)
    for field, value in (("sourceId", "other-source"), ("namespaceId", "other-ns"), ("code", "other-model")):
        executor = make_executor(server, make_context(server.endpoint), binding_candidate={**base, field: value})
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == "approval-source-mismatch", field
    executor = make_executor(server, make_context(server.endpoint), binding_candidate={**base, "modelVersion": "v2"})
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "approval-version-mismatch"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_an_approval_key_outside_the_contract_no_longer_gates_sql(tmp_path: Any) -> None:
    """An approval key reaching unpublished columns was a paging-only premise (014)."""
    server = QueryFixtureServer()
    service = _canned_detail(server, rows=2)
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": ["id", "s3cret_internal"]}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert result.row_count == 2
    assert len(service.requests) == 1  # the approved plan went once to the SQL service
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_no_recorded_approval_refuses_but_an_empty_key_no_longer_gates_sql(tmp_path: Any) -> None:
    """No recorded approval refuses; an empty key only mattered for paging (014)."""
    server = QueryFixtureServer()
    service = _canned_detail(server, rows=1)
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=None)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "no-approved-binding"
    assert service.requests == [] and _row_reads(server) == 0
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": []}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert result.row_count == 1 and len(service.requests) == 1
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_a_credential_without_the_key_columns_still_executes_sql(tmp_path: Any) -> None:
    """The key columns order a pushed-down statement no more; the scope proof stays."""
    server = QueryFixtureServer()
    service = _canned_detail(server, rows=1)
    context = make_context(
        server.endpoint,
        authorized=("id", "materials_id", "materials_name", "copy_cnt", "material_necessity"),
        scope=("id", "materials_name", "copy_cnt", "material_necessity"),
    )
    executor = make_executor(server, context)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert result.row_count == 1 and len(service.requests) == 1
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_the_submission_keeps_the_caller_order_not_the_candidate_key(tmp_path: Any) -> None:
    """The submitted order is the caller's ORDER BY; the candidate key orders nothing."""
    server = QueryFixtureServer()
    service = _canned_detail(server, rows=501)
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": ["materials_id", "id"]}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert result.row_count == 501
    assert (
        service.requests[0]["statement"]
        == f"SELECT materials_name, copy_cnt, material_necessity FROM {CODE} ORDER BY id"
    )
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_an_unactivated_release_refuses_before_any_read(tmp_path: Any) -> None:
    """No active release, another release and an unreadable pointer all refuse."""
    server = QueryFixtureServer()
    for reader, reason in (
        (lambda: None, "not-activated"),
        (lambda: "S00017H-v4", "not-activated"),
        (lambda: (_ for _ in ()).throw(RuntimeError("control state down")), "activation-unreadable"),
    ):
        executor = make_executor(server, make_context(server.endpoint), activation_reader=reader)
        with pytest.raises(SdmExecutionRefused) as refused:
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
        assert refused.value.reason == reason
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_the_recorded_approval_serves_the_acceptance_questions_end_to_end(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery, approval and execution agree on one snapshot; questions answer.

    The 02 scan records the immutable snapshot, the 03 publish records the
    candidate citing its digest, and the 04 executor re-checks that citation,
    the identity, the composite key and the active release before reading.
    Before activation nothing is read; after activation the detail question
    returns the full 501-row rowset with its duplicate pair and the aggregate
    counts 500 type-A and one type-B row; losing activation mid-read stops
    the delivery and the next request reads nothing.
    """
    chain = _publish_chain(tmp_path, monkeypatch)
    recorded = chain["recorded"]
    assert recorded is not None
    assert recorded["discoveryDigest"] == chain["manifest_entry"]["contractDigest"]
    assert recorded["modelVersion"] == MODEL_VERSION
    assert recorded["primaryKey"] == ["id", "materials_id"]

    server, pointer = _loopback(chain)
    service = _canned_detail(server, rows=501)
    service.respond_for(
        f"SELECT materials_type, COUNT(*) AS material_count FROM {CODE} "
        "GROUP BY materials_type ORDER BY material_count DESC NULLS LAST, materials_type",
        sql_envelope(
            ("materials_type", "material_count"),
            [{"materials_type": "A", "material_count": 500}, {"materials_type": "B", "material_count": 1}],
            types={"materials_type": "Utf8", "material_count": "Int64"},
        ),
    )
    reads = _row_reads(server)

    def probe() -> None:
        if pointer["active"] != recorded["release"]:
            raise PermissionError("activation withdrawn")

    credential_columns = tuple(column for column in recorded["approvedColumns"] if column != "matter_id")
    executor = make_executor(
        server,
        make_context(server.endpoint, authorized=credential_columns, probe=probe),  # type: ignore[arg-type]
        manifest_entry=chain["manifest_entry"],
        binding_candidate=recorded,
        activation_reader=lambda: pointer["active"],
    )

    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert refused.value.reason == "not-activated"
    assert _row_reads(server) == reads and service.requests == []

    chain["domain"].activate(recorded["release"], expected_seq=1)
    pointer["active"] = recorded["release"]

    detail = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert detail.row_count == 501
    assert detail.truncated is False
    names = [row["materials_name"] for row in detail.rows]
    assert names.count("材料-0010") == 2
    aggregate = await executor.execute(AGGREGATE_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert aggregate.rows == [
        {GROUP_COLUMN: "A", "material_count": 500},
        {GROUP_COLUMN: "B", "material_count": 1},
    ]
    assert len(service.requests) == 2  # one submission per approved plan, zero rowset pages
    for request in service.requests:
        assert request["participants"] == [
            {"code": CODE, "publishedVersion": MODEL_VERSION, "snapshot": "batch-2026-12-26"}
        ]
    assert _row_reads(server) == reads

    def deactivate_after_submission() -> None:
        pointer["active"] = None

    service.on_submit = deactivate_after_submission
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert failed.value.reason == "revoked"  # the result arrived after activation was withdrawn
    service.on_submit = None
    submitted = len(service.requests)

    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert refused.value.reason == "not-activated"
    assert len(service.requests) == submitted and _row_reads(server) == reads
    server.close()
