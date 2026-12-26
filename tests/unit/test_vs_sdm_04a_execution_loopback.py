# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04A tasks 2.1-2.3 — the executed approval loopback.

The executor's approve step re-checks the recorded binding candidate before
any business read: identity and version against the discovery manifest, the
immutable snapshot reference, the approved key inside the published contract
and inside this request's credential and grant, and the candidate release
being the deployment's active one. The paged read runs on the candidate's
composite key order — the Hub declaration alone cannot establish it — and the
full 501-row acceptance questions run end to end over the real publish chain:
discovery records the snapshot, publish records the candidate citing it, and
losing activation mid-read stops delivery.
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
    DETAIL_SQL,
    GROUP_COLUMN,
    NS,
    SRC,
    QueryFixtureServer,
    build_rowset,
    make_context,
    make_executor,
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
async def test_an_approval_key_outside_the_contract_refuses(tmp_path: Any) -> None:
    """An approved key reaching unpublished columns cannot back the page order."""
    server = QueryFixtureServer()
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": ["id", "s3cret_internal"]}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "approval-key-out-of-contract"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_the_hub_cannot_self_certify_the_page_order(tmp_path: Any) -> None:
    """With no recorded approval, or no approved key, nothing may be read."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=None)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "no-approved-binding"
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": []}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "no-approved-order-key"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_a_credential_without_the_key_columns_refuses_the_page_order(tmp_path: Any) -> None:
    """A grant covering the keys cannot help a credential that does not reach them."""
    server = QueryFixtureServer()
    context = make_context(
        server.endpoint,
        authorized=("id", "materials_id", "materials_name", "copy_cnt", "material_necessity"),
        scope=("id", "materials_name", "copy_cnt", "material_necessity"),
    )
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert refused.value.reason == "order-key-out-of-scope"
    assert _row_reads(server) == 0
    server.close()


@pytest.mark.asyncio
async def test_the_page_order_follows_the_approved_composite_key(tmp_path: Any) -> None:
    """The sort sent to the wire is the candidate's key order, not the Hub's."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    server.httpd.expected_sort = "materials_id:asc,id:asc"
    from vs_sdm_04_harness import build_binding_candidate, build_manifest_entry

    entry = build_manifest_entry(server.endpoint)
    candidate = {**build_binding_candidate(entry), "primaryKey": ["materials_id", "id"]}
    executor = make_executor(server, make_context(server.endpoint), binding_candidate=candidate)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert result.row_count == 501
    for request in server.business_requests():
        assert request["params"]["sort"] == "materials_id:asc,id:asc"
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
    assert _row_reads(server) == reads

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
    for request in server.business_requests()[reads:]:
        assert request["params"]["sort"] == "id:asc,materials_id:asc"
        assert request["params"]["batch"] == "batch-2026-12-26"

    reads = _row_reads(server)

    def deactivate_after_first_page(page: int) -> None:
        if page == 1:
            pointer["active"] = None

    server.httpd.on_page_served = deactivate_after_first_page
    with pytest.raises(SdmExecutionFailed) as failed:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert failed.value.reason == "revoked"
    server.httpd.on_page_served = None
    reads = _row_reads(server)

    with pytest.raises(SdmExecutionRefused) as refused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert refused.value.reason == "not-activated"
    assert _row_reads(server) == reads
    server.close()
