# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for immutable revisions and atomic release manifests.

Covers task 2.2 of openspec/changes/vs01-neo4j-model-discovery: revisions and
release manifests are immutable, every artifact's byte length and SHA-256 are
fixed in the manifest, and a tampered or truncated artifact never passes for
deployable. A process restart reads the same snapshots back, and an interrupted
publish leaves at most hidden staging garbage — never a usable-but-incomplete
release.

Everything runs offline against a temporary state directory: no network, no
login, no cloud authorization.
"""

from __future__ import annotations

import json
import os

import pytest

pytestmark = pytest.mark.unit

from coa_ontology.local.artifacts import (
    MANIFEST_NAME,
    ArtifactExistsError,
    GraphEntry,
    LocalArtifacts,
    ManifestIncompleteError,
    ManifestTamperedError,
    ReleaseExistsError,
)
from coa_ontology.local.graphs import graph_iri_for

DOMAIN = "retail"
ONTOLOGY = "sales"
GRAPH_IRI = graph_iri_for(DOMAIN, ONTOLOGY)

TTL_V1 = "@prefix ex: <https://example.org/sales#> .\nex:Order a <http://www.w3.org/2002/07/owl#Class> .\n"
TTL_V2 = TTL_V1 + "ex:Return a <http://www.w3.org/2002/07/owl#Class> .\n"


@pytest.fixture
def store(tmp_path):
    """An artifact store rooted at a state directory outside the source tree."""
    return LocalArtifacts(tmp_path / "state")


def revision_path(store: LocalArtifacts, ontology: str, revision: str):
    return store._root / DOMAIN / "definitions" / ontology / revision


def release_path(store: LocalArtifacts, release: str):
    return store._root / DOMAIN / "releases" / release


# ── revisions are immutable ──────────────────────────────────────────────────


def test_revision_is_written_and_read_back(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})

    assert store.revision_files(DOMAIN, ONTOLOGY, "v1") == ["ontology.ttl"]
    assert store.read_revision_file(DOMAIN, ONTOLOGY, "v1", "ontology.ttl") == TTL_V1


def test_repeated_revision_write_is_refused(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})

    with pytest.raises(ArtifactExistsError):
        store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V2})

    # The original content survives the refused overwrite.
    assert store.read_revision_file(DOMAIN, ONTOLOGY, "v1", "ontology.ttl") == TTL_V1


def test_a_second_revision_does_not_touch_the_first(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.save_revision(DOMAIN, ONTOLOGY, "v2", {"ontology.ttl": TTL_V2})

    assert store.read_revision_file(DOMAIN, ONTOLOGY, "v1", "ontology.ttl") == TTL_V1
    assert store.read_revision_file(DOMAIN, ONTOLOGY, "v2", "ontology.ttl") == TTL_V2


def test_absent_revision_reads_as_empty(store):
    assert store.revision_files(DOMAIN, ONTOLOGY, "v1") == []
    assert store.read_revision_file(DOMAIN, ONTOLOGY, "v1", "ontology.ttl") is None


@pytest.mark.parametrize("bad", [".", "..", "a/b", "../escape", "a\\b", ""])
def test_illegal_domain_or_ontology_segment_is_rejected(store, bad):
    with pytest.raises(ValueError):
        store.save_revision(bad, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    with pytest.raises(ValueError):
        store.save_revision(DOMAIN, bad, "v1", {"ontology.ttl": TTL_V1})


@pytest.mark.parametrize("bad", ["v", "1", "v1.2", "latest", "v-1", ""])
def test_illegal_revision_name_is_rejected(store, bad):
    with pytest.raises(ValueError):
        store.save_revision(DOMAIN, ONTOLOGY, bad, {"ontology.ttl": TTL_V1})


@pytest.mark.parametrize("bad", ["../escape.ttl", "a/b.ttl", "", ".", ".."])
def test_illegal_artifact_file_name_is_rejected(store, bad):
    with pytest.raises(ValueError):
        store.save_revision(DOMAIN, ONTOLOGY, "v1", {bad: TTL_V1})


def test_empty_revision_is_rejected(store):
    with pytest.raises(ValueError):
        store.save_revision(DOMAIN, ONTOLOGY, "v1", {})


def test_optional_shapes_file_is_stored_beside_the_ontology(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1, "shapes.ttl": "# shapes\n"})

    assert store.revision_files(DOMAIN, ONTOLOGY, "v1") == ["ontology.ttl", "shapes.ttl"]


# ── manifests fix path, length and digest ────────────────────────────────────


def test_manifest_records_path_length_and_digest(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    manifest = store.read_release_manifest(DOMAIN, "A")
    graph = manifest["graphs"][0]

    assert graph["ontologyId"] == ONTOLOGY
    assert graph["graphIri"] == GRAPH_IRI
    assert graph["revision"] == "v1"
    artifact = graph["artifacts"][0]
    assert artifact["name"] == "ontology.ttl"
    assert artifact["path"] == f"definitions/{ONTOLOGY}/v1/ontology.ttl"
    assert artifact["bytes"] == len(TTL_V1.encode("utf-8"))
    assert len(artifact["sha256"]) == 64


def test_manifest_is_written_last_and_the_directory_appears_atomically(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    final = store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    assert final == release_path(store, "A")
    assert (final / MANIFEST_NAME).is_file()
    # No staging directory survives a completed publish.
    leftovers = [p.name for p in final.parent.iterdir() if p.name.startswith(".staging-")]
    assert leftovers == []


def test_release_local_artifacts_get_the_same_bookkeeping(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(
        DOMAIN,
        "A",
        [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")],
        release_files={"lpg-schema.yaml": "version: 1\n"},
    )

    manifest = store.read_release_manifest(DOMAIN, "A")
    entry = manifest["releaseArtifacts"][0]

    assert entry["name"] == "lpg-schema.yaml"
    assert entry["path"] == "releases/A/lpg-schema.yaml"
    assert entry["bytes"] == len(b"version: 1\n")
    store.verify_release(DOMAIN, "A")


def test_release_may_not_be_overwritten(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    with pytest.raises(ReleaseExistsError):
        store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])


def test_release_referencing_an_absent_revision_is_refused(store):
    with pytest.raises(ManifestIncompleteError):
        store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    assert not release_path(store, "A").exists()


def test_empty_release_is_refused(store):
    with pytest.raises(ValueError):
        store.write_release(DOMAIN, "A", [])


def test_release_b_reuses_the_unchanged_revision(store):
    """Design: B explicitly references the three revisions it does not change."""
    store.save_revision(DOMAIN, "customer", "v1", {"ontology.ttl": TTL_V1})
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.save_revision(DOMAIN, ONTOLOGY, "v2", {"ontology.ttl": TTL_V2})

    store.write_release(
        DOMAIN,
        "A",
        [
            GraphEntry("customer", graph_iri_for(DOMAIN, "customer"), "v1"),
            GraphEntry(ONTOLOGY, GRAPH_IRI, "v1"),
        ],
    )
    store.write_release(
        DOMAIN,
        "B",
        [
            GraphEntry("customer", graph_iri_for(DOMAIN, "customer"), "v1"),
            GraphEntry(ONTOLOGY, GRAPH_IRI, "v2"),
        ],
    )

    a = store.read_release_manifest(DOMAIN, "A")
    b = store.read_release_manifest(DOMAIN, "B")
    a_customer = next(g for g in a["graphs"] if g["ontologyId"] == "customer")
    b_customer = next(g for g in b["graphs"] if g["ontologyId"] == "customer")

    # The unchanged graph keeps the identical artifact digest across releases.
    assert a_customer["artifacts"] == b_customer["artifacts"]
    assert a["graphs"][1]["revision"] == "v1"
    assert b["graphs"][1]["revision"] == "v2"


# ── verification ─────────────────────────────────────────────────────────────


def test_verify_accepts_an_untouched_release(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    store.verify_release(DOMAIN, "A")


def test_verify_rejects_a_tampered_artifact(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])
    (revision_path(store, ONTOLOGY, "v1") / "ontology.ttl").write_text("tampered", encoding="utf-8")

    with pytest.raises(ManifestTamperedError):
        store.verify_release(DOMAIN, "A")


def test_verify_rejects_a_truncated_artifact(store):
    """Same byte count is not enough; the digest is checked too."""
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])
    path = revision_path(store, ONTOLOGY, "v1") / "ontology.ttl"
    path.write_bytes(b"x" * len(TTL_V1.encode("utf-8")))

    with pytest.raises(ManifestTamperedError):
        store.verify_release(DOMAIN, "A")


def test_verify_rejects_a_missing_artifact(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])
    (revision_path(store, ONTOLOGY, "v1") / "ontology.ttl").unlink()

    with pytest.raises(ManifestTamperedError):
        store.verify_release(DOMAIN, "A")


def test_verify_rejects_a_manifest_path_escaping_the_domain(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    manifest_path = release_path(store, "A") / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["graphs"][0]["artifacts"][0]["path"] = "../../other/ontology.ttl"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ManifestTamperedError):
        store.verify_release(DOMAIN, "A")


# ── missing or unreadable manifests ──────────────────────────────────────────


def test_unpublished_release_reads_as_none(store):
    assert store.read_release_manifest(DOMAIN, "A") is None
    assert store.manifest_sha256(DOMAIN, "A") is None


def test_release_directory_without_a_manifest_is_incomplete(store):
    """A residual directory is never treated as an effective release."""
    release_path(store, "A").mkdir(parents=True)

    with pytest.raises(ManifestIncompleteError):
        store.read_release_manifest(DOMAIN, "A")


def test_unreadable_manifest_is_incomplete(store):
    release_path(store, "A").mkdir(parents=True)
    (release_path(store, "A") / MANIFEST_NAME).write_text("{not json", encoding="utf-8")

    with pytest.raises(ManifestIncompleteError):
        store.read_release_manifest(DOMAIN, "A")


def test_mismatched_manifest_is_incomplete(store):
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    manifest_path = release_path(store, "A") / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["release"] = "B"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ManifestIncompleteError):
        store.read_release_manifest(DOMAIN, "A")


def test_verify_rejects_an_unpublished_release(store):
    with pytest.raises(ManifestIncompleteError):
        store.verify_release(DOMAIN, "A")


# ── interrupted writes leave no usable release ───────────────────────────────


def test_interrupted_publish_leaves_no_release_directory(store, monkeypatch):
    """A failure before the rename must not leave a partial release behind."""
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "rename", boom)

    with pytest.raises(OSError):
        store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    assert not release_path(store, "A").exists()
    # The staging directory is cleaned up, so no half-written release is visible.
    leftovers = [p.name for p in (store._root / DOMAIN / "releases").iterdir()]
    assert leftovers == []


def test_interrupted_revision_save_leaves_no_partial_revision(store, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "rename", boom)

    with pytest.raises(OSError):
        store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})

    assert not revision_path(store, ONTOLOGY, "v1").exists()
    assert store.revision_files(DOMAIN, ONTOLOGY, "v1") == []


def test_residual_staging_directory_is_not_an_effective_release(store):
    """Design: 不从残缺目录推断新版本已生效."""
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    releases = store._root / DOMAIN / "releases"
    releases.mkdir(parents=True)
    (releases / ".staging-A-deadbeef").mkdir()

    assert store.read_release_manifest(DOMAIN, "A") is None
    with pytest.raises(ManifestIncompleteError):
        store.verify_release(DOMAIN, "A")


# ── restart reads the same snapshots back ────────────────────────────────────


def test_restart_reads_revisions_and_manifests_back(tmp_path):
    state = tmp_path / "state"
    first = LocalArtifacts(state)
    first.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    first.save_revision(DOMAIN, ONTOLOGY, "v2", {"ontology.ttl": TTL_V2})
    first.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])
    first.write_release(DOMAIN, "B", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v2")])
    digest_a = first.manifest_sha256(DOMAIN, "A")

    # A fresh instance is what a restarted publish process sees.
    second = LocalArtifacts(state)

    assert second.read_revision_file(DOMAIN, ONTOLOGY, "v1", "ontology.ttl") == TTL_V1
    assert second.read_revision_file(DOMAIN, ONTOLOGY, "v2", "ontology.ttl") == TTL_V2
    assert second.manifest_sha256(DOMAIN, "A") == digest_a
    assert second.read_release_manifest(DOMAIN, "B")["graphs"][0]["revision"] == "v2"
    second.verify_release(DOMAIN, "A")
    second.verify_release(DOMAIN, "B")


def test_both_releases_stay_readable_after_restart(tmp_path):
    """Spec: 可按业务域和版本读回 A 与 B 各自完整的本体和摘要，两份内容互不覆盖."""
    state = tmp_path / "state"
    store = LocalArtifacts(state)
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.save_revision(DOMAIN, ONTOLOGY, "v2", {"ontology.ttl": TTL_V2})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])
    store.write_release(DOMAIN, "B", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v2")])

    restarted = LocalArtifacts(state)
    a = restarted.read_release_manifest(DOMAIN, "A")["graphs"][0]["artifacts"][0]
    b = restarted.read_release_manifest(DOMAIN, "B")["graphs"][0]["artifacts"][0]

    assert a["sha256"] != b["sha256"]
    assert a["path"] == f"definitions/{ONTOLOGY}/v1/ontology.ttl"
    assert b["path"] == f"definitions/{ONTOLOGY}/v2/ontology.ttl"


def test_an_invalid_release_does_not_invalidate_the_valid_one(tmp_path):
    """Spec: 原有效版本和已验证的历史快照保持可追溯."""
    state = tmp_path / "state"
    store = LocalArtifacts(state)
    store.save_revision(DOMAIN, ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release(DOMAIN, "A", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v1")])

    # A corrupt candidate B appears next to the valid A.
    store.save_revision(DOMAIN, ONTOLOGY, "v2", {"ontology.ttl": TTL_V2})
    store.write_release(DOMAIN, "B", [GraphEntry(ONTOLOGY, GRAPH_IRI, "v2")])
    (revision_path(store, ONTOLOGY, "v2") / "ontology.ttl").write_text("tampered", encoding="utf-8")

    with pytest.raises(ManifestTamperedError):
        store.verify_release(DOMAIN, "B")
    # A is untouched and still verifies.
    store.verify_release(DOMAIN, "A")


# ── domains stay isolated ────────────────────────────────────────────────────


def test_two_domains_keep_separate_directories(store):
    store.save_revision("retail", ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.save_revision("logistics", ONTOLOGY, "v1", {"ontology.ttl": TTL_V2})

    assert store.read_revision_file("retail", ONTOLOGY, "v1", "ontology.ttl") == TTL_V1
    assert store.read_revision_file("logistics", ONTOLOGY, "v1", "ontology.ttl") == TTL_V2


def test_the_same_release_name_may_exist_in_two_domains(store):
    store.save_revision("retail", ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.save_revision("logistics", ONTOLOGY, "v1", {"ontology.ttl": TTL_V1})
    store.write_release("retail", "A", [GraphEntry(ONTOLOGY, graph_iri_for("retail", ONTOLOGY), "v1")])
    store.write_release("logistics", "A", [GraphEntry(ONTOLOGY, graph_iri_for("logistics", ONTOLOGY), "v1")])

    assert store.read_release_manifest("retail", "A")["graphs"][0]["graphIri"].endswith("/retail/sales")
    assert store.read_release_manifest("logistics", "A")["graphs"][0]["graphIri"].endswith("/logistics/sales")
