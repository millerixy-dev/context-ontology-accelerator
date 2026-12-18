# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delivering the Cypher model through ``release_files`` in a fresh release B.

Release B carries the S2 schema, mapping and the zh-CN lexicon as release-local
artifacts. The manifest records each artifact's path, byte length and SHA-256;
the verification report pins the schema and mapping digests. A release missing a
piece, a manifest whose bookkeeping disagrees with the bytes on disk, and any
attempt to overwrite an existing release are all refusals — the release is the
unit of change, never an in-place edit.
"""

from __future__ import annotations

import json

import pytest
from coa_model_runtime import LocalArtifacts, ReleaseExistsError, sha256
from coa_serve.tier2.cypher.model_reader import (
    LEXICON_ARTIFACT,
    MAPPING_ARTIFACT,
    SCHEMA_ARTIFACT,
    ModelUnavailableError,
)

from .vs02_fixtures import (
    DOMAIN,
    NAMESPACE_ID,
    RELEASE,
    bind,
    build_state,
    lexicon_bytes,
    manifest_of,
    reader,
)

pytestmark = pytest.mark.unit

_ARTIFACTS = (SCHEMA_ARTIFACT, MAPPING_ARTIFACT, LEXICON_ARTIFACT)


@pytest.fixture(autouse=True)
def _reader_credentials(monkeypatch):
    """The server-side reader identity the online probe requires."""
    monkeypatch.setenv("COA_VS01_READER_USER", "coa-reader")
    monkeypatch.setenv("COA_VS01_READER_PASSWORD", "unit-test-reader")


@pytest.fixture
def bound(tmp_path):
    """A state directory whose release is deployed and bound, with report digests."""
    state = build_state(tmp_path)
    bind(state)
    state["report_schema_sha256"] = sha256(state["schema"])
    state["report_mapping_sha256"] = sha256(state["mapping"])
    return state


def _entry(manifest: dict, name: str) -> dict:
    entry = next(
        (item for item in manifest.get("releaseArtifacts", []) if isinstance(item, dict) and item.get("name") == name),
        None,
    )
    assert entry is not None, f"manifest has no releaseArtifacts entry for {name}"
    return entry


def _rewrite_manifest(state: dict, mutate) -> None:
    """Rewrite the manifest on disk without touching the control library.

    ``verify_release`` compares the manifest's recorded bookkeeping against the
    bytes on disk, and the reader compares the manifest digest against the one
    the binding registered — a rewritten manifest must fail one of the two.
    """
    path = state["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    mutate(manifest)
    path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


class TestReleaseArtifactsBookkeeping:
    def test_every_artifact_is_listed_with_path_bytes_and_digest(self, bound):
        manifest = manifest_of(bound)
        names = {item["name"] for item in manifest["releaseArtifacts"]}
        assert names == set(_ARTIFACTS)
        for name in _ARTIFACTS:
            entry = _entry(manifest, name)
            assert entry["path"] == f"releases/{RELEASE}/{name}"
            file = bound["state"] / "ontologies" / DOMAIN / entry["path"]
            assert entry["bytes"] == len(file.read_bytes()) == file.stat().st_size
            assert sha256(file.read_bytes()) == entry["sha256"]

    def test_the_report_digests_match_the_delivered_artifacts(self, bound):
        manifest = manifest_of(bound)
        assert bound["report_schema_sha256"] == _entry(manifest, SCHEMA_ARTIFACT)["sha256"]
        assert bound["report_mapping_sha256"] == _entry(manifest, MAPPING_ARTIFACT)["sha256"]

    def test_the_lexicon_is_the_delivered_artifact(self, bound):
        path = bound["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / LEXICON_ARTIFACT
        lexicon = json.loads(path.read_bytes())
        assert lexicon == json.loads(lexicon_bytes())
        assert lexicon["domain"] == DOMAIN
        assert lexicon["release"] == RELEASE
        # Business terms bind to full IRIs; physical fields never appear here.
        text = json.dumps(lexicon, ensure_ascii=False)
        for physical in ("SalesOrder", "order_id", "amount_cents", "order_status"):
            assert physical not in text


class TestMissingPieces:
    @pytest.mark.parametrize("missing", [SCHEMA_ARTIFACT, MAPPING_ARTIFACT])
    def test_a_release_missing_schema_or_mapping_is_refused_at_read_time(self, tmp_path, missing):
        # The gap is built into the release atomically, so the registered digest
        # still matches; only reading the model catches it.
        state = build_state(tmp_path, omit=(missing,))
        bind(state)
        with pytest.raises(ModelUnavailableError) as caught:
            reader(state).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_missing_artifact:")

    def test_a_release_without_a_lexicon_is_refused_at_read_time(self, tmp_path):
        state = build_state(tmp_path, with_lexicon=False)
        bind(state)
        with pytest.raises(ModelUnavailableError) as caught:
            reader(state).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_missing_artifact:")


class TestManifestTampering:
    def test_a_manifest_length_that_disagrees_with_the_bytes_is_refused(self, bound):
        _rewrite_manifest(bound, lambda m: _entry(m, SCHEMA_ARTIFACT).__setitem__("bytes", 1))
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_verify:")

    def test_a_manifest_digest_that_disagrees_with_the_bytes_is_refused(self, bound):
        _rewrite_manifest(bound, lambda m: _entry(m, LEXICON_ARTIFACT).__setitem__("sha256", sha256(b"other")))
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_verify:")


class TestNoOverwrite:
    def test_an_existing_release_refuses_a_second_write(self, bound):
        artifacts = LocalArtifacts(bound["state"])
        manifest_path = bound["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / "manifest.json"
        before = manifest_path.read_bytes()
        with pytest.raises(ReleaseExistsError):
            artifacts.write_release(DOMAIN, RELEASE, bound["entries"], release_files={SCHEMA_ARTIFACT: b"replacement"})
        assert manifest_path.read_bytes() == before

    def test_a_mapping_change_requires_a_new_release_not_an_edit(self, bound):
        # The delivered mapping is the verified one; touching it in place is a refusal.
        path = bound["state"] / "ontologies" / DOMAIN / "releases" / RELEASE / MAPPING_ARTIFACT
        mapping = json.loads(path.read_bytes())
        mapping["nodes"]["SalesOrder"]["fields"]["amount_cents"]["unit"] = "yuan"
        path.write_bytes(json.dumps(mapping).encode())
        with pytest.raises(ModelUnavailableError) as caught:
            reader(bound).read(NAMESPACE_ID)
        assert caught.value.reason.startswith("release_verify:")
