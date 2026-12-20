# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""证据脱敏与资源归属：敏感值不落盘，只清理本轮资源。"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from poc_driver.evidence import EvidenceWriter, RunManifest, redact


def test_redact_masks_keys_and_sensitive_fields() -> None:
    sample = {
        "AWS_SECRET_ACCESS_KEY": "super-secret",
        "notes": "AKIAIOSFODNN7EXAMPLE and Bearer eyJabc.def.ghi",
        "nested": [{"token": "jwt-value"}],
    }
    result = redact(sample)
    assert result["AWS_SECRET_ACCESS_KEY"] == "[REDACTED]"
    assert "AKIAIOSFODNN7EXAMPLE" not in result["notes"]
    assert "Bearer [REDACTED]" in result["notes"]
    assert result["nested"][0]["token"] == "[REDACTED]"


def test_decimal_readback_is_json_serializable() -> None:
    assert redact(Decimal("2")) == 2
    assert redact(Decimal("1.5")) == 1.5
    json.dumps(redact({"version": Decimal("2")}))


def test_writer_only_records_allowed_extras(tmp_path: Path) -> None:
    writer = EvidenceWriter(tmp_path / "evidence.jsonl", "run-1", "A")
    writer.record(
        "P04",
        subject="bob",
        domain="R",
        action="viewOntology",
        stage="cedar",
        expected="allow",
        actual="allow",
        probe_calls=1,
        access_key="secret-value",
    )
    lines = (tmp_path / "evidence.jsonl").read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[0])
    assert entry["probe_calls"] == 1
    assert "access_key" not in entry
    assert "secret-value" not in lines[0]
    assert "access_key" in writer.ignored_extras


def test_manifest_only_owns_registered_resources(tmp_path: Path) -> None:
    manifest = RunManifest("run-1", "A", path=tmp_path / "manifest.json")
    manifest.add("volume", "vs-poc01-a-run-1-data")
    assert manifest.owns("volume", "vs-poc01-a-run-1-data")
    assert not manifest.owns("container", "vs-poc01-a-run-1")
    assert not manifest.owns("volume", "existing-volume")
    data = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert data["created"][0]["name"] == "vs-poc01-a-run-1-data"
