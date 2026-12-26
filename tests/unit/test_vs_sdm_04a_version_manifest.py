# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Regression coverage for discovery contract snapshots."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# isort: off
from vs_sdm_02_harness import CODE, NS, SRC

from sdm_connector.version_manifest import VersionManifest
# isort: on


def test_snapshot_survives_replacement_and_is_scope_bound(tmp_path: Path) -> None:
    manifest = VersionManifest(tmp_path / "manifest.json")
    original = {"namespaceId": NS, "sourceId": SRC, "code": CODE, "columns": [{"name": "id", "dataType": "BIGINT"}]}
    first = manifest.record(original)
    repeated = manifest.record(original)
    changed = manifest.record({**original, "columns": [{"name": "id", "dataType": "VARCHAR"}]})

    assert first is not None and changed is not None
    assert first["contractDigest"] == repeated["contractDigest"]
    assert first["contractDigest"] != changed["contractDigest"]
    snapshot = manifest.snapshot(NS, SRC, CODE, first["contractDigest"])
    assert snapshot is not None
    assert snapshot["columns"] == original["columns"]
    entry = manifest.entry(NS, SRC, CODE)
    assert entry is not None
    assert entry["contractDigest"] == changed["contractDigest"]
    assert manifest.snapshot("another-domain", SRC, CODE, first["contractDigest"]) is None


def test_concurrent_manifest_instances_preserve_distinct_entries(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"

    def write(index: int) -> None:
        VersionManifest(path).record({"namespaceId": NS, "sourceId": SRC, "code": f"model-{index}"})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(40)))

    manifest = VersionManifest(path)
    assert all(manifest.entry(NS, SRC, f"model-{i}") is not None for i in range(40))
