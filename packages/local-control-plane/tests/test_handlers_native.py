# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Native-handler reuse tests over a real (moto) DynamoDB API.

``ListPlatformRoles`` and ``GetNamespaceRole`` invoke the native Lambda
handlers unchanged; the tests pin what that reuse produces on the same table
shapes the local fixture writes, including the ``isBuiltIn`` normalization the
local adapter applies to the native response.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from coa_local_control_plane.config import CURSOR_STORE_MAX_ENTRIES, DEFAULT_CURSOR_TTL_S
from coa_local_control_plane.cursor import CursorStore
from coa_local_control_plane.handlers import (
    ListingDeps,
    OperationError,
    get_namespace_role,
    list_platform_roles,
)
from conftest import Backend, R, domain_role_copies
from moto import mock_aws

ROLES_TABLE = "test-console-roles"


@pytest.fixture()
def dynamo(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """One moto DynamoDB backend with the roles table and default env wiring."""
    fake_creds = {
        "ALLOWED_ORIGIN": "http://127.0.0.1:8911",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1",
        "ROLES_TABLE": ROLES_TABLE,
    }
    for key, value in fake_creds.items():
        monkeypatch.setenv(key, value)
    # A stale endpoint override would route moto traffic to a dead URL.
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    with mock_aws():
        import boto3

        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=ROLES_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield client


def _seed_policies(client: Any, backend: Backend) -> None:
    """Write the seed policies and the domain role copies like the fixture does."""
    from coa_mcp.local_auth.fixtures import GRANTED_AT

    for (pk, sk), policy in backend.policies.items():
        client.put_item(
            TableName=ROLES_TABLE,
            Item={
                "PK": {"S": pk},
                "SK": {"S": sk},
                "name": {"S": sk.removeprefix("ROLE#")},
                "description": {"S": f"seed {sk}"},
                "isBuiltIn": {"S": "true"},
                "cedarPolicy": {"S": policy},
                "scope": {"S": "GLOBAL" if pk == "GLOBAL" else "NAMESPACE"},
                "createdAt": {"S": GRANTED_AT},
                "updatedAt": {"S": GRANTED_AT},
            },
        )
    for record in domain_role_copies():
        client.put_item(
            TableName=ROLES_TABLE,
            Item={key: {"S": str(value)} for key, value in record.items()},
        )


def _deps(roles_dao: Any) -> ListingDeps:
    return ListingDeps(
        authz=None,  # replaced per test
        roles_dao=roles_dao,
        namespaces_dao=None,
        cursors=CursorStore(ttl_s=DEFAULT_CURSOR_TTL_S, max_entries=CURSOR_STORE_MAX_ENTRIES),
    )


@mock_aws
def test_platform_roles_reuses_native_handler_and_normalizes_built_in(dynamo, backend, identity_factory, monkeypatch):
    _seed_policies(dynamo, backend)
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = _deps(roles_dao)

    class _NullAuthz:
        pass

    deps = ListingDeps(authz=_NullAuthz(), roles_dao=roles_dao, namespaces_dao=None, cursors=deps.cursors)
    result = list_platform_roles(deps=deps, identity=identity_factory("frank"), restrictions=None)
    roles = result.body["roles"]
    role_ids = {role["roleId"] for role in roles}
    # The platform catalog is the GLOBAL partition only: assignable platform
    # roles, with default excluded — domain roles live in the template, not here.
    assert role_ids == {"platform-admin", "platform-viewer"}
    assert "default" not in role_ids
    for role in roles:
        assert role["scope"] == "PLATFORM"
        assert role["isBuiltIn"] is True  # normalized from the fixture's "true" string
        assert isinstance(role["isBuiltIn"], bool)
        assert "cedarPolicy" not in role


@mock_aws
def test_platform_roles_unreadable_table_is_503(dynamo, backend, identity_factory, monkeypatch):
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = _deps(roles_dao)
    # No policy rows written: the default record is missing -> policy-stage 503.
    with pytest.raises(OperationError) as excinfo:
        list_platform_roles(deps=deps, identity=identity_factory("frank"), restrictions=None)
    assert excinfo.value.status == 503
    assert excinfo.value.stage == "policy"


@mock_aws
def test_namespace_role_detail_via_native_handler(dynamo, backend, identity_factory, monkeypatch):
    _seed_policies(dynamo, backend)
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = ListingDeps(authz=backend.service(), roles_dao=roles_dao, namespaces_dao=None, cursors=None)  # type: ignore[arg-type]
    result = get_namespace_role(
        deps=deps,
        identity=identity_factory("alice"),  # namespace-owner on R
        restrictions=None,
        path_params={"namespaceId": R, "roleId": "namespace-owner"},
    )
    role = result.body["role"]
    assert role["roleId"] == "namespace-owner"
    assert role["scope"] == "NAMESPACE"
    assert role["isBuiltIn"] is True
    assert isinstance(role["isBuiltIn"], bool)


@mock_aws
def test_namespace_role_missing_copy_is_404(dynamo, backend, identity_factory, monkeypatch):
    _seed_policies(dynamo, backend)
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = ListingDeps(authz=backend.service(), roles_dao=roles_dao, namespaces_dao=None, cursors=None)  # type: ignore[arg-type]
    with pytest.raises(OperationError) as excinfo:
        get_namespace_role(
            deps=deps,
            identity=identity_factory("alice"),
            restrictions=None,
            path_params={"namespaceId": R, "roleId": "custom-reviewer"},  # no copy in NS#R
        )
    assert excinfo.value.status == 404
    assert excinfo.value.reason == "role-not-found"


@mock_aws
def test_namespace_role_denied_without_domain_roles(dynamo, backend, identity_factory, monkeypatch):
    _seed_policies(dynamo, backend)
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = ListingDeps(authz=backend.service(), roles_dao=roles_dao, namespaces_dao=None, cursors=None)  # type: ignore[arg-type]
    with pytest.raises(OperationError) as excinfo:
        get_namespace_role(
            deps=deps,
            identity=identity_factory("frank"),  # no grants at all
            restrictions=None,
            path_params={"namespaceId": R, "roleId": "namespace-owner"},
        )
    assert excinfo.value.status == 403
    assert excinfo.value.reason == "cedar-denied"


@mock_aws
def test_namespace_role_token_restriction_precedes_authorization(dynamo, backend, identity_factory, monkeypatch):
    _seed_policies(dynamo, backend)
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = ListingDeps(authz=backend.service(), roles_dao=roles_dao, namespaces_dao=None, cursors=None)  # type: ignore[arg-type]
    with pytest.raises(OperationError) as excinfo:
        get_namespace_role(
            deps=deps,
            identity=identity_factory("alice"),
            restrictions=("22222222-2222-4222-8222-222222222222",),  # R excluded
            path_params={"namespaceId": R, "roleId": "namespace-owner"},
        )
    assert excinfo.value.status == 403
    assert excinfo.value.reason == "namespace-restricted"
    # Zero authorization reads: the restriction stopped before Cedar.
    assert excinfo.value.counters == {}


@mock_aws
def test_namespace_role_invalid_uuid_is_400(dynamo, backend, identity_factory, monkeypatch):
    from coa_common.dao import DynamoDBDAO

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1")
    deps = ListingDeps(authz=backend.service(), roles_dao=roles_dao, namespaces_dao=None, cursors=None)  # type: ignore[arg-type]
    with pytest.raises(OperationError) as excinfo:
        get_namespace_role(
            deps=deps,
            identity=identity_factory("alice"),
            restrictions=None,
            path_params={"namespaceId": "not-a-uuid", "roleId": "namespace-owner"},
        )
    assert excinfo.value.status == 400
    assert excinfo.value.reason == "invalid-request"


# Guard against a forgotten mock: the env must not leak past the tests.
def test_no_endpoint_override_left():
    assert os.environ.get("AWS_ENDPOINT_URL_DYNAMODB") != "http://169.254.169.254"
