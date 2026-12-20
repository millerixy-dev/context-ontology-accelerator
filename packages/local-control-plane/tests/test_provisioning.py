# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Provisioning engine tests: reservation, replay, registration, activation.

The fake store simulates DynamoDB transaction semantics honestly: every
condition is evaluated against the current state and the whole transaction
applies or cancels atomically, so the tests pin the engine's recovery and
conflict behavior against real partial-write risks. One shared store backs the
Namespaces, Roles and Mappings tables so cross-table activations behave like
the real single-endpoint transaction.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from coa_local_control_plane.provisioning import (
    INTENT_SK,
    REPLAY_WINDOW_SECONDS,
    STATUS_COMPLETED,
    STATUS_PENDING,
    STATUS_RESERVED,
    CreateIntent,
    IntentRecord,
    ProvisioningError,
    ReplayAvailable,
    activation_transaction,
    classify_reservation_failure,
    read_intent,
    read_template_snapshot,
    reserve,
)

TABLE = "namespaces"
NAMESPACE_UUID = "44444444-4444-4444-8444-444444444444"


class ConditionalCheckFailedException(Exception):
    """Same name as the real DynamoDB error so the classifier recognizes it."""


class FakeStore:
    """Shared atomic state for all tables, with DynamoDB-like condition checks."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.fail_condition: tuple[str, str, str] | None = None
        self.fail_external = False

    def transact_write(self, items: list[dict[str, Any]]) -> None:
        """Evaluate every condition first, then apply: all or nothing."""
        if self.fail_external:
            raise RuntimeError("extenddb endpoint unreachable")
        applied: list[tuple[tuple[str, str, str], dict[str, Any]]] = []
        for entry in items:
            operation = next(iter(entry))
            spec = entry[operation]
            table = spec["TableName"]
            if operation == "ConditionCheck":
                key = (table, spec["Key"]["PK"], spec["Key"]["SK"])
                current = self.items.get(key)
                if current is None or not self._holds(current, spec):
                    raise ConditionalCheckFailedException(f"condition failed on {key}")
                continue
            item = dict(spec["Item"])
            key = (table, item["PK"], item["SK"])
            if self.fail_condition == key:
                raise ConditionalCheckFailedException(f"injected failure on {key}")
            if not self._holds(self.items.get(key) or {}, spec):
                raise ConditionalCheckFailedException(f"condition failed on {key}")
            applied.append((key, item))
        for key, item in applied:
            self.items[key] = item

    def _holds(self, current: dict[str, Any], spec: dict[str, Any]) -> bool:
        """Evaluate the condition expressions the engine emits."""
        expression = spec.get("ConditionExpression", "")
        names = spec.get("ExpressionAttributeNames", {})
        values = spec.get("ExpressionAttributeValues", {})
        if "attribute_not_exists(PK)" in expression and current:
            return False
        if "attribute_not_exists(#n)" in expression and current and names.get("#n", "name") in current:
            return False
        for fragment in expression.split(" AND "):
            fragment = fragment.strip()
            if "= :" not in fragment:
                continue
            attr_name, value_name = (part.strip() for part in fragment.split("= :"))
            attr = names.get(attr_name, attr_name.lstrip("#")) if attr_name.startswith("#") else attr_name
            expected = values.get(f":{value_name}")
            if current.get(attr) != expected:
                return False
        return True


class FakeDAO:
    """One table's view over the shared store."""

    def __init__(self, store: FakeStore, table: str) -> None:
        self._store = store
        self._table = table

    def get(self, key: dict[str, str], *, consistent_read: bool = False, raise_on_missing_table: bool = False) -> Any:
        found = self._store.items.get((self._table, key["PK"], key["SK"]))
        return dict(found) if found is not None else None

    def transact_write(self, items: list[dict[str, Any]]) -> None:
        self._store.transact_write(items)


def make_deps(store: FakeStore) -> Any:
    """A minimal ManagementServices double wired to one shared store."""
    from coa_local_control_plane.management import ManagementServices

    return ManagementServices(
        authz=None,
        namespaces_dao=FakeDAO(store, TABLE),
        roles_dao=FakeDAO(store, "roles"),
        mappings_dao=FakeDAO(store, "mappings"),
        control_factory=lambda: None,
        trust_config_path=None,
        namespaces_table=TABLE,
        roles_table="roles",
        mappings_table="mappings",
    )


def make_intent(
    *,
    operator: str = "admin",
    token: str | None = "token-1",
    name: str = "sales",
    owner_id: str = "frank",
    content: dict[str, Any] | None = None,
) -> CreateIntent:
    """One create application with a canonical body."""
    body = {
        "name": name,
        "owner": "frank@example.com",
        "language": "en",
        **(content or {}),
    }
    return CreateIntent.build(
        operator_id=operator,
        client_token=token,
        name=name,
        owner_id=owner_id,
        language=body.get("language", "en"),
        display_name=body.get("displayName"),
        description=body.get("description"),
        content={key: value for key, value in body.items() if key != "clientToken"},
    )


def seed_completed(
    store: FakeStore,
    intent: CreateIntent,
    *,
    owner_id: str = "frank",
    deadline_offset: int = REPLAY_WINDOW_SECONDS,
    uuid: str = NAMESPACE_UUID,
) -> None:
    """A COMPLETED intent with a saved response and a confirmed reservation."""
    store.items[(TABLE, f"CREATE#{intent.request_key}", INTENT_SK)] = {
        "PK": f"CREATE#{intent.request_key}",
        "SK": INTENT_SK,
        "status": STATUS_COMPLETED,
        "fingerprint": intent.fingerprint,
        "name": intent.name,
        "uuid": uuid,
        "ownerId": owner_id,
        "createdAt": "2026-12-20T00:00:00Z",
        "completedAt": "2026-12-20T00:00:00Z",
        "replayDeadline": int(time.time()) + deadline_offset,
        "response": {"namespace": {"name": intent.name}},
    }
    store.items[(TABLE, f"NS_NAME#{intent.name}", "RESERVATION")] = {
        "PK": f"NS_NAME#{intent.name}",
        "SK": "RESERVATION",
        "requestKey": f"CREATE#{intent.request_key}",
        "uuid": uuid,
        "status": "CONFIRMED",
    }


def seeded_roles(store: FakeStore) -> None:
    """Seed the NAMESPACE_TEMPLATE partition with the four required templates."""
    for role_id in ("namespace-owner", "namespace-maintainer", "data-steward", "data-analyst"):
        store.items[("roles", "NAMESPACE_TEMPLATE", f"ROLE#{role_id}")] = {
            "PK": "NAMESPACE_TEMPLATE",
            "SK": f"ROLE#{role_id}",
            "name": role_id,
            "description": f"template {role_id}",
            "isBuiltIn": "true",
            "scope": "NAMESPACE",
            "cedarPolicy": f"permit(principal, action, resource) when {{ true }}; // {role_id}",
        }


def metadata_for(uuid: str = NAMESPACE_UUID, created_at: str = "2026-12-20T00:00:00Z") -> dict[str, Any]:
    """The ACTIVE metadata item the activation writes."""
    return {
        "PK": f"NS#{uuid}",
        "SK": "METADATA",
        "namespaceId": uuid,
        "name": "sales",
        "displayName": "Sales",
        "description": "Q3 revenue",
        "owner": "frank@example.com",
        "status": "ACTIVE",
        "language": "en",
        "sourceCount": 0,
        "createdAt": created_at,
        "updatedAt": created_at,
    }


def activate(deps: Any, store: FakeStore, intent: CreateIntent, uuid: str = NAMESPACE_UUID) -> None:
    """Snapshot the templates and run one activation transaction."""
    snapshot = read_template_snapshot(deps)
    deps.namespaces_dao.transact_write(
        activation_transaction(
            deps,
            intent,
            uuid,
            snapshot,
            metadata_for(uuid),
            {"namespace": {"name": "sales"}},
            created_at="2026-12-20T00:00:00Z",
            now="2026-12-20T00:00:00Z",
            deadline=999,
        )
    )


# ---------------------------------------------------------------------------
# Intent keys and fingerprints


def test_intent_key_isolates_operator_and_token():
    first = make_intent(operator="admin", token="token-1")
    second = make_intent(operator="eve", token="token-1")
    assert first.request_key != second.request_key
    assert make_intent(operator="admin", token="token-2").request_key != first.request_key
    # Same token and same content: one logical request, one key.
    assert make_intent(operator="admin", token="token-1").request_key == first.request_key


def test_fingerprint_ignores_key_order_and_token():
    intent = make_intent(
        content={"displayName": "Sales", "name": "sales", "owner": "frank@example.com", "language": "en"}
    )
    reordered = make_intent(
        content={"owner": "frank@example.com", "language": "en", "name": "sales", "displayName": "Sales"}
    )
    assert intent.fingerprint == reordered.fingerprint
    different = make_intent(
        content={"displayName": "Other", "name": "sales", "owner": "frank@example.com", "language": "en"}
    )
    assert intent.fingerprint != different.fingerprint


def test_tokenless_intent_key_binds_name_and_content():
    tokenless = make_intent(token=None)
    same = make_intent(token=None)
    assert tokenless.request_key == same.request_key
    changed = make_intent(
        token=None, content={"displayName": "Renamed", "name": "sales", "owner": "frank@example.com", "language": "en"}
    )
    assert changed.request_key != tokenless.request_key
    other_name = make_intent(token=None, name="sales2")
    assert other_name.request_key != tokenless.request_key


# ---------------------------------------------------------------------------
# Reservation


def test_reserve_writes_three_items_atomically():
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    assert len(store.items) == 3
    stored = read_intent(deps.namespaces_dao, intent.request_key)
    assert stored is not None and stored.status == STATUS_PENDING
    assert stored.owner_id == "frank" and stored.uuid == NAMESPACE_UUID
    # The reserved placeholder carries no retrievable name attribute.
    assert "name" not in store.items[(TABLE, f"NS#{NAMESPACE_UUID}", "METADATA")]


def test_reserve_failure_leaves_no_orphan():
    """A lost name race cancels all three puts; no partial intent survives."""
    store = FakeStore()
    deps = make_deps(store)
    winner = make_intent(operator="admin", token="w")
    reserve(deps, winner, "55555555-5555-4555-8555-555555555555", "2026-12-20T00:00:00Z")
    loser = make_intent(operator="eve", token="l", name="sales")
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, loser, "66666666-6666-4666-8666-666666666666", "2026-12-20T00:00:00Z")
    assert error.value.status == 409 and error.value.reason == "name-conflict"
    assert read_intent(deps.namespaces_dao, loser.request_key) is None
    assert len(store.items) == 3  # only the winner's three items


def test_reserve_same_intent_twice_is_in_progress_conflict():
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    assert error.value.status == 409 and error.value.reason == "request-in-progress"


def test_external_reservation_fault_is_503_not_name_conflict():
    store = FakeStore()
    deps = make_deps(store)
    store.fail_external = True
    intent = make_intent()
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    assert error.value.status == 503 and error.value.reason == "service-unavailable"


def test_classifier_replays_completed_same_fingerprint():
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    seed_completed(store, intent)
    outcome = classify_reservation_failure(deps, intent, ConditionalCheckFailedException("condition failed"))
    assert isinstance(outcome, ReplayAvailable)
    assert outcome.saved_response == {"namespace": {"name": "sales"}}


def test_expired_window_stops_replaying():
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    seed_completed(store, intent, deadline_offset=-10)
    outcome = classify_reservation_failure(deps, intent, ConditionalCheckFailedException("condition failed"))
    # The replay window expired: no replay. The name reservation is still ours
    # and CONFIRMED, so the retry reports the name conflict.
    assert isinstance(outcome, ProvisioningError)
    assert outcome.status == 409 and outcome.reason == "name-conflict"


def test_same_name_take_over_still_hits_name_protection():
    """An expired same-name application is a 409: the old name stays protected."""
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    seed_completed(store, intent, deadline_offset=-10)
    expired = read_intent(deps.namespaces_dao, intent.request_key)
    assert expired is not None
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, intent, "77777777-7777-4777-8777-777777777777", "2026-12-21T00:00:00Z", take_over=expired)
    assert error.value.status == 409 and error.value.reason == "name-conflict"
    # The expired COMPLETED record is untouched for a trusted-operator review.
    stored = read_intent(deps.namespaces_dao, intent.request_key)
    assert stored is not None and stored.status == STATUS_COMPLETED


def test_take_over_with_new_name_replaces_expired_intent():
    """Same token, new name, expired window: the key is conditionally re-used."""
    store = FakeStore()
    deps = make_deps(store)
    original = make_intent(name="sales")
    seed_completed(store, original, deadline_offset=-10)
    expired = read_intent(deps.namespaces_dao, original.request_key)
    assert expired is not None
    fresh = make_intent(operator="admin", token="token-1", name="sales2")
    assert fresh.request_key == original.request_key  # same operator and token
    reserve(deps, fresh, "77777777-7777-4777-8777-777777777777", "2026-12-21T00:00:00Z", take_over=expired)
    stored = read_intent(deps.namespaces_dao, fresh.request_key)
    assert stored is not None and stored.status == STATUS_PENDING
    assert stored.uuid == "77777777-7777-4777-8777-777777777777" and stored.name == "sales2"
    # The old name reservation stays CONFIRMED and untouched.
    old_reservation = store.items[(TABLE, "NS_NAME#sales", "RESERVATION")]
    assert (
        old_reservation["status"] == "CONFIRMED" and old_reservation["requestKey"] == f"CREATE#{original.request_key}"
    )


def test_take_over_race_loses_conditionally():
    """Two requests taking over the same expired key: one wins, one fails."""
    store = FakeStore()
    deps = make_deps(store)
    original = make_intent(name="sales")
    seed_completed(store, original, deadline_offset=-10)
    expired = read_intent(deps.namespaces_dao, original.request_key)
    assert expired is not None
    winner = make_intent(operator="admin", token="token-1", name="sales2")
    reserve(deps, winner, "77777777-7777-4777-8777-777777777777", "2026-12-21T00:00:00Z", take_over=expired)
    rival = make_intent(operator="admin", token="token-1", name="sales3")
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, rival, "88888888-8888-4888-8888-888888888888", "2026-12-21T00:00:00Z", take_over=expired)
    # The take-over condition no longer holds (status is PENDING now): the
    # rival stops without writing anything.
    assert error.value.status == 409 and error.value.reason == "request-in-progress"
    assert read_intent(deps.namespaces_dao, rival.request_key).name == "sales2"


def test_injected_condition_failure_classifies_as_in_progress():
    store = FakeStore()
    deps = make_deps(store)
    intent = make_intent()
    store.fail_condition = (TABLE, f"NS_NAME#{intent.name}", "RESERVATION")
    with pytest.raises(ProvisioningError) as error:
        reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    assert error.value.status == 409 and error.value.reason == "request-in-progress"
    # The whole transaction cancelled: no intent, no placeholder.
    assert read_intent(deps.namespaces_dao, intent.request_key) is None
    assert len(store.items) == 0


# ---------------------------------------------------------------------------
# Activation


def test_activation_transaction_shape_and_no_key_reuse():
    store = FakeStore()
    deps = make_deps(store)
    seeded_roles(store)
    intent = make_intent()
    snapshot = read_template_snapshot(deps)
    items = activation_transaction(
        deps,
        intent,
        NAMESPACE_UUID,
        snapshot,
        metadata_for(),
        {"namespace": {"name": "sales"}},
        created_at="2026-12-20T00:00:00Z",
        now="2026-12-20T00:00:00Z",
        deadline=12345,
    )
    assert len(items) == 12
    writes: dict[tuple[str, str], set[str]] = {}
    checks: set[tuple[str, str, str]] = set()
    for entry in items:
        operation = next(iter(entry))
        spec = entry[operation]
        if operation == "ConditionCheck":
            checks.add((spec["TableName"], spec["Key"]["PK"], spec["Key"]["SK"]))
        else:
            writes.setdefault((spec["TableName"], spec["Item"]["PK"]), set()).add(spec["Item"]["SK"])
    assert len(checks) == 4  # the four template checks, read-only
    assert len(writes[("roles", f"NS#{NAMESPACE_UUID}")]) == 4
    assert writes[("mappings", f"Namespace::{NAMESPACE_UUID}#User::frank")] == {"ROLE#namespace-owner"}
    assert writes[(TABLE, f"NS#{NAMESPACE_UUID}")] == {"METADATA"}
    assert writes[(TABLE, "NS_NAME#sales")] == {"RESERVATION"}
    assert writes[(TABLE, f"CREATE#{intent.request_key}")] == {"INTENT"}
    # No key is checked and written in the same transaction.
    for table, pk, sk in checks:
        assert (table, pk) not in writes or sk not in writes[(table, pk)]


def test_activation_applies_all_writes_together():
    store = FakeStore()
    deps = make_deps(store)
    seeded_roles(store)
    intent = make_intent()
    reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    activate(deps, store, intent)
    stored = read_intent(deps.namespaces_dao, intent.request_key)
    assert stored is not None and stored.status == STATUS_COMPLETED
    grant = store.items[("mappings", f"Namespace::{NAMESPACE_UUID}#User::frank", "ROLE#namespace-owner")]
    assert grant["grantedBy"] == "admin" and grant["grantedAt"] == "2026-12-20T00:00:00Z"
    assert grant["principalId"] == "frank" and grant["role"] == "namespace-owner"
    assert grant["namespaceKey"] == f"NS#{NAMESPACE_UUID}"
    reservation = store.items[(TABLE, "NS_NAME#sales", "RESERVATION")]
    assert reservation["status"] == "CONFIRMED"
    metadata_row = store.items[(TABLE, f"NS#{NAMESPACE_UUID}", "METADATA")]
    assert metadata_row["status"] == "ACTIVE" and metadata_row["name"] == "sales"
    copies = [key for key in store.items if key[0] == "roles" and key[1] == f"NS#{NAMESPACE_UUID}"]
    assert len(copies) == 4


def test_template_change_between_snapshot_and_commit_cancels_everything():
    store = FakeStore()
    deps = make_deps(store)
    seeded_roles(store)
    intent = make_intent()
    reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    snapshot = read_template_snapshot(deps)
    # The template changes after validation but before the commit.
    store.items[("roles", "NAMESPACE_TEMPLATE", "ROLE#data-steward")]["cedarPolicy"] = (
        "permit(principal, action, resource);"
    )
    with pytest.raises(ConditionalCheckFailedException):
        deps.namespaces_dao.transact_write(
            activation_transaction(
                deps,
                intent,
                NAMESPACE_UUID,
                snapshot,
                metadata_for(),
                {"namespace": {"name": "sales"}},
                created_at="2026-12-20T00:00:00Z",
                now="2026-12-20T00:00:00Z",
                deadline=999,
            )
        )
    # Nothing committed: metadata still the reserved placeholder, no copies,
    # no grant, the name reservation still pending, the intent still pending.
    assert store.items[(TABLE, f"NS#{NAMESPACE_UUID}", "METADATA")]["status"] == STATUS_RESERVED
    assert not [key for key in store.items if key[0] == "mappings"]
    assert read_intent(deps.namespaces_dao, intent.request_key).status == STATUS_PENDING  # type: ignore[union-attr]


def test_owner_condition_failure_keeps_reservation_recoverable():
    store = FakeStore()
    deps = make_deps(store)
    seeded_roles(store)
    intent = make_intent()
    reserve(deps, intent, NAMESPACE_UUID, "2026-12-20T00:00:00Z")
    store.fail_condition = ("mappings", f"Namespace::{NAMESPACE_UUID}#User::frank", "ROLE#namespace-owner")
    with pytest.raises(ConditionalCheckFailedException):
        activate(deps, store, intent)
    # The injected failure left everything recoverable; clearing it lets the
    # same request complete exactly one activation.
    store.fail_condition = None
    activate(deps, store, intent)
    assert read_intent(deps.namespaces_dao, intent.request_key).status == STATUS_COMPLETED  # type: ignore[union-attr]
    assert sum(1 for key in store.items if key[0] == "mappings" and key[2] == "ROLE#namespace-owner") == 1


def test_template_snapshot_refuses_missing_or_foreign_partition():
    store = FakeStore()
    deps = make_deps(store)  # empty store: no templates at all
    with pytest.raises(ProvisioningError) as error:
        read_template_snapshot(deps)
    assert error.value.status == 503 and error.value.stage == "template"

    seeded_roles(store)
    # A same-named record in the GLOBAL partition must not substitute.
    store.items[("roles", "GLOBAL", "ROLE#data-steward")] = dict(
        store.items[("roles", "NAMESPACE_TEMPLATE", "ROLE#data-steward")]
    )
    del store.items[("roles", "NAMESPACE_TEMPLATE", "ROLE#data-steward")]
    deps = make_deps(store)
    with pytest.raises(ProvisioningError):
        read_template_snapshot(deps)


def test_template_snapshot_refuses_empty_policy():
    store = FakeStore()
    deps = make_deps(store)
    seeded_roles(store)
    store.items[("roles", "NAMESPACE_TEMPLATE", "ROLE#data-analyst")]["cedarPolicy"] = "   "
    with pytest.raises(ProvisioningError) as error:
        read_template_snapshot(deps)
    assert error.value.status == 503 and "data-analyst" in error.value.message


def test_intent_record_round_trip():
    """The stored response stays JSON-serializable for the replay body."""
    intent = make_intent()
    payload = json.dumps({"namespace": {"name": intent.name}}, sort_keys=True)
    record = IntentRecord(
        status=STATUS_COMPLETED,
        fingerprint=intent.fingerprint,
        name=intent.name,
        uuid=NAMESPACE_UUID,
        owner_id="frank",
        created_at="2026-12-20T00:00:00Z",
        tokenless=False,
        replay_deadline=1,
        saved_response=json.loads(payload),
    )
    assert record.saved_response == {"namespace": {"name": "sales"}}
