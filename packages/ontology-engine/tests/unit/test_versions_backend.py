# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the TTL deployment backend (coa_ontology.versions.backend)."""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from coa_ontology import dynamo_store
from coa_ontology.versions import backend, deploy, registry, storage

pytestmark = pytest.mark.unit

NS = "ns-1"
ONTO = "https://example.com/onto"
EX = "https://example.com/onto#"
TTL = f"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<{ONTO}> a owl:Ontology ; rdfs:label "Hospital" .
<{EX}Patient> a owl:Class ; rdfs:label "Patient" .
"""
R2RML = f"""@prefix rr: <http://www.w3.org/ns/r2rml#> .
<{EX}PatientMap> a rr:TriplesMap ;
    rr:logicalTable [ rr:tableName "patient" ] ;
    rr:subjectMap [ rr:class <{EX}Patient> ; rr:template "p/{{id}}" ] .
"""


class _InlineThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args = target, args

    def start(self):
        self._target(*self._args)


def _publish_version() -> int:
    version, _ = registry.reserve_next_version(
        NS, ontology_id=ONTO, source="PROPOSAL", source_proposal_id="p-1", created_by="alice"
    )
    files = {"ontology.ttl": TTL, "mappings.r2rml": R2RML}
    storage.write_snapshot(NS, version, files, json.dumps({"files": files, "ontologyId": ONTO}))
    registry.mark_published(NS, version, files=files, diff_summary={}, source_proposals=["p-1"])
    return version


def _fake_builder(namespace: str, version: int, deployment_id: str, staged_dir: Path, artifact_dir: Path) -> None:
    """Adapt the staged snapshot names and write a self-contained release, like the SDM glue."""
    (artifact_dir / "ontology.ttl").write_text((staged_dir / "ontology.ttl").read_text(encoding="utf-8"))
    (artifact_dir / "r2rml-mappings.ttl").write_text((staged_dir / "mappings.r2rml").read_text(encoding="utf-8"))
    doc = {
        "namespaceId": namespace,
        "domainKey": namespace,
        "release": "r-1",
        "model": {"code": "patient", "classIri": f"{EX}Patient", "columns": {}},
        "graphs": [
            {
                "file": "ontology.ttl",
                "ontologyId": "patient",
                "graphIri": f"urn:coa:graph:{namespace}:patient",
                "sha256": hashlib.sha256((artifact_dir / "ontology.ttl").read_bytes()).hexdigest(),
            }
        ],
    }
    (artifact_dir / "release.json").write_text(json.dumps(doc), encoding="utf-8")


class _ReaderServer:
    """A stand-in reader: resolves the candidate from the shared root and reports its digest."""

    def __init__(self, root: Path, *, digest_override: str | None = None) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 (http.server naming)
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                path = root / body["namespaceId"] / body["deploymentId"] / "release.json"
                digest = digest_override or hashlib.sha256(path.read_bytes()).hexdigest()
                payload = json.dumps({"ok": True, "digest": digest}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def _backend(tmp_path: Path, reader_urls: list[str], builder=_fake_builder) -> backend.TtlBackend:
    return backend.TtlBackend(
        release_root=tmp_path / "releases",
        builder=builder,
        reader_urls=reader_urls,
        verify_timeout=5.0,
    )


def _run_ttl_deployment(tmp_path: Path, version: int, reader_urls: list[str], builder=_fake_builder):
    deployment_id = registry.new_deployment_id()
    registry.acquire_deploy_lock(NS, deployment_id)
    registry.create_deployment(NS, deployment_id, version=version, requested_by="bob", acknowledged_breaking_metrics=[])
    ctx = backend.DeployContext(
        namespace=NS,
        deployment_id=deployment_id,
        version=version,
        deployed_by="bob",
        target=deploy._load_target(NS, version),
        active=registry.get_active(NS) or {},
    )
    _backend(tmp_path, reader_urls, builder).execute(ctx)
    return deployment_id


class TestSelection:
    def test_graph_is_the_default(self, monkeypatch):
        monkeypatch.delenv(backend.DEPLOY_BACKEND_ENV, raising=False)
        backend.reset_deploy_backend()
        assert backend.select_deploy_backend().name == "graph"

    def test_an_unknown_value_fails_at_startup(self, monkeypatch):
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "s3")
        backend.reset_deploy_backend()
        with pytest.raises(backend.DeployBackendConfigError):
            backend.select_deploy_backend()

    @pytest.mark.parametrize("missing", ["root", "builder", "readers"])
    def test_ttl_requires_every_configuration_part(self, monkeypatch, missing):
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "ttl")
        monkeypatch.setenv(backend.RELEASE_ROOT_ENV, "" if missing == "root" else "/tmp/releases")
        monkeypatch.setenv(backend.MANIFEST_BUILDER_ENV, "" if missing == "builder" else "json:dump")
        monkeypatch.setenv(backend.READER_VERIFY_URLS_ENV, "" if missing == "readers" else "http://127.0.0.1:1")
        monkeypatch.setattr(backend, "_resolve_builder", lambda spec: _fake_builder)
        backend.reset_deploy_backend()
        with pytest.raises(backend.DeployBackendConfigError):
            backend.select_deploy_backend()

    def test_an_unimportable_builder_fails_at_startup(self, monkeypatch):
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "ttl")
        monkeypatch.setenv(backend.RELEASE_ROOT_ENV, "/tmp/releases")
        monkeypatch.setenv(backend.MANIFEST_BUILDER_ENV, "no_such_module_0123:build")
        monkeypatch.setenv(backend.READER_VERIFY_URLS_ENV, "http://127.0.0.1:1")
        backend.reset_deploy_backend()
        with pytest.raises(backend.DeployBackendConfigError):
            backend.select_deploy_backend()

    def test_reset_allows_reselection(self, monkeypatch):
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "ttl")
        monkeypatch.setenv(backend.RELEASE_ROOT_ENV, "/tmp/releases")
        monkeypatch.setenv(backend.MANIFEST_BUILDER_ENV, "json:dump")
        monkeypatch.setenv(backend.READER_VERIFY_URLS_ENV, "http://127.0.0.1:1")
        monkeypatch.setattr(backend, "_resolve_builder", lambda spec: _fake_builder)
        backend.reset_deploy_backend()
        assert backend.select_deploy_backend().name == "ttl"
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "graph")
        backend.reset_deploy_backend()
        assert backend.select_deploy_backend().name == "graph"


class TestValidate:
    def _ctx(self, active: dict):
        return backend.DeployContext(
            namespace=NS,
            deployment_id="d-1",
            version=1,
            deployed_by="bob",
            target=SimpleNamespace(ontology_id=ONTO, classes=[f"{EX}Patient"], class_to_datasource={}),
            active=active,
        )

    def test_a_fresh_or_reset_namespace_is_accepted(self, versions_aws):
        registry.reset_active(NS)
        _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(self._ctx(registry.get_active(NS) or {}))
        _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(self._ctx({}))

    def test_a_bootstrap_or_ttl_lineage_is_accepted(self, versions_aws):
        _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(self._ctx({"version": 1, "deployment_id": "bootstrap"}))
        _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(
            self._ctx({"version": 1, "deployment_id": "d-1", "artifact_ref": "ns-1/d-1/release.json"})
        )

    def test_a_graph_served_lineage_is_refused(self, versions_aws):
        with pytest.raises(deploy.DeployConflictError):
            _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(
                self._ctx({"version": 1, "deployment_id": "20261229T000000Z-graph"})
            )

    def test_an_imported_ontology_is_refused(self, versions_aws):
        dynamo_store.put_ontology_registry(NS, "urn:imported", {"ontology_type": "user_created"})
        with pytest.raises(deploy.DeployConflictError):
            _backend(Path("/tmp"), ["http://127.0.0.1:1"]).validate(self._ctx({}))


class TestExecute:
    def test_execute_builds_the_release_and_commits_everything(self, versions_aws, tmp_path):
        version = _publish_version()
        reader = _ReaderServer(tmp_path / "releases")
        try:
            deployment_id = _run_ttl_deployment(tmp_path, version, [reader.url])
        finally:
            reader.close()
        active = registry.get_active(NS)
        assert active["version"] == version and active["deployment_id"] == deployment_id
        assert active["artifact_ref"] == f"{NS}/{deployment_id}/release.json" and active["digest"]
        row = registry.get_deployment(NS, deployment_id)
        assert row["status"] == registry.DEPLOYED and row["progress"]["commit"] == "done"
        assert registry.deploy_lock_holder(NS) is None
        artifact_dir = tmp_path / "releases" / NS / deployment_id
        release = json.loads((artifact_dir / "release.json").read_text())
        mapped = hashlib.sha256((artifact_dir / "ontology.ttl").read_bytes()).hexdigest()
        assert mapped == release["graphs"][0]["sha256"]

    def test_a_stale_artifact_fails_before_anything_is_served(self, versions_aws, tmp_path):
        version = _publish_version()
        reader = _ReaderServer(tmp_path / "releases", digest_override="wrong")
        try:
            with pytest.raises(Exception):  # noqa: B017 (the step wrapper raises its own error type)
                _run_ttl_deployment(tmp_path, version, [reader.url])
        finally:
            reader.close()
        assert registry.get_active(NS) is None
        assert registry.deploy_lock_holder(NS) is not None

    def test_an_unreachable_reader_fails_before_anything_is_served(self, versions_aws, tmp_path):
        version = _publish_version()
        with pytest.raises(Exception):  # noqa: B017
            _run_ttl_deployment(tmp_path, version, ["http://127.0.0.1:1"])
        assert registry.get_active(NS) is None

    def test_a_failing_builder_fails_before_anything_is_served(self, versions_aws, tmp_path):
        version = _publish_version()

        def broken(**kwargs):
            raise RuntimeError("builder refused")

        with pytest.raises(Exception):  # noqa: B017
            _run_ttl_deployment(tmp_path, version, [], builder=broken)
        assert registry.get_active(NS) is None

    def test_the_full_entry_commits_inline(self, versions_aws, tmp_path, monkeypatch):
        version = _publish_version()
        dynamo_store.put_ontology_registry(NS, ONTO, {"ontology_type": "induced", "status": "ready"})
        reader = _ReaderServer(tmp_path / "releases")
        monkeypatch.setenv(backend.DEPLOY_BACKEND_ENV, "ttl")
        monkeypatch.setenv(backend.RELEASE_ROOT_ENV, str(tmp_path / "releases"))
        monkeypatch.setenv(backend.MANIFEST_BUILDER_ENV, "json:dump")
        monkeypatch.setenv(backend.READER_VERIFY_URLS_ENV, reader.url)
        monkeypatch.setattr(backend, "_resolve_builder", lambda spec: _fake_builder)
        monkeypatch.setattr(deploy, "Thread", _InlineThread)
        monkeypatch.setattr(deploy, "_STEP_BACKOFF_SECONDS", 0)
        backend.reset_deploy_backend()
        try:
            deployment_id = deploy.start_deployment(NS, version, requested_by="bob")
        finally:
            reader.close()
            backend.reset_deploy_backend()
        assert registry.get_active(NS)["artifact_ref"] == f"{NS}/{deployment_id}/release.json"
        assert registry.get_deployment(NS, deployment_id)["status"] == registry.DEPLOYED
