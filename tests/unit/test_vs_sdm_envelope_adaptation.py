# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Envelope-adaptation tests for the SDM metadata read boundary (vs-sdm-envelope-adaptation).

The live SDM service publishes its metadata in a drifted envelope (``{item}``
wrappers, snake_case identity nested in ``protocol_meta``/``asset``, integer
versions, bare-hex checksums, ``is_exposed``, the platform contract's
``attribute|dimension|measure|time|id`` output roles). The adapter at
``api_client.request()`` maps one live document to the
canonical contract shape per stage and refuses unmappable shapes. What is
pinned here:

* every stage's live shape maps to the canonical keys the identity gate and
  the manifest record consume, with no invented values (modelId/granularity
  stay absent rather than defaulting);
* canonical documents pass through untouched, key-for-key;
* version and checksum forms normalize to one shape so form differences never
  read as mixed-version conflicts;
* unmappable shapes and undeclarable safety-relevant fields refuse with the
  desensitized stage text — fail-closed, no default injection;
* the cross-page assembly (checksum, relations version, sort requirement)
  completes the slots the live service publishes on a single page;
* a full discovery over the live-shape fixtures produces the same table and
  manifest record the canonical fixtures do, including the declared-hub
  candidate evidence (composite hub joined into one slot, order preserved).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDM_DIR = _REPO_ROOT / "deploy" / "shared" / "sdm-connector"
_CANONICAL_DIR = _SDM_DIR / "fixtures" / "s00017h_v3"
_LIVE_DIRS = {view: _SDM_DIR / "fixtures" / f"{view.lower()}_live_envelope" for view in ("S00017H", "S00017G")}

if (
    not (_SDM_DIR / "sdm_connector").exists()
    or not _CANONICAL_DIR.exists()
    or not all(directory.exists() for directory in _LIVE_DIRS.values())
):
    pytest.skip("deploy/shared/sdm-connector/ fixtures are absent from this checkout", allow_module_level=True)

# isort: off

from vs_sdm_02_harness import (  # noqa: E402
    CODE,
    DATABASE,
    NS,
    SRC,
    FixtureServer,
)

from sdm_connector.api_client import SdmApiClient, SdmContractError  # noqa: E402
from sdm_connector.envelope import (  # noqa: E402
    PAGE_END_SEMANTICS,
    EnvelopeRefusal,
    assemble_identity,
    assemble_query_declaration,
    assemble_relations_version,
    normalize_document,
)
from sdm_connector.metadata_connector import SdmMetadataConnector  # noqa: E402
from sdm_connector.version_manifest import VersionManifest  # noqa: E402

# isort: on

_STAGE_FILES = (
    ("api-protocol", "api_protocol"),
    ("detail", "detail"),
    ("outputs", "outputs"),
    ("inputs", "inputs"),
    ("relations", "relations"),
)


def _live(view: str, name: str) -> dict[str, Any]:
    return json.loads((_LIVE_DIRS[view] / f"{name}.json").read_text(encoding="utf-8"))


def _canonical(name: str) -> dict[str, Any]:
    return json.loads((_CANONICAL_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _normalize(stage: str, document: dict[str, Any]) -> dict[str, Any]:
    """One mapped document, narrowed to the dict the typed helpers expect."""
    normalized = normalize_document(stage, copy.deepcopy(document))
    assert isinstance(normalized, dict)
    return normalized


def _serve_live(server: FixtureServer, view: str, *, version: int | None = None) -> None:
    """Serve one view's live-shape documents (optionally re-versioned everywhere)."""
    for stage, name in _STAGE_FILES:
        body = _live(view, name)
        if version is not None:
            body = copy.deepcopy(body)
            inner = body.get("item", body)
            if "published_version" in inner:
                inner["published_version"] = version
            if stage == "detail":
                inner["asset"]["version"] = version
        server.serve(stage, body, view_id=view)


# --- per-stage live → canonical mapping -------------------------------------------------


def test_protocol_page_maps_live_identity_and_declaration() -> None:
    body = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    assert body["viewId"] == "S00017H"
    assert body["code"] == "item_material_requirement"
    assert body["publishedVersion"] == "v3"
    assert body["protocolCurrent"] is True
    assert body["status"] == "PUBLISHED"
    assert body["apiProtocol"] == {
        "queryPath": "/api/v1/semantic/item_material_requirement/query",
        "defaultPageSize": 100,
        "maxPageSize": 500,
        "pageEndSemantics": PAGE_END_SEMANTICS,
    }
    # zero invented values: the live protocol page publishes no checksum and
    # no sortRequired, and the mapping adds neither on its own
    assert "checksum" not in body
    assert "sortRequired" not in body["apiProtocol"]


def test_detail_page_maps_asset_identity_and_hub() -> None:
    body = _normalize("detail", _live("S00017H", "detail"))
    assert body["viewId"] == "S00017H"
    assert body["code"] == "item_material_requirement"
    assert body["publishedVersion"] == "v3"
    assert body["checksum"] == "sha256:" + "aa11" * 16
    assert body["logicalTable"] == "item_material_requirement"
    assert body["status"] == "PUBLISHED"
    assert body["hub"] == {"field": "id", "label": "示例事项模型", "evidence": "platform-declared"}
    # no live counterpart → absent, never defaulted
    assert "modelId" not in body
    assert "granularity" not in body


def test_outputs_page_maps_items_roles_and_exposure() -> None:
    body = _normalize("outputs", _live("S00017G", "outputs"))
    assert body["total"] == len(body["fields"]) == 7
    assert body["fields"][0] == {"ordinal": 0, "name": "id", "role": "attribute", "dataType": "BIGINT", "exposed": True}
    measure = next(field for field in body["fields"] if field["name"] == "transport_count")
    assert measure["role"] == "metric"
    dimension = next(field for field in body["fields"] if field["name"] == "legal_period")
    assert dimension["role"] == "attribute"
    assert all("description" not in field for field in body["fields"])


def test_outputs_page_maps_the_contract_time_and_id_roles() -> None:
    body = _live("S00017G", "outputs")
    body["items"][0]["role"] = "id"
    body["items"][1]["role"] = "time"
    normalized = _normalize("outputs", body)
    assert normalized["fields"][0]["role"] == "attribute"
    assert normalized["fields"][1]["role"] == "attribute"


def test_protocol_page_maps_the_currentness_declaration() -> None:
    stale = copy.deepcopy(_live("S00017H", "api_protocol"))
    stale["item"]["protocol_meta"]["is_current"] = False
    assert _normalize("api-protocol", stale)["protocolCurrent"] is False
    bare = copy.deepcopy(_live("S00017H", "api_protocol"))
    del bare["item"]["protocol_meta"]
    assert "protocolCurrent" not in _normalize("api-protocol", bare)


def test_inputs_page_keeps_entries_and_builtins() -> None:
    body = _normalize("inputs", _live("S00017H", "inputs"))
    assert body["inputs"] == []
    assert body["builtins"]["sort"] == {"enabled": True}
    assert body["builtins"]["limit"] == {"max": 500, "default": 200, "enabled": True}


def test_relations_page_maps_directions_and_declared_hub() -> None:
    body = _normalize("relations", _live("S00017G", "relations"))
    assert body["relations"]["outbound"] == []
    assert body["relations"]["inbound"] == []
    assert body["relations"]["hub"] == {
        "field": "id,item_key",
        "label": "示例实施明细模型",
        "evidence": "platform-declared",
        "status": "DECLARED",
    }


def test_dag_page_unwraps_only() -> None:
    wrapped: dict[str, Any] = {"item": {"nodes": [], "edges": []}}
    assert _normalize("dag", wrapped) == {"nodes": [], "edges": []}
    assert _normalize("dag", {"nodes": []}) == {"nodes": []}
    assert _normalize("dag", {"anything": 1}) == {"anything": 1}


# --- canonical passthrough idempotence ---------------------------------------------------


@pytest.mark.parametrize("stage,name", _STAGE_FILES)
def test_canonical_documents_pass_through_untouched(stage: str, name: str) -> None:
    document = _canonical(name)
    assert _normalize(stage, copy.deepcopy(document)) == document


def test_wrapped_canonical_document_still_passes_through() -> None:
    document = _canonical("api_protocol")
    wrapped: dict[str, Any] = {"item": copy.deepcopy(document)}
    assert _normalize("api-protocol", wrapped) == document


# --- version and checksum form consistency -----------------------------------------------


def test_versions_normalize_from_integer_and_prefixed_and_bare_forms() -> None:
    live = _live("S00017H", "api_protocol")
    for published_version, expected in ((4, "v4"), ("4", "v4"), ("v4", "v4")):
        body = copy.deepcopy(live)
        body["item"]["published_version"] = published_version
        assert _normalize("api-protocol", body)["publishedVersion"] == expected


def test_checksum_normalizes_bare_hex_and_keeps_prefixed() -> None:
    bare = copy.deepcopy(_live("S00017H", "detail"))
    bare["item"]["asset"]["checksum"] = "c3d4" * 16
    assert _normalize("detail", bare)["checksum"] == "sha256:" + "c3d4" * 16
    prefixed = copy.deepcopy(_live("S00017H", "detail"))
    prefixed["item"]["asset"]["checksum"] = "sha256:" + "e5f6" * 16
    assert _normalize("detail", prefixed)["checksum"] == "sha256:" + "e5f6" * 16


# --- unmappable refusal ------------------------------------------------------------------


def test_unpublished_protocol_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "api_protocol"))
    body["item"]["published"] = False
    with pytest.raises(EnvelopeRefusal, match="not published"):
        _normalize("api-protocol", body)


def test_protocol_without_model_code_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "api_protocol"))
    del body["item"]["model"]
    with pytest.raises(EnvelopeRefusal, match="no published model code"):
        _normalize("api-protocol", body)


def test_non_page_pagination_refuses_without_inventing_semantics() -> None:
    body = copy.deepcopy(_live("S00017H", "api_protocol"))
    body["item"]["endpoint"]["pagination"]["style"] = "cursor"
    with pytest.raises(EnvelopeRefusal, match="no canonical page-end semantics"):
        _normalize("api-protocol", body)


def test_page_size_without_usable_ceiling_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "api_protocol"))
    del body["item"]["endpoint"]["pagination"]["params"][1]["maximum"]
    with pytest.raises(EnvelopeRefusal, match="no usable page ceilings"):
        _normalize("api-protocol", body)


def test_unlifecycle_published_asset_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "detail"))
    body["item"]["asset"]["lifecycle_status"] = "draft"
    with pytest.raises(EnvelopeRefusal, match="lifecycle is 'draft'"):
        _normalize("detail", body)


def test_unknown_output_role_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "outputs"))
    body["items"][0]["role"] = "weird"
    with pytest.raises(EnvelopeRefusal, match="unknown role 'weird'"):
        _normalize("outputs", body)


def test_output_without_exposure_declaration_refuses() -> None:
    body = copy.deepcopy(_live("S00017H", "outputs"))
    del body["items"][0]["is_exposed"]
    with pytest.raises(EnvelopeRefusal, match="no exposure declaration"):
        _normalize("outputs", body)


def test_unrecognized_envelope_shape_refuses_with_stage_text() -> None:
    server = FixtureServer()
    try:
        server.serve("api-protocol", {"unexpected": {"shape": True}}, view_id=CODE)
        client = SdmApiClient(server.endpoint, bearer="test-bearer")
        with pytest.raises(SdmContractError) as refused:
            client.api_protocol(CODE)
    finally:
        server.close()
    assert refused.value.stage == "api-protocol"
    assert "envelope refused" in str(refused.value)


# --- cross-page assembly -----------------------------------------------------------------


def test_assemble_identity_completes_checksum_from_detail() -> None:
    protocol = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    detail = _normalize("detail", _live("S00017H", "detail"))
    assert "checksum" not in protocol
    assembled = assemble_identity(protocol, detail)
    assert assembled["checksum"] == detail["checksum"]


def test_assemble_identity_leaves_canonical_checksum_alone() -> None:
    protocol = _canonical("api_protocol")
    detail = _canonical("detail")
    assembled = assemble_identity(copy.deepcopy(protocol), detail)
    assert assembled["checksum"] == protocol["checksum"]


def test_assemble_relations_version_fills_from_protocol() -> None:
    protocol = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    relations = _normalize("relations", _live("S00017H", "relations"))
    assert "publishedVersion" not in relations
    assembled = assemble_relations_version(protocol, relations)
    assert assembled["publishedVersion"] == "v3"


def test_assemble_query_declaration_reads_sort_requirement_from_inputs() -> None:
    protocol = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    inputs = _normalize("inputs", _live("S00017H", "inputs"))
    assert "sortRequired" not in protocol["apiProtocol"]
    assembled = assemble_query_declaration(protocol, inputs)
    assert assembled["apiProtocol"]["sortRequired"] is True


def test_assemble_query_declaration_keeps_undeclared_sort_empty() -> None:
    protocol = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    assembled = assemble_query_declaration(protocol, {"inputs": []})
    assert "sortRequired" not in assembled["apiProtocol"]


def test_assembly_helpers_are_idempotent() -> None:
    protocol = _normalize("api-protocol", _live("S00017H", "api_protocol"))
    detail = _normalize("detail", _live("S00017H", "detail"))
    inputs = _normalize("inputs", _live("S00017H", "inputs"))
    relations = _normalize("relations", _live("S00017H", "relations"))
    once = assemble_query_declaration(
        assemble_relations_version(assemble_identity(protocol, detail), relations), inputs
    )
    twice = assemble_query_declaration(
        assemble_relations_version(assemble_identity(dict(once), detail), dict(relations)), inputs
    )
    assert twice == once


# --- discovery integration over the live envelope ----------------------------------------


@pytest.fixture()
def live_server() -> Any:
    fixture = FixtureServer()
    _serve_live(fixture, "S00017H")
    yield fixture
    fixture.close()


def test_discovery_over_live_envelope_matches_the_canonical_discovery(live_server: Any, tmp_path: Path) -> None:
    manifest = VersionManifest(tmp_path / "manifest.json")
    client = SdmApiClient(live_server.endpoint, bearer="test-bearer")
    metadata = SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
        model_codes=[CODE], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
    )
    (table,) = metadata.tables
    assert table.name == "item_material_requirement"
    fields = _normalize("outputs", _live("S00017H", "outputs"))["fields"]
    assert [(column.name, column.data_type) for column in table.columns] == [
        (field["name"], field["dataType"]) for field in fields
    ]
    entry = manifest.entry(NS, SRC, table.name)
    assert entry is not None
    assert entry["viewId"] == CODE
    assert entry["publishedVersion"] == "v3"
    assert entry["checksum"] == "sha256:" + "aa11" * 16
    assert entry["queryProtocol"] == {
        "queryPath": "/api/v1/semantic/item_material_requirement/query",
        "defaultPageSize": 100,
        "maxPageSize": 500,
        "pageEndSemantics": PAGE_END_SEMANTICS,
        "sortRequired": True,
    }
    assert entry["primaryKeyEvidence"] == "declared-hub-candidate"
    assert entry["declaredUnverifiedKeys"] == [
        {"kind": "hub", "field": "id", "evidence": "platform-declared", "status": "DECLARED"}
    ]
    assert entry["upstream"] is None  # no DAG route served: lineage absent


def test_discovery_over_live_composite_hub_records_joined_field(tmp_path: Path) -> None:
    server = FixtureServer()
    try:
        _serve_live(server, "S00017G")
        manifest = VersionManifest(tmp_path / "manifest.json")
        client = SdmApiClient(server.endpoint, bearer="test-bearer")
        metadata = SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
            model_codes=["S00017G"], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
        )
        (table,) = metadata.tables
        assert table.name == "item_impl_detail"
        entry = manifest.entry(NS, SRC, table.name)
        assert entry["hubField"] == "id,item_key"
        assert entry["declaredUnverifiedKeys"][0]["field"] == "id,item_key"
        assert entry["primaryKeyEvidence"] == "declared-hub-candidate"
    finally:
        server.close()


def test_live_version_bump_between_pages_still_refuses_as_mixed_versions(tmp_path: Path) -> None:
    server = FixtureServer()
    try:
        _serve_live(server, "S00017H", version=3)
        bare_protocol = copy.deepcopy(_live("S00017H", "api_protocol"))
        del bare_protocol["item"]["protocol_meta"]
        server.serve("api-protocol", bare_protocol, view_id=CODE)
        server.serve(
            "detail",
            {
                **_live("S00017H", "detail"),
                "item": {
                    **_live("S00017H", "detail")["item"],
                    "asset": {**_live("S00017H", "detail")["item"]["asset"], "version": 4},
                },
            },
            view_id=CODE,
        )
        manifest = VersionManifest(tmp_path / "manifest.json")
        client = SdmApiClient(server.endpoint, bearer="test-bearer")
        with pytest.raises(SdmContractError) as refused:
            SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
                model_codes=[CODE], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
            )
    finally:
        server.close()
    assert "mixed-version" in str(refused.value) or "do not agree" in str(refused.value)


def test_declared_current_protocol_adopts_the_detail_runtime_revision(tmp_path: Path) -> None:
    """The platform's own is_current declaration is the version authority.

    ``generated_legacy`` protocol snapshots pin ``published_version`` at their
    generation revision while staying current (doc 35 §5, observed live on the
    政务办事域 models) — the version gate trusts the declaration and the
    manifest records the detail page's runtime revision.
    """
    server = FixtureServer()
    try:
        _serve_live(server, "S00017H", version=3)
        server.serve(
            "detail",
            {
                **_live("S00017H", "detail"),
                "item": {
                    **_live("S00017H", "detail")["item"],
                    "asset": {**_live("S00017H", "detail")["item"]["asset"], "version": 13},
                },
            },
            view_id=CODE,
        )
        manifest = VersionManifest(tmp_path / "manifest.json")
        client = SdmApiClient(server.endpoint, bearer="test-bearer")
        metadata = SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
            model_codes=[CODE], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
        )
    finally:
        server.close()
    (table,) = metadata.tables
    entry = manifest.entry(NS, SRC, table.name)
    assert entry is not None and entry["publishedVersion"] == "v13"


def test_declared_stale_protocol_refuses_discovery(tmp_path: Path) -> None:
    server = FixtureServer()
    try:
        _serve_live(server, "S00017H", version=3)
        stale_protocol = copy.deepcopy(_live("S00017H", "api_protocol"))
        stale_protocol["item"]["protocol_meta"]["is_current"] = False
        server.serve("api-protocol", stale_protocol, view_id=CODE)
        manifest = VersionManifest(tmp_path / "manifest.json")
        client = SdmApiClient(server.endpoint, bearer="test-bearer")
        with pytest.raises(SdmContractError) as refused:
            SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
                model_codes=[CODE], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
            )
    finally:
        server.close()
    assert "stale protocol snapshot" in str(refused.value)
    assert VersionManifest(tmp_path / "manifest.json").entry(NS, SRC, CODE) is None


def test_only_metadata_endpoints_are_called_over_live_envelope(live_server: Any, tmp_path: Path) -> None:
    manifest = VersionManifest(tmp_path / "manifest.json")
    client = SdmApiClient(live_server.endpoint, bearer="test-bearer")
    SdmMetadataConnector(client, manifest, database=DATABASE).discover_models(
        model_codes=[CODE], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
    )
    paths = {record["path"].split("?")[0] for record in live_server.served_paths()}
    suffixes = ("api-protocol", "detail", "outputs", "inputs", "relations", "dag")
    assert all(path.endswith(suffixes) for path in paths)
    assert not any("/query" in path for path in paths)
