# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Handler tests for the two local processors: grants(me) and namespaces."""

from __future__ import annotations

import pytest
from coa_local_control_plane.config import GRANTS_PAGE_MAX
from coa_local_control_plane.cursor import CursorStore
from coa_local_control_plane.handlers import (
    ListingDeps,
    OperationError,
    list_namespaces,
    list_principal_grants_me,
)
from conftest import (
    Backend,
    NamespacesDAO,
    R,
    add_field_overrides,
    console_namespaces,
    domain_role_copies,
)


def _deps(backend: Backend, namespaces: NamespacesDAO | None = None) -> ListingDeps:
    return ListingDeps(
        authz=backend.service(),
        roles_dao=None,
        namespaces_dao=namespaces,
        cursors=CursorStore(ttl_s=300, max_entries=64),
    )


# ---------------------------------------------------------------------------
# ListPrincipalGrants(me)


def test_grants_me_requires_the_me_sentinel(backend: Backend, identity_factory):
    with pytest.raises(OperationError) as excinfo:
        list_principal_grants_me(
            deps=_deps(backend),
            identity=identity_factory("bob"),
            restrictions=None,
            query_params={},
            principal_id="alice",
        )
    assert excinfo.value.status == 403
    assert excinfo.value.reason == "self-only"


def test_grants_me_multi_sees_both_domains_with_field_visibility(backend: Backend, identity_factory):
    add_field_overrides(backend)
    result = list_principal_grants_me(
        deps=_deps(backend),
        identity=identity_factory("multi"),
        restrictions=None,
        query_params={},
        principal_id="me",
    )
    grants = result.body["grants"]
    assert {g["namespaceId"] for g in grants} == {R, "22222222-2222-4222-8222-222222222222"}
    by_resource = {g["namespaceId"]: g for g in grants}
    # Retail: maintainer holds viewSource, overrides stay visible.
    assert by_resource[R]["tableAllowlist"] == ["retail_orders", "retail_customers"]
    assert by_resource[R]["columnDenylist"] == {"retail_orders": ["internal_cost"]}
    # Logistics: analyst is schema-blind, overrides are stripped but the grant stays.
    logistics_id = "22222222-2222-4222-8222-222222222222"
    assert "tableAllowlist" not in by_resource[logistics_id]
    assert "columnDenylist" not in by_resource[logistics_id]
    assert by_resource[logistics_id]["role"] == "data-analyst"
    assert result.counters["candidate_reads"] == 2
    assert result.counters["base_reads"] == 2


def test_grants_me_stable_ids_and_provenance(backend: Backend, identity_factory):
    result = list_principal_grants_me(
        deps=_deps(backend),
        identity=identity_factory("bob"),
        restrictions=None,
        query_params={},
        principal_id="me",
    )
    grants = result.body["grants"]
    assert len(grants) == 1
    grant = grants[0]
    # Native grant id encoding, group provenance and role survive the local read path.
    assert grant["grantId"]
    assert grant["principalType"] == "Group"
    assert grant["principalId"] == "retail-stewards"
    assert grant["role"] == "data-steward"
    assert grant["grantedBy"] == "coa-auth"
    assert grant["namespaceId"] == R


def test_grants_me_token_restriction_narrows_domains(backend: Backend, identity_factory):
    add_field_overrides(backend)
    multi = identity_factory("multi")
    restricted = list_principal_grants_me(
        deps=_deps(backend),
        identity=multi,
        restrictions=("22222222-2222-4222-8222-222222222222",),
        query_params={},
        principal_id="me",
    )
    assert {g["namespaceId"] for g in restricted.body["grants"]} == {"22222222-2222-4222-8222-222222222222"}


def test_grants_me_platform_grants_ignore_domain_restriction(backend: Backend, identity_factory):
    eve = identity_factory("eve")
    result = list_principal_grants_me(
        deps=_deps(backend),
        identity=eve,
        restrictions=(R,),  # a narrow token does not hide the platform grant
        query_params={},
        principal_id="me",
    )
    grants = result.body["grants"]
    assert [g["namespaceId"] for g in grants] == ["GLOBAL"]
    assert grants[0]["role"] == "platform-viewer"


def test_grants_me_frank_gets_empty_page(backend: Backend, identity_factory):
    result = list_principal_grants_me(
        deps=_deps(backend),
        identity=identity_factory("frank"),
        restrictions=None,
        query_params={},
        principal_id="me",
    )
    assert result.body == {"grants": []}
    assert "nextToken" not in result.body


def test_grants_me_revoked_grant_disappears_on_first_read(backend: Backend, identity_factory):
    from coa_mcp.local_auth.service import AuthorizationService

    bob = identity_factory("bob")
    first = list_principal_grants_me(
        deps=_deps(backend), identity=bob, restrictions=None, query_params={}, principal_id="me"
    )
    assert len(first.body["grants"]) == 1
    # Independent-process revocation: the base record is gone while a stale
    # index could still return the candidate; model exactly that split.
    deleted_key = (f"Namespace::{R}#Group::retail-stewards", "ROLE#data-steward")

    class _DeletedBase:
        def get(self, key, *, consistent_read=False, raise_on_missing_table=False):
            if (key["PK"], key["SK"]) == deleted_key:
                return None
            return backend.get(key, consistent_read=consistent_read, raise_on_missing_table=raise_on_missing_table)

    service = AuthorizationService(
        candidate_dao=backend, base_dao=_DeletedBase(), policy_dao=backend.service()._policy_dao
    )
    from coa_local_control_plane.cursor import CursorStore

    deps = ListingDeps(
        authz=service,
        roles_dao=None,
        namespaces_dao=None,
        cursors=CursorStore(ttl_s=300, max_entries=64),
    )
    second = list_principal_grants_me(deps=deps, identity=bob, restrictions=None, query_params={}, principal_id="me")
    assert second.body["grants"] == []
    assert second.counters["review_skipped"] == 1


def test_grants_me_pagination_pages_and_cursor(backend: Backend, identity_factory):
    add_field_overrides(backend)
    multi = identity_factory("multi")
    deps = _deps(backend)
    first = list_principal_grants_me(
        deps=deps, identity=multi, restrictions=None, query_params={"maxResults": "1"}, principal_id="me"
    )
    assert len(first.body["grants"]) == 1
    token = first.body["nextToken"]
    second = list_principal_grants_me(
        deps=deps,
        identity=multi,
        restrictions=None,
        query_params={"maxResults": "1", "nextToken": token},
        principal_id="me",
    )
    assert len(second.body["grants"]) == 1
    assert "nextToken" not in second.body
    combined = {first.body["grants"][0]["grantId"], second.body["grants"][0]["grantId"]}
    full = list_principal_grants_me(deps=deps, identity=multi, restrictions=None, query_params={}, principal_id="me")
    assert combined == {g["grantId"] for g in full.body["grants"]}


def test_grants_me_cursor_invalid_after_revocation(backend: Backend, identity_factory):
    add_field_overrides(backend)
    multi = identity_factory("multi")
    deps = _deps(backend)
    first = list_principal_grants_me(
        deps=deps, identity=multi, restrictions=None, query_params={"maxResults": "1"}, principal_id="me"
    )
    token = first.body["nextToken"]
    del backend.grants[(f"Namespace::{R}#User::multi", "ROLE#namespace-maintainer")]
    with pytest.raises(OperationError) as excinfo:
        list_principal_grants_me(
            deps=deps,
            identity=multi,
            restrictions=None,
            query_params={"maxResults": "1", "nextToken": token},
            principal_id="me",
        )
    assert excinfo.value.status == 400
    assert excinfo.value.reason == "invalid-cursor"


def test_grants_me_invalid_page_size_rejected(backend: Backend, identity_factory):
    with pytest.raises(OperationError) as excinfo:
        list_principal_grants_me(
            deps=_deps(backend),
            identity=identity_factory("frank"),
            restrictions=None,
            query_params={"maxResults": "0"},
            principal_id="me",
        )
    assert excinfo.value.status == 400
    assert excinfo.value.reason == "invalid-request"
    with pytest.raises(OperationError):
        list_principal_grants_me(
            deps=_deps(backend),
            identity=identity_factory("frank"),
            restrictions=None,
            query_params={"maxResults": str(GRANTS_PAGE_MAX + 1)},
            principal_id="me",
        )


def test_grants_me_policy_failure_is_service_unavailable(backend: Backend, identity_factory):
    del backend.policies[("GLOBAL", "ROLE#default")]
    with pytest.raises(OperationError) as excinfo:
        list_principal_grants_me(
            deps=_deps(backend),
            identity=identity_factory("frank"),
            restrictions=None,
            query_params={},
            principal_id="me",
        )
    assert excinfo.value.status == 503
    assert excinfo.value.reason == "service-unavailable"
    assert excinfo.value.stage == "authorization"


def test_grants_me_grant_store_failure_is_service_unavailable(backend: Backend, identity_factory):
    backend.grant_table_missing = True
    with pytest.raises(OperationError) as excinfo:
        list_principal_grants_me(
            deps=_deps(backend),
            identity=identity_factory("frank"),
            restrictions=None,
            query_params={},
            principal_id="me",
        )
    assert excinfo.value.status == 503
    assert excinfo.value.stage == "authorization"


# ---------------------------------------------------------------------------
# ListNamespaces


def test_namespaces_multi_sees_only_his_domains(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces() + domain_role_copies())
    result = list_namespaces(
        deps=_deps(backend, namespaces), identity=identity_factory("multi"), restrictions=None, query_params={}
    )
    listed = result.body["namespaces"]
    assert {ns["namespaceId"] for ns in listed} == {R, "22222222-2222-4222-8222-222222222222"}
    names = {ns["namespaceId"]: ns["name"] for ns in listed}
    assert names[R] == "retail"
    assert all(ns["status"] == "ACTIVE" for ns in listed)


def test_namespaces_pending_reservation_hidden(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    result = list_namespaces(
        deps=_deps(backend, namespaces), identity=identity_factory("eve"), restrictions=None, query_params={}
    )
    listed = result.body["namespaces"]
    assert {ns["status"] for ns in listed} == {"ACTIVE"}
    assert "33333333-3333-4333-8333-333333333333" not in {ns["namespaceId"] for ns in listed}


def test_namespaces_platform_viewer_scan_narrowed_by_token(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    result = list_namespaces(
        deps=_deps(backend, namespaces),
        identity=identity_factory("eve"),
        restrictions=(R,),
        query_params={},
    )
    assert {ns["namespaceId"] for ns in result.body["namespaces"]} == {R}


def test_namespaces_token_restriction_narrows_member_listing(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    multi = identity_factory("multi")
    result = list_namespaces(
        deps=_deps(backend, namespaces),
        identity=multi,
        restrictions=(R,),
        query_params={},
    )
    assert {ns["namespaceId"] for ns in result.body["namespaces"]} == {R}


def test_namespaces_missing_metadata_is_a_fault(backend: Backend, identity_factory):
    # multi holds grants on R and L, but the L metadata record is missing.
    namespaces = NamespacesDAO(
        [record for record in console_namespaces() if record["namespaceId"] != "22222222-2222-4222-8222-222222222222"]
    )
    with pytest.raises(OperationError) as excinfo:
        list_namespaces(
            deps=_deps(backend, namespaces), identity=identity_factory("multi"), restrictions=None, query_params={}
        )
    assert excinfo.value.status == 503
    assert excinfo.value.stage == "metadata"


def test_namespaces_frank_gets_empty_page(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    result = list_namespaces(
        deps=_deps(backend, namespaces), identity=identity_factory("frank"), restrictions=None, query_params={}
    )
    assert result.body == {"namespaces": []}


def test_namespaces_storage_failure_is_service_unavailable(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    namespaces.fail = True
    with pytest.raises(OperationError) as excinfo:
        list_namespaces(
            deps=_deps(backend, namespaces), identity=identity_factory("multi"), restrictions=None, query_params={}
        )
    assert excinfo.value.status == 503
    assert excinfo.value.stage == "metadata"


def test_namespaces_pagination_stable_order(backend: Backend, identity_factory):
    from conftest import namespace_record

    support_id = "44444444-4444-4444-8444-444444444444"
    namespaces = NamespacesDAO(
        console_namespaces() + [namespace_record(support_id, name="support", display_name="Support")]
    )
    eve = identity_factory("eve")
    deps = _deps(backend, namespaces)
    first = list_namespaces(deps=deps, identity=eve, restrictions=None, query_params={"maxResults": "1"})
    assert len(first.body["namespaces"]) == 1
    token = first.body["nextToken"]
    second = list_namespaces(
        deps=deps, identity=eve, restrictions=None, query_params={"maxResults": "1", "nextToken": token}
    )
    assert len(second.body["namespaces"]) == 1
    third = list_namespaces(
        deps=deps,
        identity=eve,
        restrictions=None,
        query_params={"maxResults": "1", "nextToken": second.body["nextToken"]},
    )
    assert len(third.body["namespaces"]) == 1
    assert "nextToken" not in third.body
    combined = [
        first.body["namespaces"][0]["name"],
        second.body["namespaces"][0]["name"],
        third.body["namespaces"][0]["name"],
    ]
    assert combined == sorted(combined)


def test_namespaces_cursor_invalid_after_collection_change(backend: Backend, identity_factory):
    namespaces = NamespacesDAO(console_namespaces())
    eve = identity_factory("eve")
    deps = _deps(backend, namespaces)
    first = list_namespaces(deps=deps, identity=eve, restrictions=None, query_params={"maxResults": "1"})
    token = first.body["nextToken"]
    namespaces.records = [record for record in namespaces.records if record["name"] != "retail"]
    with pytest.raises(OperationError) as excinfo:
        list_namespaces(
            deps=deps, identity=eve, restrictions=None, query_params={"maxResults": "1", "nextToken": token}
        )
    assert excinfo.value.status == 400
    assert excinfo.value.reason == "invalid-cursor"
