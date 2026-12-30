# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Approved-catalog projection and review-entry reuse tests (VS-ONTOLOGY-013 tasks 2.1–2.3).

What is pinned:

* the per-source projection reads the approved catalog, the discovery manifest
  and the binding manifest and states exactly what induction may consume —
  eligible models carry the full 014 input contract (viewId, code, logical
  table, model version, SDM release, discovery digest, granularity, ordered
  key and column surface with types, approval references) while catalog-approved
  models without verified key evidence are skipped with their reasons and
  pending tables are absent entirely;
* approval gates send drifted models back to pending: a candidate citing a
  different discovery snapshot or model version, a catalog key pair or column
  surface that moved after the scan (set, order or type) each skip the model —
  the same-version drift that must invalidate old approval;
* relations come only from catalog foreign keys whose own review status is
  APPROVED with both ends eligible; executability is conservative (single
  column pair, matching types, target column the target's ENTIRE approved
  key), everything unprovable is recorded with its reason and omitted keys
  never widen the digest;
* ``inputDigest`` is stable across re-reads of the same stored state and
  unchanged when pending work appears, because skipped items and timestamps
  never take part in the canonical body;
* the review entries stay reusable per table: composite and single keys stage
  through the workflow independently per tableId, refused evidence never
  reaches the editor, and the relation plan only registers against the
  domain's approved target set.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

os.environ.setdefault("MOTO_ACCOUNT_ID", "000000000000")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"

if not (_SDM_DIR / "sdm_connector").exists():
    pytest.skip("deploy/shared/sdm-connector/ is absent from this checkout", allow_module_level=True)

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("ALLOWED_ORIGIN", "http://127.0.0.1:3000")

if str(_SDM_DIR) not in sys.path:
    sys.path.insert(0, str(_SDM_DIR))

# isort: off

from sdm_connector.approved_projection import (  # noqa: E402
    ApprovedProjection,
    ProjectionRefused,
    approved_projection,
)
from sdm_connector.binding_evidence import SDM_KEY_ATTESTATION, BindingRefused, KeyEvidence  # noqa: E402
from sdm_connector.binding_manifest import BindingManifest  # noqa: E402
from sdm_connector.binding_workflow import BindingWorkflow, ForeignKeyEntry, plan_foreign_keys  # noqa: E402
from sdm_connector.registry import ConnectorRegistry, RegistryRefusal  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402

# isort: on

NS = "ns-1"
SRC = "src-1"
DOMAIN = "item_domain"
A = "item_impl_detail"
B = "item_material_requirement"
C = "item_hub_only"
PREFIX = "http://coa.local/pc#"


def _cols(*pairs: tuple[str, str]) -> list[dict[str, Any]]:
    return [
        {"ordinal": ordinal, "name": name, "dataType": data_type, "role": "attribute"}
        for ordinal, (name, data_type) in enumerate(pairs, start=1)
    ]


def _record_discovery(
    manifest: VersionManifest,
    code: str,
    *,
    version: str = "v3",
    columns: list[dict[str, Any]] | None = None,
    granularity: str = "material-row",
    evidence: str = "verified-constraint",
) -> dict[str, Any]:
    """Record one discovery snapshot and return the stored entry with its digest."""
    return manifest.record(
        {
            "namespaceId": NS,
            "sourceId": SRC,
            "modelId": f"model-{code}",
            "viewId": f"vw-{code}",
            "code": code,
            "publishedVersion": version,
            "queryProtocol": {"queryPath": f"/sdm/v1/query/{code}", "pageEndSemantics": "page-returned-rows"},
            "checksum": "sha256:" + "a" * 32,
            "table": code,
            "granularity": granularity,
            "hubField": "",
            "columns": columns or _cols(("id", "STRING"), ("matter_id", "STRING")),
            "hiddenFields": [],
            "fixedInputs": [],
            "primaryKeyEvidence": evidence,
            "declaredUnverifiedKeys": [],
            "foreignKeys": [],
            "upstream": None,
        }
    )


def _record_candidate(
    binding: BindingManifest,
    code: str,
    digest: str,
    *,
    version: str = "v3",
    pk: tuple[str, ...] = ("id",),
    release: str = "rel-1",
    proposal: str = "prop-1",
    approved_columns: tuple[str, ...] = ("id", "matter_id"),
) -> dict[str, Any]:
    return binding.record_candidate(
        {
            "namespaceId": NS,
            "sourceId": SRC,
            "code": code,
            "modelVersion": version,
            "tableId": f"tbl-{code}",
            "primaryKey": list(pk),
            "foreignKeys": [],
            "proposalId": proposal,
            "structuralFingerprint": "fp-1",
            "reused": False,
            "duplicateOf": None,
            "ontologyPrefix": PREFIX,
            "subjectTemplate": f"{PREFIX}{code}/{{id}}",
            "approvedColumns": list(approved_columns),
            "release": release,
            "discoveryDigest": digest,
        }
    )


def _catalog_table(
    code: str,
    *,
    columns: tuple[tuple[str, str], ...] = (("id", "STRING"), ("matter_id", "STRING")),
    pk: tuple[str, ...] = ("id",),
    fks: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    return {
        "name": code,
        "technicalMetadata": {"columnCount": len(columns), "partitionKeys": [], "format": "", "location": ""},
        "businessMetadata": {"reviewStatus": "APPROVED"},
        "primaryKey": {"columns": list(pk), "source": "STEWARD_SPECIFIED"},
        "foreignKeys": [dict(fk) for fk in fks],
        "columns": [
            {
                "name": name,
                "type": data_type,
                "nullable": True,
                "distinctValues": ["sample-value"],
                "businessMetadata": {"reviewStatus": "APPROVED"},
            }
            for name, data_type in columns
        ],
    }


def _fk(column: str, target_table: str, target_column: str, *, review: str = "APPROVED") -> dict[str, Any]:
    return {"column": column, "targetTable": target_table, "targetColumn": target_column, "reviewStatus": review}


def _catalog(domain: str, *tables: dict[str, Any]) -> dict[str, Any]:
    return {
        "datasourceId": SRC,
        "sourceType": "CUSTOM_CONNECTOR",
        "databases": [{"name": domain, "description": "", "tables": list(tables)}],
    }


def _projection(tmp_path: Any, catalog: dict[str, Any]) -> ApprovedProjection:
    discovery = VersionManifest(tmp_path / "version.json")
    binding = BindingManifest(tmp_path / "binding.json")
    for code, kwargs in (
        (A, {}),
        (B, {}),
        (C, {"granularity": "source-row", "evidence": "declared-hub-candidate"}),
    ):
        snapshot = _record_discovery(discovery, code, **kwargs)  # type: ignore[arg-type]
        if code != C:
            _record_candidate(binding, code, snapshot["contractDigest"])
    return approved_projection(
        namespace_id=NS, source_id=SRC, domain_code=DOMAIN, catalog=catalog, discovery=discovery, binding=binding
    )


def test_partial_approval_projects_only_verified_models(tmp_path: Any) -> None:
    catalog = _catalog(DOMAIN, _catalog_table(A), _catalog_table(B), _catalog_table(C))
    projection = _projection(tmp_path, catalog)
    assert [model.code for model in projection.models] == [A, B]
    skipped = {item.code: item.reasons for item in projection.skipped}
    assert C in skipped
    assert any("no verified key evidence" in reason for reason in skipped[C])
    assert any("Hub" in reason or "hub" in reason for reason in skipped[C])
    assert projection.relations == ()
    assert projection.omitted_relations == ()
    assert projection.input_digest


def test_model_body_carries_the_014_input_contract(tmp_path: Any) -> None:
    projection = _projection(tmp_path, _catalog(DOMAIN, _catalog_table(A)))
    body = projection.as_dict()
    model = body["models"][0]
    assert model["viewId"] == f"vw-{A}"
    assert model["code"] == A
    assert model["logicalTable"] == A
    assert model["modelVersion"] == "v3"
    assert model["release"] == "rel-1"
    assert len(model["discoveryDigest"]) == 64
    assert model["granularity"] == "material-row"
    assert model["primaryKey"] == ["id"]
    assert model["columns"] == [
        {"name": "id", "type": "STRING", "role": "attribute"},
        {"name": "matter_id", "type": "STRING", "role": "attribute"},
    ]
    assert model["approval"]["proposalId"] == "prop-1"
    assert model["approval"]["manifestKey"] == f"{NS}/{SRC}/{A}"
    assert body["namespaceId"] == NS and body["sourceId"] == SRC
    assert body["domainCode"] == DOMAIN and body["logicalDatabase"] == DOMAIN
    assert body["relations"] == [] and body["skipped"] == [] and body["omittedRelations"] == []


def test_projection_never_carries_sample_values(tmp_path: Any) -> None:
    projection = _projection(tmp_path, _catalog(DOMAIN, _catalog_table(A)))
    assert "distinctValues" not in projection.as_dict().__str__()


def test_digest_is_stable_and_ignores_pending_work(tmp_path: Any) -> None:
    catalog = _catalog(DOMAIN, _catalog_table(A), _catalog_table(B))
    first = _projection(tmp_path, catalog)
    reread = _projection(tmp_path, catalog)
    assert first.input_digest == reread.input_digest
    widened = _catalog(DOMAIN, _catalog_table(A), _catalog_table(B), _catalog_table(C))
    with_pending = _projection(tmp_path, widened)
    assert [model.code for model in with_pending.models] == [A, B]
    assert [item.code for item in with_pending.skipped] == [C]
    assert with_pending.input_digest == first.input_digest


def test_approved_single_column_relation_is_executable(tmp_path: Any) -> None:
    table_a = _catalog_table(A, fks=(_fk("matter_id", B, "id"),))
    projection = _projection(tmp_path, _catalog(DOMAIN, table_a, _catalog_table(B, pk=("id",))))
    assert len(projection.relations) == 1
    relation = projection.relations[0]
    assert relation.referencing_code == A and relation.referenced_code == B
    assert len(relation.referencing_digest) == 64 and len(relation.referenced_digest) == 64
    assert relation.column == "matter_id" and relation.target_column == "id"
    assert relation.direction == "outbound"
    assert relation.target_unique and relation.cardinality == "N:1"
    assert relation.executable and relation.retained_side == "referencing"
    assert relation.refusal_reason is None
    assert relation.approval["manifestKey"] == f"{NS}/{SRC}/{A}"
    assert len(projection.as_dict()["relations"]) == 1


def test_relation_executability_stays_conservative(tmp_path: Any) -> None:
    """A typed mismatch and a composite referenced key each stay non-executable, with reasons."""

    # the snapshot itself declares the NUMBER type, so the model gate passes and
    # the mismatch only surfaces at the relation pair
    discovery = VersionManifest(tmp_path / "v1.json")
    binding = BindingManifest(tmp_path / "b1.json")
    snapshot = _record_discovery(discovery, A, columns=_cols(("id", "STRING"), ("matter_id", "NUMBER")))
    _record_candidate(binding, A, snapshot["contractDigest"])
    other = _record_discovery(discovery, B)
    _record_candidate(binding, B, other["contractDigest"])
    typed = _catalog_table(A, columns=(("id", "STRING"), ("matter_id", "NUMBER")), fks=(_fk("matter_id", B, "id"),))
    projection = approved_projection(
        namespace_id=NS,
        source_id=SRC,
        domain_code=DOMAIN,
        catalog=_catalog(DOMAIN, typed, _catalog_table(B)),
        discovery=discovery,
        binding=binding,
    )
    assert len(projection.relations) == 1
    relation = projection.relations[0]
    assert not relation.executable
    assert relation.retained_side is None
    assert "types differ" in (relation.refusal_reason or "")
    assert projection.as_dict()["relations"][0]["executable"] is False

    # the referenced column is only part of the target's approved key, so its
    # uniqueness is unproven even though the candidate itself was verified
    discovery = VersionManifest(tmp_path / "v2.json")
    binding = BindingManifest(tmp_path / "b2.json")
    snapshot = _record_discovery(discovery, A)
    _record_candidate(binding, A, snapshot["contractDigest"])
    seq_snapshot = _record_discovery(discovery, B, columns=_cols(("id", "STRING"), ("seq", "STRING")))
    _record_candidate(binding, B, seq_snapshot["contractDigest"], pk=("id", "seq"), approved_columns=("id", "seq"))
    composite = _catalog_table(B, columns=(("id", "STRING"), ("seq", "STRING")), pk=("id", "seq"))
    referencing = _catalog_table(A, fks=(_fk("matter_id", B, "id"),))
    projection = approved_projection(
        namespace_id=NS,
        source_id=SRC,
        domain_code=DOMAIN,
        catalog=_catalog(DOMAIN, referencing, composite),
        discovery=discovery,
        binding=binding,
    )
    assert len(projection.relations) == 1
    relation = projection.relations[0]
    assert not relation.executable
    assert relation.retained_side is None
    assert "target uniqueness unproven" in (relation.refusal_reason or "")


def test_unapproved_and_cross_boundary_foreign_keys_are_omitted(tmp_path: Any) -> None:
    table_a = _catalog_table(
        A,
        fks=(
            _fk("matter_id", B, "id", review="PENDING_REVIEW"),
            _fk("id", "outside_table", "id"),
            _fk("id", C, "id"),
        ),
    )
    projection = _projection(tmp_path, _catalog(DOMAIN, table_a, _catalog_table(B), _catalog_table(C)))
    assert projection.relations == ()
    omitted = {(item.referencing_code, item.target_table, item.reason) for item in projection.omitted_relations}
    assert (A, B, "foreign key not approved") in omitted
    assert (A, "outside_table", "target model not eligible") in omitted
    assert (A, C, "target model not eligible") in omitted


def test_drifted_approval_sends_the_model_back_to_pending(tmp_path: Any) -> None:
    binding_stale = BindingManifest(tmp_path / "b1.json")
    _record_candidate(binding_stale, A, "0" * 64)

    discovery_version = VersionManifest(tmp_path / "v2.json")
    binding_version = BindingManifest(tmp_path / "b2.json")
    snapshot = _record_discovery(discovery_version, A)
    _record_candidate(binding_version, A, snapshot["contractDigest"], version="v2")

    discovery_key = VersionManifest(tmp_path / "v3.json")
    binding_key = BindingManifest(tmp_path / "b3.json")
    key_snapshot = _record_discovery(discovery_key, A)
    _record_candidate(binding_key, A, key_snapshot["contractDigest"])

    discovery_stale = VersionManifest(tmp_path / "v1.json")
    _record_discovery(discovery_stale, A)

    cases = [
        (discovery_stale, binding_stale, _catalog(DOMAIN, _catalog_table(A)), "different discovery snapshot"),
        (discovery_version, binding_version, _catalog(DOMAIN, _catalog_table(A)), "model version"),
        (discovery_key, binding_key, _catalog(DOMAIN, _catalog_table(A, pk=("matter_id",))), "primary key"),
    ]
    for index, (discovery, binding, catalog, fragment) in enumerate(cases):
        projection = approved_projection(
            namespace_id=NS,
            source_id=SRC,
            domain_code=DOMAIN,
            catalog=catalog,
            discovery=discovery,
            binding=binding,
        )
        assert projection.models == ()
        assert [item.code for item in projection.skipped] == [A]
        assert any(fragment in reason for reason in projection.skipped[0].reasons), f"case {index}"


def test_column_surface_drift_skips_the_model(tmp_path: Any) -> None:
    discovery = VersionManifest(tmp_path / "version.json")
    binding = BindingManifest(tmp_path / "binding.json")
    snapshot = _record_discovery(discovery, A)
    _record_candidate(binding, A, snapshot["contractDigest"])

    typed = _catalog_table(A, columns=(("id", "STRING"), ("matter_id", "NUMBER")))
    projection = approved_projection(
        namespace_id=NS,
        source_id=SRC,
        domain_code=DOMAIN,
        catalog=_catalog(DOMAIN, typed),
        discovery=discovery,
        binding=binding,
    )
    assert [item.code for item in projection.skipped] == [A]
    assert any("types drifted" in reason for reason in projection.skipped[0].reasons)

    reordered = _catalog_table(A, columns=(("matter_id", "STRING"), ("id", "STRING")))
    projection = approved_projection(
        namespace_id=NS,
        source_id=SRC,
        domain_code=DOMAIN,
        catalog=_catalog(DOMAIN, reordered),
        discovery=discovery,
        binding=binding,
    )
    assert [item.code for item in projection.skipped] == [A]
    assert any("order drifted" in reason for reason in projection.skipped[0].reasons)


def test_empty_projection_is_valid_and_stable(tmp_path: Any) -> None:
    first = _projection(tmp_path, _catalog(DOMAIN))
    assert first.models == () and first.relations == () and first.skipped == ()
    again = _projection(tmp_path, _catalog(DOMAIN))
    assert first.input_digest == again.input_digest


def test_domain_binding_mismatch_refuses(tmp_path: Any) -> None:
    with pytest.raises(ProjectionRefused, match="domain-binding-mismatch"):
        _projection(tmp_path, _catalog("other_domain", _catalog_table(A)))


def test_catalog_shape_contradictions_refuse(tmp_path: Any) -> None:
    with pytest.raises(ProjectionRefused, match="domain-source-catalog-shape"):
        _projection(tmp_path, {"databases": []})
    duplicate = _catalog(DOMAIN, _catalog_table(A), _catalog_table(A))
    with pytest.raises(ProjectionRefused, match="duplicate approved table"):
        _projection(tmp_path, duplicate)


class _StubSources:
    """An in-memory native-sources adapter recording the workflow's patches."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, Any]] = {}
        self.patches: list[tuple[str, dict[str, Any]]] = []

    def patch_table_keys(self, namespace_id: str, source_id: str, table_id: str, body: dict[str, Any]) -> None:
        self.patches.append((table_id, body))
        table = self.tables.setdefault(table_id, {})
        if "primaryKey" in body:
            table["primaryKey"] = dict(body["primaryKey"])
        if "foreignKeys" in body:
            table["foreignKeys"] = [dict(fk) for fk in body["foreignKeys"]]

    def get_table(self, namespace_id: str, source_id: str, table_id: str) -> dict[str, Any]:
        return dict(self.tables.get(table_id, {}))


def _evidence(*columns: str, accepted: bool = True, reasons: tuple[str, ...] = ()) -> KeyEvidence:
    return KeyEvidence(
        accepted=accepted,
        reasons=reasons,
        candidate_columns=tuple(columns),
        row_count=3,
        distinct_keys=3,
        hub_field="id",
        model_version="v3",
        granularity="material-row",
        evidence_source=SDM_KEY_ATTESTATION,
    )


def test_key_staging_stays_isolated_per_table() -> None:
    stub = _StubSources()
    workflow = BindingWorkflow(stub)  # type: ignore[arg-type]
    workflow.stage_composite_key(
        namespace_id=NS, source_id=SRC, table_id="tbl-a", evidence=_evidence("id", "matter_id")
    )
    workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id="tbl-b", evidence=_evidence("id"))
    assert stub.tables["tbl-a"]["primaryKey"]["columns"] == ["id", "matter_id"]
    assert stub.tables["tbl-b"]["primaryKey"]["columns"] == ["id"]
    refused = _evidence("id", accepted=False, reasons=("hub-only: id identifies the source record",))
    with pytest.raises(BindingRefused, match="key evidence does not support publication"):
        workflow.stage_composite_key(namespace_id=NS, source_id=SRC, table_id="tbl-c", evidence=refused)
    assert "tbl-c" not in stub.tables


def test_relation_plan_registers_only_inside_the_domain_target_set() -> None:
    plan = plan_foreign_keys(
        {
            "outbound": [
                {"column": "matter_id", "targetTable": B, "targetColumn": "id", "status": "VERIFIED"},
                {"column": "id", "targetTable": "outside_table", "targetColumn": "id", "status": "VERIFIED"},
            ]
        },
        table_name=A,
        known_targets={B: ("id",)},
    )
    assert plan.register == (ForeignKeyEntry("matter_id", B, "id"),)
    assert [pending.reason for pending in plan.pending] == ["unconfirmed-target"]


# -- group 3: rescan and eligibility management -------------------------------


def test_rescan_removal_kills_approval_and_relations(tmp_path: Any) -> None:
    table_a = _catalog_table(A, fks=(_fk("matter_id", B, "id"),))
    before = _projection(tmp_path, _catalog(DOMAIN, table_a, _catalog_table(B)))
    assert [model.code for model in before.models] == [A, B]
    assert len(before.relations) == 1

    rescanned = _projection(tmp_path, _catalog(DOMAIN, table_a))
    assert [model.code for model in rescanned.models] == [A]
    assert rescanned.models[0].as_body() == before.models[0].as_body()
    assert [(item.referencing_code, item.target_table, item.reason) for item in rescanned.omitted_relations] == [
        (A, B, "target model not eligible")
    ]
    assert rescanned.input_digest != before.input_digest


def test_revoked_table_review_skips_the_model(tmp_path: Any) -> None:
    revoked = _catalog_table(A)
    revoked["businessMetadata"]["reviewStatus"] = "PENDING_REVIEW"
    projection = _projection(tmp_path, _catalog(DOMAIN, revoked))
    assert projection.models == ()
    assert [item.code for item in projection.skipped] == [A]
    assert any("table review status is PENDING_REVIEW" in reason for reason in projection.skipped[0].reasons)


def test_projection_reads_are_namespace_scoped(tmp_path: Any) -> None:
    catalog = _catalog(DOMAIN, _catalog_table(A))
    discovery = VersionManifest(tmp_path / "version.json")
    binding = BindingManifest(tmp_path / "binding.json")
    snapshot = _record_discovery(discovery, A)
    _record_candidate(binding, A, snapshot["contractDigest"])

    own = approved_projection(
        namespace_id=NS, source_id=SRC, domain_code=DOMAIN, catalog=catalog, discovery=discovery, binding=binding
    )
    assert [model.code for model in own.models] == [A]

    foreign = approved_projection(
        namespace_id="ns-other",
        source_id=SRC,
        domain_code=DOMAIN,
        catalog=catalog,
        discovery=discovery,
        binding=binding,
    )
    assert foreign.models == ()
    assert [item.code for item in foreign.skipped] == [A]
    assert any("no discovery snapshot" in reason for reason in foreign.skipped[0].reasons)
    assert foreign.input_digest != own.input_digest


def test_mode_switch_back_to_static_refuses_the_domain_request(tmp_path: Any) -> None:
    arn = "arn:aws:lambda:us-east-1:000000000000:function:sdm-connector"
    namespace = "3f7d6a1e-8c42-4b0f-9d21-5a6e7c8b9d01"
    entry = {
        "type": "sdm",
        "arn": arn,
        "endpoint": "https://semantic-studio-api.example.cn",
        "database": "sdm_gz",
        "namespaces": [namespace],
        "metadataCredentialRef": "ref-metadata",
        "models": ["S00017H"],
    }
    path = tmp_path / "sdm-connectors.json"
    path.write_text(json.dumps({"connectors": {"conn": entry}}), encoding="utf-8")
    registry = ConnectorRegistry.from_path(path, region="us-east-1")

    static = registry.resolve(namespace, arn, "sdm_gz")
    assert static.database == "sdm_gz" and static.discovery_mode == "static"

    with pytest.raises(RegistryRefusal) as refusal:
        registry.resolve(namespace, arn, DOMAIN)
    assert refusal.value.reason == "database-mismatch"
