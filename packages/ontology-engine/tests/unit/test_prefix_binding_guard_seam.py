# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Native seam regression for the namespace prefix-binding guards.

``induce_catalog`` and ``proposals`` expose a module-level
``_prefix_binding_guard`` that the self-hosted assembly injects at startup
(deploy/macos/vs-onto-engine-local/ontology_prefix_bootstrap.py). These tests pin
the native side of that interface: the default ``None`` keeps every path
byte-identical, a set guard runs before ANY dispatch or accept write, its
return value replaces the request's prefix for every strategy, and a guard
refusal produces no side effect (no bridge/unstructured start, no induction
lock, no publish).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from coa_common.constants import GRAPH_BASE_URI
from coa_ontology import induce_catalog, proposals
from coa_ontology.induce_catalog import WorkbenchInductionRequest, start_induction
from coa_ontology.versions import deploy, publish
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

_NS = "ns-1"
_PREFIX = f"{GRAPH_BASE_URI}/namespace/{_NS}/ontology/induced#"
_CONFIRMED = "http://coa.local/pc#"


@pytest.fixture(autouse=True)
def _guard_default_none():
    """Keep the module attribute native between tests whatever a test set."""
    induce_catalog._prefix_binding_guard = None
    proposals._prefix_binding_guard = None
    yield
    induce_catalog._prefix_binding_guard = None
    proposals._prefix_binding_guard = None


def _request_with_config(config: dict) -> MagicMock:
    req = MagicMock()
    req.app.state.config = config
    return req


def _dispatch_unstructured(body: WorkbenchInductionRequest):
    """Run start_induction to the unstructured dispatch with the store mocked."""
    with (
        patch.object(induce_catalog, "dynamo_store", autospec=True) as store,
        patch("coa_ontology.inducer.routers.induce_unstructured.start_unstructured_job") as start,
    ):
        start.return_value = SimpleNamespace(job_id="j", status="pending")
        req = _request_with_config({"neptune_endpoint": "arn:aws:neptune-graph:us-east-1:000000000000:graph/g-test123"})
        start_induction(body=body, request=req, namespace=_NS)
        return store, start


class TestInduceCatalogDispatchSeam:
    def test_guard_none_keeps_native_dispatch(self):
        body = WorkbenchInductionRequest(
            datasource_ids=["ds-1"], ontology_uri_prefix=_PREFIX, strategy="unstructured_lexical_graph"
        )
        _store, start = _dispatch_unstructured(body)
        start.assert_called_once()
        assert start.call_args.kwargs["body"].ontology_uri_prefix == _PREFIX

    def test_guard_result_replaces_prefix_for_unstructured(self):
        guard = MagicMock(return_value=_CONFIRMED)
        induce_catalog._prefix_binding_guard = guard
        body = WorkbenchInductionRequest(
            datasource_ids=["ds-1"],
            ontology_uri_prefix=_PREFIX,  # an old client's stale value
            strategy="unstructured_lexical_graph",
        )
        _store, start = _dispatch_unstructured(body)
        guard.assert_called_once_with(_NS, _PREFIX)
        start.assert_called_once()
        assert start.call_args.kwargs["body"].ontology_uri_prefix == _CONFIRMED

    def test_guard_result_replaces_prefix_for_bridge(self):
        guard = MagicMock(return_value=_CONFIRMED)
        induce_catalog._prefix_binding_guard = guard
        body = WorkbenchInductionRequest(
            datasource_ids=["ds-1"], ontology_uri_prefix=_PREFIX, strategy="bridge_to_tables"
        )
        with (
            patch.object(induce_catalog, "dynamo_store", autospec=True),
            patch("coa_ontology.inducer.bridge.service.start_bridge_job") as start_bridge,
            patch.object(
                induce_catalog,
                "_schemas_mod",
                SimpleNamespace(JobResponse=lambda **kw: kw, JobStatus=SimpleNamespace(PENDING="pending")),
            ),
        ):
            start_bridge.return_value = "bridge-job"
            req = _request_with_config({})
            result = start_induction(body=body, request=req, namespace=_NS)
        guard.assert_called_once_with(_NS, _PREFIX)
        assert start_bridge.call_args.args[1] == _CONFIRMED
        assert result["job_id"] == "bridge-job"

    def test_guard_refusal_before_dispatch_has_no_side_effect(self):
        guard = MagicMock(side_effect=HTTPException(409, {"code": "prefix_not_configured"}))
        induce_catalog._prefix_binding_guard = guard
        body = WorkbenchInductionRequest(
            datasource_ids=["ds-1"], ontology_uri_prefix=_PREFIX, strategy="unstructured_lexical_graph"
        )
        with pytest.raises(HTTPException) as excinfo:
            _dispatch_unstructured(body)
        assert excinfo.value.status_code == 409
        assert excinfo.value.detail == {"code": "prefix_not_configured"}

    def test_guard_refusal_before_structured_lock_has_no_side_effect(self):
        """The guard precedes the in-flight lock: nothing is written on refusal."""
        guard = MagicMock(side_effect=HTTPException(409, {"code": "prefix_mismatch"}))
        induce_catalog._prefix_binding_guard = guard
        body = WorkbenchInductionRequest(datasource_ids=["ds-1"], ontology_uri_prefix=_PREFIX)
        with patch.object(induce_catalog, "dynamo_store", autospec=True) as store:
            req = _request_with_config({})
            with pytest.raises(HTTPException):
                start_induction(body=body, request=req, namespace=_NS)
        store.acquire_induction_lock.assert_not_called()


_ONTO = "https://example.com/onto"
_TTL = f"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<{_ONTO}> a owl:Ontology .
<{_ONTO}#Patient> a owl:Class ; rdfs:label "Patient" .
"""
_R2RML = f"""@prefix rr: <http://www.w3.org/ns/r2rml#> .
<{_ONTO}#PatientMap> a rr:TriplesMap ;
    rr:logicalTable [ rr:tableName "patient" ] ;
    rr:subjectMap [ rr:class <{_ONTO}#Patient> ; rr:template "p/{{id}}" ] .
"""


class _InlineThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


def _seed_proposal(aws, proposal_id: str = "p-1", ontology_id: str = _ONTO) -> None:
    aws.table.put_item(
        Item={
            "PK": f"{_NS}#PROPOSAL#{proposal_id}",
            "SK": "META",
            "proposal_id": proposal_id,
            "job_id": f"job-{proposal_id}",
            "namespace": _NS,
            "ontology_id": ontology_id,
            "status": "pending",
            "ontology_turtle": _TTL,
            "ontology_r2rml": _R2RML,
            "metadata": {"label": "Induced", "datasource_ids": ["ds-1"]},
        }
    )


@pytest.fixture
def accept_client(versions_aws):
    from coa_ontology.proposals import router

    app = FastAPI()
    app.include_router(router, prefix="/ontology/proposals")
    start = MagicMock(return_value="d-1")
    with (
        patch.object(proposals, "Thread", _InlineThread),
        patch("coa_ontology.proposals._generate_schema_sql", return_value=None),
        patch.object(deploy, "start_deployment", start),
        patch.object(proposals, "_ACCEPT_FLIP_BACKOFF_SECONDS", 0),
    ):
        yield TestClient(app), versions_aws


@pytest.fixture
def fake_publish():
    with patch.object(publish, "publish_version", MagicMock(return_value=1)) as fake:
        yield fake


class TestProposalsAcceptSeam:
    def test_guard_none_keeps_native_accept(self, accept_client, fake_publish):
        client, aws = accept_client
        _seed_proposal(aws)
        resp = client.post("/ontology/proposals/p-1/accept", params={"namespace": _NS})
        assert resp.status_code == 202
        fake_publish.assert_called_once()
        assert fake_publish.call_args.args[0].ontology_id == _ONTO

    def test_guard_receives_proposal_and_target_before_publish(self, accept_client, fake_publish):
        client, aws = accept_client
        _seed_proposal(aws)
        guard = MagicMock()
        proposals._prefix_binding_guard = guard
        resp = client.post("/ontology/proposals/p-1/accept", params={"namespace": _NS})
        assert resp.status_code == 202
        guard.assert_called_once_with(_NS, _ONTO, _ONTO)
        fake_publish.assert_called_once()

    def test_guard_refusal_blocks_publish_and_keeps_status(self, accept_client, fake_publish):
        client, aws = accept_client
        _seed_proposal(aws)
        proposals._prefix_binding_guard = MagicMock(side_effect=HTTPException(409, {"code": "prefix_mismatch"}))
        resp = client.post("/ontology/proposals/p-1/accept", params={"namespace": _NS})
        assert resp.status_code == 409
        assert resp.json()["detail"] == {"code": "prefix_mismatch"}
        fake_publish.assert_not_called()
        row = aws.table.get_item(Key={"PK": f"{_NS}#PROPOSAL#p-1", "SK": "META"})["Item"]
        assert row["status"] == "pending"

    def test_explicit_merge_target_reaches_guard(self, accept_client, fake_publish):
        client, aws = accept_client
        _seed_proposal(aws, ontology_id=_CONFIRMED)
        guard = MagicMock()
        proposals._prefix_binding_guard = guard
        resp = client.post("/ontology/proposals/p-1/accept", params={"namespace": _NS}, json={"ontology_id": _ONTO})
        assert resp.status_code == 202
        guard.assert_called_once_with(_NS, _CONFIRMED, _ONTO)
