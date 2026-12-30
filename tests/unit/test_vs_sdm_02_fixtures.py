# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract-fact tests for the desensitized S00017H v3 fixture set (VS-SDM-02 task 1.1).

The fixtures in ``deploy/shared/sdm-connector/fixtures/s00017h_v3/`` are the recorded
desensitized copy of the published contract the discovery adapter is built
against. These tests pin the facts the change and the architecture doc state,
independently of any implementation import: model code and version identity
across the three documents, the 40-column public list in published ordinal
order with 39 attributes + 1 metric, the declared type distribution
(3 BIGINT / 3 DATE / 2 BOOLEAN / 32 VARCHAR), zero inputs, and the explicit
empty relation arrays. The per-field comparison of the two core questions'
four public fields rides here too, so a fixture edit that silently drifts a
core field fails before the connector tests do.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "deploy" / "shared" / "sdm-connector" / "fixtures" / "s00017h_v3"

if not FIXTURE_DIR.exists():
    pytest.skip(
        "deploy/shared/sdm-connector/fixtures/s00017h_v3/ is absent from this checkout",
        allow_module_level=True,
    )


def _load(name: str) -> dict[str, Any]:
    """Read one fixture document."""
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _field(outputs: dict[str, Any], name: str) -> dict[str, Any]:
    """The public field with the given name."""
    return next(f for f in outputs["fields"] if f["name"] == name)


@pytest.fixture()
def documents() -> dict[str, dict[str, Any]]:
    """All five contract documents keyed by their metadata stage."""
    return {name: _load(name) for name in ("api_protocol", "detail", "outputs", "inputs", "relations")}


def test_fixture_directory_is_separate_from_the_package() -> None:
    """Fixtures live beside the package, not inside it: data is not code."""
    deploy_dir = Path(__file__).resolve().parents[2] / "deploy" / "shared" / "sdm-connector"
    package_dir = deploy_dir / "sdm_connector"
    assert deploy_dir / "fixtures" / "s00017h_v3" == FIXTURE_DIR
    assert not (package_dir / "fixtures").exists()


def test_identity_agrees_across_all_documents(documents: dict[str, dict[str, Any]]) -> None:
    """View id, code, published version and checksum name one published contract."""
    protocol = documents["api_protocol"]
    detail = documents["detail"]
    relations = documents["relations"]
    for doc in (protocol, detail, relations):
        assert doc["viewId"] == "S00017H"
        assert doc["code"] == "S00017H"
        assert doc["publishedVersion"] == "v3"
    assert protocol["checksum"] == detail["checksum"]
    assert relations["publishedVersion"] == protocol["publishedVersion"]
    assert detail["status"] == "PUBLISHED"


def test_logical_table_matches_the_architecture_doc(documents: dict[str, dict[str, Any]]) -> None:
    """S00017H v3 is the 事项材料要求 model on item_material_requirement."""
    detail = documents["detail"]
    assert detail["logicalTable"] == "item_material_requirement"
    assert detail["granularity"]
    assert detail["modelId"]
    assert detail["hub"]["field"] == "id"


def test_outputs_carry_40_ordered_public_fields(documents: dict[str, dict[str, Any]]) -> None:
    """40 public columns in contiguous published order, all exposed."""
    fields = documents["outputs"]["fields"]
    assert len(fields) == 40
    assert [f["ordinal"] for f in fields] == list(range(1, 41))
    assert all(f["exposed"] for f in fields)


def test_outputs_carry_39_attributes_and_one_metric(documents: dict[str, dict[str, Any]]) -> None:
    """copy_cnt is the single metric; every other public field is an attribute."""
    fields = documents["outputs"]["fields"]
    metrics = [f for f in fields if f["role"] == "metric"]
    assert [f["name"] for f in metrics] == ["copy_cnt"]
    assert len([f for f in fields if f["role"] == "attribute"]) == 39


def test_outputs_declared_type_distribution(documents: dict[str, dict[str, Any]]) -> None:
    """The platform declares 3 BIGINT, 3 DATE, 2 BOOLEAN and 32 VARCHAR."""
    counts: dict[str, int] = {}
    for field in documents["outputs"]["fields"]:
        counts[field["dataType"]] = counts.get(field["dataType"], 0) + 1
    assert counts == {"BIGINT": 3, "DATE": 3, "BOOLEAN": 2, "VARCHAR": 32}


def test_core_question_fields_are_recorded_per_field(documents: dict[str, dict[str, Any]]) -> None:
    """The two core questions' four public fields, name/type/role/ordinal each.

    Per-field comparison, as task 1.1 requires: the count-by-type question
    reads materials_type and copy_cnt; the requirement question reads
    materials_name and material_necessity. Row granularity is model-level and
    pinned with the logical table.
    """
    outputs = documents["outputs"]
    expected = {
        "materials_name": ("VARCHAR", "attribute", 3),
        "copy_cnt": ("BIGINT", "metric", 6),
        "material_necessity": ("BOOLEAN", "attribute", 5),
        "materials_type": ("VARCHAR", "attribute", 4),
    }
    for name, (data_type, role, ordinal) in expected.items():
        field = _field(outputs, name)
        assert field["dataType"] == data_type, name
        assert field["role"] == role, name
        assert field["ordinal"] == ordinal, name
    # Row granularity: one row per requirement record, declared on the detail.
    assert documents["detail"]["granularity"] == "一行一条事项材料要求记录"


def test_page_format_keeps_its_runtime_caveat_visible(documents: dict[str, dict[str, Any]]) -> None:
    """page_format is declared DATE while its output expression yields JSON
    strings — the fixture records the caveat for the execution slice to verify."""
    field = _field(documents["outputs"], "page_format")
    assert field["dataType"] == "DATE"
    assert "JSON" in field["description"]


def test_inputs_are_an_explicit_empty_list(documents: dict[str, dict[str, Any]]) -> None:
    """S00017H v3 takes no inputs: an explicit empty array, not an omission."""
    assert documents["inputs"]["inputs"] == []


def test_relations_are_explicitly_empty_with_a_declared_hub(documents: dict[str, dict[str, Any]]) -> None:
    """Zero declared foreign keys as explicit empty arrays; the hub is a
    DECLARED candidate, not a verified key."""
    relations = documents["relations"]["relations"]
    assert relations["outbound"] == []
    assert relations["inbound"] == []
    assert relations["evidence"] == []
    assert relations["hub"]["field"] == "id"
    assert relations["hub"]["status"] == "DECLARED"
