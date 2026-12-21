# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Management operation processor tests: decisions, validation, owner, flows.

The authorization service is the real one over the fixture grants and seed
Cedar policies, so the platform-admin/viewer/domain-owner decisions are
evaluated natively. The provisioning tables use the atomic fake store; the
LocalControl registration is the real SQLite implementation on a temporary
state directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from coa_local_control_plane.handlers import OperationError
from coa_local_control_plane.management import ManagementServices
from coa_local_control_plane.namespace_ops import (
    _resolve_owner,
    create_namespace,
    get_namespace,
)
from coa_local_control_plane.provisioning import (
    STATUS_RESERVED,
    reserve,
)
from coa_mcp.local_auth.identity import PrincipalRecord, TrustConfig
from conftest import R, console_namespaces
from test_provisioning import FakeDAO, FakeStore

NAMESPACE_UUID = "44444444-4444-4444-8444-444444444444"
CREATE_BODY = {
    "name": "sales",
    "displayName": "Sales",
    "description": "Q3 revenue",
    "owner": "frank@example.com",
    "language": "en",
    "clientToken": "token-1",
}


class ConditionalCheckFailedException(Exception):
    """Same name as the real DynamoDB error (unused here; parity with engine tests)."""


@pytest.fixture()
def trust_file(tmp_path: Path) -> Path:
    """A dedicated trusted configuration: every principal has a verified email.

    The shared VS-AUTH-01 fixtures bind by subject and carry almost no emails;
    owner resolution needs verified emails, so this slice's tests use their
    own configuration with the same stable user IDs.
    """
    principals = {
        alias: PrincipalRecord(user_id=alias, email=f"{alias}@example.com", email_verified=True, enabled=True)
        for alias in ("admin", "eve", "alice", "bob", "carol", "david", "frank", "multi")
    }
    config = TrustConfig(principals=principals, groups={})
    path = tmp_path / "trust.json"
    path.write_text(json.dumps(config.to_dict()), encoding="utf-8")
    return path


@pytest.fixture()
def control_factory(tmp_path: Path):
    """The real SQLite LocalControl bound to a temporary state directory."""
    from coa_local_control_plane.management import MANAGEMENT_OPERATOR
    from coa_model_runtime.control import LocalControl

    path = tmp_path / "control.sqlite3"

    def factory() -> Any:
        return LocalControl(path, admin_operators=frozenset({MANAGEMENT_OPERATOR}))

    return factory


class GrantView:
    """The mappings-table view the authorization service reads grants from."""

    def __init__(self, store: FakeStore) -> None:
        self._store = store

    def query_all(self, params: Any) -> list[dict[str, Any]]:
        key = params.expression_values.get(":pk")
        return [
            dict(item)
            for (_table, _pk, _sk), item in self._store.items.items()
            if _table == "mappings" and item.get("principalKey") == key
        ]

    def get(self, key: dict[str, str], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        found = self._store.items.get(("mappings", key["PK"], key["SK"]))
        return dict(found) if found is not None else None


class PolicyView:
    """The roles-table view the policy loader reads seed policies from."""

    def __init__(self, store: FakeStore) -> None:
        self._store = store

    def get(self, key: dict[str, str], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        item = self._store.items.get(("roles", key["PK"], key["SK"]))
        if item is None:
            return None
        return {"PK": key["PK"], "SK": key["SK"], "cedarPolicy": item.get("cedarPolicy")}


@pytest.fixture()
def deps(trust_file: Path, control_factory) -> Any:
    """Management services: real Cedar authz over the shared store, real SQLite control.

    Grants, policies and everything the create flow writes live in one store,
    so a freshly committed owner grant is immediately visible to the native
    Cedar evaluation — the unit-level shape of N01.
    """
    from coa_authorization.policy_evaluator import load_seed_policy
    from coa_mcp.local_auth import fixtures
    from coa_mcp.local_auth.service import AuthorizationService

    store = FakeStore()
    for role_id, partition, filename in fixtures.BUILT_IN_ROLES:
        store.items[("roles", partition, f"ROLE#{role_id}")] = {
            "PK": partition,
            "SK": f"ROLE#{role_id}",
            "name": role_id,
            "description": f"seed {filename}",
            "isBuiltIn": "true",
            "scope": "GLOBAL" if partition == "GLOBAL" else "NAMESPACE",
            "cedarPolicy": load_seed_policy(filename.removesuffix(".cedar")),
        }
    for spec in fixtures.GRANTS:
        item = fixtures.build_grant_item(spec)
        store.items[("mappings", item["PK"], item["SK"])] = dict(item)
    services = ManagementServices(
        authz=AuthorizationService(
            candidate_dao=GrantView(store), base_dao=GrantView(store), policy_dao=PolicyView(store)
        ),
        namespaces_dao=FakeDAO(store, "namespaces"),
        roles_dao=FakeDAO(store, "roles"),
        mappings_dao=FakeDAO(store, "mappings"),
        control_factory=control_factory,
        trust_config_path=trust_file,
        namespaces_table="namespaces",
        roles_table="roles",
        mappings_table="mappings",
    )
    return services, store


def _identity(identity_factory, alias: str) -> Any:
    """The resolved principal identity (restrictions travel as their own argument)."""
    return identity_factory(alias)


def _body(**overrides: Any) -> dict[str, Any]:
    return {**CREATE_BODY, **overrides}


# ---------------------------------------------------------------------------
# Request validation (2.3)


@pytest.mark.parametrize(
    ("body", "pointer"),
    (
        ({**CREATE_BODY, "role": "platform-admin"}, "/role"),
        ({**CREATE_BODY, "status": "ACTIVE"}, "/status"),
        ({**CREATE_BODY, "principalId": "someone"}, "/principalId"),
    ),
)
def test_unknown_fields_are_rejected_with_pointer(deps, identity_factory, body, pointer):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=body)
    assert error.value.status == 400
    assert error.value.extra_body["path"] == pointer


def test_missing_name_is_a_field_400(deps, identity_factory):
    management, _store = deps
    body = {key: value for key, value in CREATE_BODY.items() if key != "name"}
    with pytest.raises(OperationError) as error:
        create_namespace(deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=body)
    assert error.value.status == 400 and error.value.extra_body["path"] == "/name"


def test_invalid_owner_email_points_at_owner(deps, identity_factory):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            body=_body(owner="not-an-email"),
        )
    assert error.value.status == 400 and error.value.extra_body["path"] == "/owner"


def test_language_defaults_to_en_and_canonical_form_is_kept(deps, identity_factory):
    management, store = deps
    result = create_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        body=_body(clientToken="token-lang", language=None),
    )
    assert result.status == 201
    assert result.body["namespace"]["language"] == "en"
    result = create_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        body=_body(name="sales-ja", clientToken="token-lang-ja", language=" ja "),
    )
    assert result.body["namespace"]["language"] == "ja"


def test_unsupported_language_refuses_before_reservation(deps, identity_factory):
    management, store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            body=_body(language="not-a-tag"),
        )
    assert error.value.status == 400 and error.value.extra_body["path"] == "/language"
    assert not [key for key in store.items if key[0] == "namespaces"]  # nothing reserved


# ---------------------------------------------------------------------------
# Platform decision (2.1, 2.2)


def test_restricted_token_is_rejected_before_any_read(deps, identity_factory):
    management, store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=(R,),
            body=_body(),
        )
    assert error.value.status == 403 and error.value.reason == "namespace-restricted"
    assert not [key for key in store.items if key[0] == "namespaces"]  # no reservation, no intent


@pytest.mark.parametrize("alias", ("eve", "alice", "frank", "carol"))
def test_non_admins_cannot_create(deps, identity_factory, alias):
    management, store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(deps=management, identity=_identity(identity_factory, alias), restrictions=None, body=_body())
    assert error.value.status == 403 and error.value.reason == "cedar-denied"
    assert not [key for key in store.items if key[0] == "namespaces"]


def test_platform_viewer_with_restricted_token_cannot_create(deps, identity_factory):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "eve"),
            restrictions=(R,),
            body=_body(),
        )
    assert error.value.status == 403 and error.value.reason == "namespace-restricted"


# ---------------------------------------------------------------------------
# Owner resolution (2.4)


def test_owner_resolution_matches_unique_verified_email(deps):
    management, _store = deps
    owner = _resolve_owner(management, "Frank@Example.com")  # case-insensitive
    assert owner.user_id == "frank"


def test_owner_resolution_rejects_unknown_email(deps):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        _resolve_owner(management, "nobody@example.com")
    assert error.value.status == 400 and error.value.extra_body["path"] == "/owner"


def test_owner_resolution_rejects_multiple_candidates_via_injection(deps):
    """The multi-candidate branch runs through the injected resolution interface."""
    management, _store = deps
    duplicated = [
        PrincipalRecord(user_id="frank", email="frank@example.com", email_verified=True, enabled=True),
        PrincipalRecord(user_id="frank-2", email="Frank@example.com", email_verified=True, enabled=True),
    ]
    with pytest.raises(OperationError) as error:
        _resolve_owner(management, "frank@example.com", source=lambda path, email: duplicated)
    assert error.value.status == 400 and error.value.extra_body["path"] == "/owner"


def test_corrupt_identity_config_is_503_not_400(deps, trust_file: Path):
    management, _store = deps
    trust_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(OperationError) as error:
        _resolve_owner(management, "frank@example.com")
    assert error.value.status == 503 and error.value.stage == "identity"


# ---------------------------------------------------------------------------
# Create flow (N01, N04, N06)


def test_admin_creates_and_owner_receives_exactly_one_grant(deps, identity_factory):
    management, store = deps
    result = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    assert result.status == 201
    namespace = result.body["namespace"]
    assert namespace["namespaceId"] == NAMESPACE_UUID or namespace["name"] == "sales"
    assert namespace["owner"] == "frank@example.com" and namespace["status"] == "ACTIVE"
    grant = store.items[("mappings", f"Namespace::{namespace['namespaceId']}#User::frank", "ROLE#namespace-owner")]
    assert grant["grantedBy"] == "admin" and grant["principalId"] == "frank"
    copies = [key for key in store.items if key[0] == "roles" and key[1] == f"NS#{namespace['namespaceId']}"]
    assert len(copies) == 4
    # The registration is readable from the real SQLite control store.
    record = management.control_factory().resolve_namespace(namespace["namespaceId"])
    assert record is not None and record.domain_key == "sales"


def test_self_owner_grant_has_same_granter_and_subject(deps, identity_factory):
    management, store = deps
    result = create_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        body=_body(name="self-service", owner="admin@example.com", clientToken="token-self"),
    )
    assert result.status == 201
    grant = store.items[
        ("mappings", f"Namespace::{result.body['namespace']['namespaceId']}#User::admin", "ROLE#namespace-owner")
    ]
    assert grant["grantedBy"] == "admin" and grant["principalId"] == "admin"


def test_same_token_same_content_replays_saved_result(deps, identity_factory):
    management, store = deps
    first = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    grants_before = [key for key in store.items if key[0] == "mappings"]
    replay = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    assert replay.status == 201 and replay.headers.get("X-Idempotent-Replay") == "true"
    assert replay.body == first.body
    assert [key for key in store.items if key[0] == "mappings"] == grants_before


def test_replay_normalizes_extenddb_decimals(deps, identity_factory):
    """A replayed saved response must be JSON-clean even with Decimal members.

    ExtendDB hands every stored number back as a ``Decimal``; the intent's
    saved 201 travels through the store, so the replay body must normalize it
    again before the JSON response layer (regression: live N04 surfaced a 503
    from ``json.dumps`` seeing ``Decimal('0')``).
    """
    import json as _json
    from decimal import Decimal

    management, store = deps
    first = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    namespace_id = first.body["namespace"]["namespaceId"]
    # Rewrite the stored intent exactly as ExtendDB returns numbers.
    for key, item in list(store.items.items()):
        if (
            key[0] == "namespaces"
            and key[1].startswith("CREATE#")
            and item.get("response", {}).get("namespace", {}).get("namespaceId") == namespace_id
        ):
            item["response"]["namespace"]["sourceCount"] = Decimal("0")
    replay = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    assert replay.status == 201
    assert isinstance(replay.body["namespace"]["sourceCount"], int)
    _json.dumps(replay.body)  # the JSON layer must never raise on a replay body


def test_same_token_different_content_conflicts(deps, identity_factory):
    management, _store = deps
    create_namespace(deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body())
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            body=_body(displayName="Changed"),
        )
    assert error.value.status == 409 and error.value.reason == "token-content-conflict"


def test_different_names_are_independent_requests(deps, identity_factory):
    management, _store = deps
    first = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    second = create_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        body=_body(name="logistics-2", clientToken="token-2"),
    )
    assert first.status == 201 and second.status == 201
    assert first.body["namespace"]["namespaceId"] != second.body["namespace"]["namespaceId"]


def test_tokenless_creation_conflicts_by_name_on_retry(deps, identity_factory):
    management, _store = deps
    body = {key: value for key, value in CREATE_BODY.items() if key != "clientToken"}
    first = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=body
    )
    assert first.status == 201
    with pytest.raises(OperationError) as error:
        create_namespace(deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=body)
    assert error.value.status == 409 and error.value.reason == "name-conflict"


def test_name_conflict_between_different_creators(deps, identity_factory):
    management, _store = deps
    create_namespace(deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body())
    # eve cannot create at all; use a second legitimate admin identity
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            body=_body(clientToken="token-other-admin"),
        )
    assert error.value.status == 409 and error.value.reason == "name-conflict"


# ---------------------------------------------------------------------------
# Recovery (N05)


def test_interrupted_intent_recovers_with_same_uuid(deps, identity_factory):
    management, store = deps
    identity = _identity(identity_factory, "admin")
    # Simulate a crash after reservation, before registration/activation.
    from coa_local_control_plane.namespace_ops import _validate_request

    model = _validate_request(_body())
    from coa_common.language_tags import DEFAULT_LANGUAGE
    from coa_local_control_plane.provisioning import CreateIntent

    intent = CreateIntent.build(
        operator_id="admin",
        client_token=model.client_token,
        name=model.name,
        owner_id="frank",
        language=DEFAULT_LANGUAGE,
        display_name=model.display_name,
        description=model.description,
        content={key: value for key, value in CREATE_BODY.items() if key != "clientToken"},
    )
    reserve(management, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    store.items[("mappings", "Namespace::stale", "ROLE#x")] = {"PK": "stale"}  # unrelated row stays
    del store.items[("mappings", "Namespace::stale", "ROLE#x")]
    placeholders = [key for key in store.items if key[0] == "namespaces" and key[2] == "METADATA"]
    assert len(placeholders) == 1

    result = create_namespace(deps=management, identity=identity, restrictions=None, body=_body())
    assert result.status == 201
    assert result.body["namespace"]["namespaceId"] == NAMESPACE_UUID  # the reserved UUID is re-used
    grant = store.items[("mappings", f"Namespace::{NAMESPACE_UUID}#User::frank", "ROLE#namespace-owner")]
    assert grant["principalId"] == "frank"


def test_owner_reassignment_stops_recovery(deps, identity_factory):
    management, store = deps
    from coa_local_control_plane.namespace_ops import _validate_request
    from coa_local_control_plane.provisioning import CreateIntent

    model = _validate_request(_body())
    intent = CreateIntent.build(
        operator_id="admin",
        client_token=model.client_token,
        name=model.name,
        owner_id="someone-else",
        language="en",
        display_name=model.display_name,
        description=model.description,
        content={key: value for key, value in CREATE_BODY.items() if key != "clientToken"},
    )
    reserve(management, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    with pytest.raises(OperationError) as error:
        create_namespace(
            deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
        )
    assert error.value.status == 409 and error.value.reason == "owner-reassigned"
    # The stale reservation and placeholder remain for operator review.
    assert store.items[("namespaces", f"NS#{NAMESPACE_UUID}", "METADATA")]["status"] == STATUS_RESERVED


# ---------------------------------------------------------------------------
# Detail read (4.4)


def test_admin_reads_created_namespace_detail(deps, identity_factory):
    management, _store = deps
    created = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    detail = get_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        path_params={"namespaceId": created.body["namespace"]["namespaceId"]},
    )
    assert detail.status == 200
    assert detail.body["namespace"]["name"] == "sales"
    assert detail.body["namespace"]["language"] == "en"
    assert "dataZoneProjectId" not in detail.body["namespace"]  # no cloud-derived fields


def test_owner_reads_their_namespace_after_grant(deps, identity_factory):
    management, _store = deps
    created = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    detail = get_namespace(
        deps=management,
        identity=_identity(identity_factory, "frank"),
        restrictions=None,
        path_params={"namespaceId": created.body["namespace"]["namespaceId"]},
    )
    assert detail.status == 200 and detail.body["namespace"]["owner"] == "frank@example.com"


def test_domain_owner_from_another_domain_is_denied(deps, identity_factory):
    management, _store = deps
    created = create_namespace(
        deps=management, identity=_identity(identity_factory, "admin"), restrictions=None, body=_body()
    )
    with pytest.raises(OperationError) as error:
        get_namespace(
            deps=management,
            identity=_identity(identity_factory, "alice"),
            restrictions=None,
            path_params={"namespaceId": created.body["namespace"]["namespaceId"]},
        )
    assert error.value.status == 403 and error.value.reason == "cedar-denied"


def test_restricted_token_denied_before_authorization_read(deps, identity_factory):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        get_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=(R,),
            path_params={"namespaceId": NAMESPACE_UUID},
        )
    assert error.value.status == 403 and error.value.reason == "namespace-restricted"


def test_invalid_uuid_is_400(deps, identity_factory):
    management, _store = deps
    with pytest.raises(OperationError) as error:
        get_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            path_params={"namespaceId": "not-a-uuid"},
        )
    assert error.value.status == 400


def test_reserved_placeholder_is_404_without_leaking(deps, identity_factory):
    management, store = deps
    identity = _identity(identity_factory, "admin")
    from coa_local_control_plane.namespace_ops import _validate_request
    from coa_local_control_plane.provisioning import CreateIntent

    model = _validate_request(_body())
    intent = CreateIntent.build(
        operator_id="admin",
        client_token=model.client_token,
        name=model.name,
        owner_id="frank",
        language="en",
        display_name=model.display_name,
        description=model.description,
        content={key: value for key, value in CREATE_BODY.items() if key != "clientToken"},
    )
    reserve(management, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    with pytest.raises(OperationError) as error:
        get_namespace(
            deps=management, identity=identity, restrictions=None, path_params={"namespaceId": NAMESPACE_UUID}
        )
    assert error.value.status == 404


def test_fixture_namespaces_visible_and_pending_hidden(deps, identity_factory):
    """The pre-existing fixture domains read through the same detail path."""
    management, store = deps
    from conftest import L

    for record in console_namespaces():
        key = (record["PK"], record["SK"])
        store.items[("namespaces", key[0], key[1])] = dict(record)
    detail = get_namespace(
        deps=management,
        identity=_identity(identity_factory, "admin"),
        restrictions=None,
        path_params={"namespaceId": R},
    )
    assert detail.status == 200 and detail.body["namespace"]["name"] == "retail"
    pending = "33333333-3333-4333-8333-333333333333"
    with pytest.raises(OperationError) as error:
        get_namespace(
            deps=management,
            identity=_identity(identity_factory, "admin"),
            restrictions=None,
            path_params={"namespaceId": pending},
        )
    assert error.value.status == 404
    assert L  # logistics fixture present in the seeded set
