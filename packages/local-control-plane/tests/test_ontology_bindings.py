# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.1: the six ontology bindings stay in parity with the generated OpenAPI.

The bindings are compared directly against the two Smithy-generated documents:
method, raw path, path parameters, required parameters, query parameters, the
POST request body requirement and the documented success status codes. The
ontology feature must add exactly these six operations and nothing else, must
not change the Profile/management sets, and the routes must stay conflict-free.
"""

from __future__ import annotations

import json
from pathlib import Path

from coa_local_control_plane.contract import (
    MANAGEMENT_OPERATION_BINDINGS,
    ONTOLOGY_OPERATION_BINDINGS,
    OPERATION_BINDINGS,
    build_route_table,
    normalize_path,
)

OPENAPI_DIR = Path(__file__).resolve().parents[3] / "smithy-generated" / "openapi" / "openapi"

# Success status per operation, per the generated contract (and design decision 2).
EXPECTED_SUCCESS_STATUS = {
    "ListOntologies": 200,
    "GetOntologyUploadUrl": 200,
    "IngestOntologyFromS3": 202,
    "GetIngestStatus": 200,
    "GetOntologyOverview": 200,
    "GetGraphClass": 200,
}

# Query parameter expectations per design decision 2 (names only; the contract
# marks ``uri``/``ontology_id`` required).
EXPECTED_QUERY_PARAMS = {
    "ListOntologies": {
        "ontology_type",
        "domain_tag",
        "uri",
        "source_registry",
        "license_tier",
        "limit",
        "nextToken",
        "maxResults",
    },
    "GetOntologyOverview": {"ontology_id", "limit", "offset", "sample"},
    "GetGraphClass": {"uri"},
}

# Only these query parameters are required by the contract; the ListOntologies
# filters (uri included) are optional.
REQUIRED_QUERY_PARAMS = {
    "GetOntologyOverview": {"ontology_id"},
    "GetGraphClass": {"uri"},
}


def _operations_by_id(filename: str) -> dict[str, dict]:
    document = json.loads((OPENAPI_DIR / filename).read_text(encoding="utf-8"))
    operations: dict[str, dict] = {}
    for path_item in document["paths"].values():
        for method, operation in path_item.items():
            if isinstance(operation, dict) and "operationId" in operation:
                operations[operation["operationId"]] = {"method": method.upper(), "operation": operation}
    return operations


def _table(ontology: bool, management: bool = False):
    return build_route_table(OPENAPI_DIR, management=management, ontology=ontology)


def _route_key(spec: dict[str, str]) -> str:
    """The table's normalized key for a binding spec."""
    return f"{spec['method']} {normalize_path(spec['path'])}"


def test_ontology_flag_adds_exactly_the_six_operations():
    without = _table(ontology=False, management=True)
    with_flags = _table(ontology=True, management=True)
    added = {key for key in with_flags if key not in without}
    expected = {_route_key(spec) for spec in ONTOLOGY_OPERATION_BINDINGS}
    assert added == expected, f"ontology flag must add exactly the six bound routes, got {added}"
    # The Profile reads and the two management bindings keep their keys.
    for spec in OPERATION_BINDINGS + MANAGEMENT_OPERATION_BINDINGS:
        key = _route_key(spec)
        assert key in without and key in with_flags


def test_six_bindings_parity_with_generated_contract():
    control = _operations_by_id("ControlPlaneService.openapi.json")
    data_layer = _operations_by_id("DataLayerService.openapi.json")
    table = _table(ontology=True)
    for spec in ONTOLOGY_OPERATION_BINDINGS:
        operation_id = spec["operation_id"]
        # The operation lives in the control-plane document and nowhere in the
        # data-layer document.
        assert operation_id in control, f"{operation_id} missing from the control-plane contract"
        assert operation_id not in data_layer, f"{operation_id} unexpectedly in the data-layer contract"
        entry = control[operation_id]
        binding = table[_route_key(spec)]
        assert binding.operation_id == operation_id
        assert binding.method == entry["method"] == spec["method"]
        assert binding.raw_path == spec["path"]
        assert binding.action == spec["action"]
        assert binding.resource_type == spec["resource_type"]

        operation = entry["operation"]
        # Path parameters: the binding's template params are exactly the
        # contract's required path parameters.
        contract_path_params = sorted(p["name"] for p in operation.get("parameters", []) if p.get("in") == "path")
        assert sorted(binding.param_names) == contract_path_params
        assert sorted(binding.required_params) == contract_path_params
        # Query parameters match the design expectations.
        contract_query = {p["name"]: p for p in operation.get("parameters", []) if p.get("in") == "query"}
        expected_query = EXPECTED_QUERY_PARAMS.get(operation_id)
        if expected_query is not None:
            assert set(contract_query) == expected_query, (
                f"{operation_id} query params drifted: {sorted(contract_query)}"
            )
            required_query = REQUIRED_QUERY_PARAMS.get(operation_id, set())
            for name in required_query:
                assert contract_query[name].get("required") is True, f"{operation_id}.{name} must be required"
            # Success status code and POST body requirement.
            assert str(EXPECTED_SUCCESS_STATUS[operation_id]) in operation.get("responses", {})
        if spec["method"] == "POST":
            request_body = operation.get("requestBody")
            assert request_body is not None and request_body.get("required") is True, (
                f"{operation_id} must carry a required JSON request body"
            )


def test_bound_routes_stay_conflict_free_with_management_and_ontology():
    table = _table(ontology=True, management=True)
    normalized = {}
    for binding in table.values():
        key = f"{binding.method} {binding.normalized_path}"
        assert key not in normalized, f"route conflict after binding: {key}"
        normalized[key] = binding.operation_id
    assert len(table) == len(OPERATION_BINDINGS) + len(MANAGEMENT_OPERATION_BINDINGS) + len(ONTOLOGY_OPERATION_BINDINGS)


def test_ontology_ids_may_contain_slashes_without_route_aliasing():
    """A fully encoded identifier must never collapse onto a shorter template."""
    # /ontologies/{ontologyId} is not locally bound; an encoded-slash id on a
    # GET under /ontologies must stay 404 territory (no binding matches), and
    # the ingest-status template still needs all three parameter segments.
    from coa_local_control_plane.contract import extract_path_params

    raw = "/namespaces/ns-1/ontologies/http%3A%2F%2Fexample.org%2Fa"
    assert extract_path_params("/namespaces/{namespaceId}/ontologies", raw) is None
    status = "/namespaces/ns-1/ontologies/http%3A%2F%2Fexample.org%2Fa/ingest-status/job-1"
    params = extract_path_params("/namespaces/{namespaceId}/ontologies/{ontologyId}/ingest-status/{jobId}", status)
    assert params == {
        "namespaceId": "ns-1",
        "ontologyId": "http%3A%2F%2Fexample.org%2Fa",
        "jobId": "job-1",
    }
