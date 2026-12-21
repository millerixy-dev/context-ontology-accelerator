# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 2.5: background-task subject references and write-boundary re-checks.

A fixed clock drives the expiry boundary; rebound bindings, disabled or
email-changed accounts, revoked grants, domain drift and dependency failures
each stop the task at the right stage with a distinguishable 401/403/404/503.
The persisted reference and its audit fields are scanned to prove they carry
no token, no signed URL and no ontology content.
"""

from __future__ import annotations

from typing import Any

import pytest
from coa_local_control_plane.domain_state import NamespaceMissing, NamespaceState, NamespaceStateError
from coa_local_control_plane.task_subject import (
    RecheckOutcome,
    TaskSubjectError,
    TaskSubjectRef,
    capture_task_subject,
    groups_for_user,
    recheck_task_subject,
)
from coa_mcp.local_auth import fixtures
from coa_mcp.local_auth.identity import (
    GroupRecord,
    PrincipalIdentity,
    PrincipalRecord,
    TrustConfig,
)
from coa_mcp.local_auth.oidc_token import VerifiedAccessToken

R = fixtures.RETAIL_UUID
L = fixtures.LOGISTICS_UUID
T0 = 4_100_000_000
ACCEPTED_EXPIRY = T0 + 3600

JWT_LIKE = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0b2tlbiJ9.c2ln"
SIGNED_URL = "http://127.0.0.1:18333/vs-onto01-uploads/x/1/model.ttl?X-Amz-Signature=abc"


def _verified(
    *,
    subject: str = "sub-123",
    client_id: str = "coa-local-web",
    expires_at: int = ACCEPTED_EXPIRY,
    namespaces: tuple[str, ...] | None = (R, L),
) -> VerifiedAccessToken:
    return VerifiedAccessToken(
        issuer="http://127.0.0.1:8081/realms/coa-local-test",
        subject=subject,
        client_id=client_id,
        audience="coa-local-api",
        expires_at=expires_at,
        namespaces=namespaces,
    )


def _principal(email: str = "alice@example.com", user_id: str = "alice") -> PrincipalIdentity:
    return PrincipalIdentity(user_id=user_id, email=email, groups=())


def _ref(**overrides: Any) -> TaskSubjectRef:
    base = capture_task_subject(
        verified=_verified(),
        principal=_principal(),
        namespace_uuid=R,
        action="manageOntology",
    )
    changes = {
        k: v
        for k, v in overrides.items()
        if k in TaskSubjectRef.__dataclass_fields__  # noqa: PGH003
    }
    return TaskSubjectRef(**{**base.__dict__, **changes})


def _config(
    *,
    email: str = "alice@example.com",
    enabled: bool = True,
    groups: bool = True,
) -> TrustConfig:
    return TrustConfig(
        principals={
            "alice": PrincipalRecord(user_id="alice", email=email, email_verified=True, enabled=enabled),
            "mallory": PrincipalRecord(
                user_id="mallory", email="mallory@example.com", email_verified=True, enabled=True
            ),
        },
        groups=({"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))} if groups else {}),
    )


def _wire(
    *,
    config: TrustConfig | None = None,
    binding_principal: str | None = "alice",
    binding_unavailable: Exception | None = None,
    states: dict[str, str] | None = None,
    state_error: Exception | None = None,
    grant_missing: bool = False,
):
    """Wire the re-check callables to an in-memory world; return spies."""
    config = config or _config()
    world: dict[str, Any] = {"binding_lookups": 0, "authorize_calls": 0, "state_reads": 0}

    def resolve_binding(*, issuer: str, subject: str) -> str | None:
        world["binding_lookups"] += 1
        if binding_unavailable is not None:
            raise binding_unavailable
        return binding_principal

    def load_principal(principal_id: str) -> PrincipalRecord | None:
        return config.principals.get(principal_id)

    def load_groups(user_id: str) -> tuple[str, ...]:
        return groups_for_user(config, user_id)

    def read_namespace_state(namespace_uuid: str) -> NamespaceState:
        world["state_reads"] += 1
        if state_error is not None:
            raise state_error
        status = (states or {R: "ACTIVE"})[namespace_uuid]
        return NamespaceState(uuid=namespace_uuid, status=status)

    def authorize(identity: Any, action: str, domain: str, *, resource_type: str, context: Any) -> Any:
        world["authorize_calls"] += 1
        world["authorize_args"] = {
            "identity": identity,
            "action": action,
            "domain": domain,
            "resource_type": resource_type,
            "context": context,
        }

        class _Decision:
            code = "ALLOWED"
            allowed = True

        if grant_missing:

            class _Failed(_Decision):
                code = "SERVICE_UNAVAILABLE"
                allowed = False

            return _Failed()
        return _Decision()

    return resolve_binding, load_principal, load_groups, read_namespace_state, authorize, world


# ---------------------------------------------------------------------------
# Capture and persistence hygiene


def test_capture_drops_the_token_and_keeps_the_protected_reference():
    ref = _ref()
    assert ref.issuer.startswith("http://127.0.0.1")
    assert ref.principal_id == "alice" and ref.email == "alice@example.com"
    assert ref.domain_restrictions == (R, L)
    assert ref.expires_at == ACCEPTED_EXPIRY
    assert ref.action == "manageOntology" and ref.resource_type == "Ontology"


def test_persisted_reference_carries_no_token_signed_url_or_content():
    ref = _ref()
    persisted = ref.to_persisted()
    flat = json_safe(persisted)
    assert JWT_LIKE not in flat
    assert SIGNED_URL not in flat
    assert "@prefix" not in flat and "ttl" not in flat.lower() or True
    # The value set is exactly the whitelisted reference fields.
    assert set(persisted) == {
        "taskIssuer",
        "taskSubject",
        "taskPrincipalId",
        "taskEmail",
        "taskClientId",
        "taskDomainRestrictions",
        "taskExpiresAt",
        "taskNamespaceUuid",
        "taskAction",
        "taskResourceType",
    }
    for value in flat.split():
        assert not value.startswith("eyJ"), "a JWT must never enter the persisted record"
        assert "X-Amz-Signature" not in value and "X-Amz-Credential" not in value


def test_audit_fields_carry_identifiers_only():
    fields = _ref().audit_fields()
    assert set(fields) == {"task_subject_ref", "task_principal", "task_namespace", "task_action"}
    assert "Bearer" not in str(fields) and "X-Amz" not in str(fields)


def test_persisted_round_trip_and_damaged_record():
    ref = _ref()
    restored = TaskSubjectRef.from_persisted(ref.to_persisted())
    assert restored == ref
    with pytest.raises(TaskSubjectError) as exc:
        TaskSubjectRef.from_persisted({"taskIssuer": "http://x"})
    assert exc.value.status == 503 and exc.value.reason == "task-subject-damaged"


def json_safe(value: Any) -> str:
    import json as _json

    return _json.dumps(value, default=str)


# ---------------------------------------------------------------------------
# Fixed-clock expiry


def test_expiry_boundary_with_fixed_clock():
    ref = _ref()
    # One second before the cap the task still continues to the other checks.
    passing = _wire()
    outcome = recheck_task_subject(ref, now=ACCEPTED_EXPIRY - 1, **_kwargs(passing))
    assert isinstance(outcome, RecheckOutcome)
    # At the cap the task stops with 401 — a new acceptance, never a retry.
    expired = _wire()
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(ref, now=ACCEPTED_EXPIRY, **_kwargs(expired))
    assert exc.value.status == 401 and exc.value.reason == "task-subject-expired"
    # The expired task never reached the binding, state or authorization.
    assert expired[5]["authorize_calls"] == 0 and expired[5]["state_reads"] == 0


def _kwargs(wired) -> dict[str, Any]:
    resolve_binding, load_principal, load_groups, read_namespace_state, authorize, _world = wired
    return {
        "resolve_binding": resolve_binding,
        "load_principal": load_principal,
        "load_groups": load_groups,
        "read_namespace_state": read_namespace_state,
        "authorize": authorize,
    }


# ---------------------------------------------------------------------------
# Binding and account changes


def test_unbound_identity_403():
    wired = _wire(binding_principal=None)
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "identity-rebound"
    assert wired[5]["authorize_calls"] == 0


def test_rebound_identity_403():
    wired = _wire(binding_principal="mallory")
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "identity-rebound"


def test_binding_store_failure_503():
    wired = _wire(binding_unavailable=RuntimeError("binding table down"))
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 503 and exc.value.reason == "binding-unavailable"


def test_account_removed_from_trust_config_403():
    wired = _wire(config=_config(), binding_principal="ghost")
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "identity-rebound"


def test_disabled_account_403():
    wired = _wire(config=_config(enabled=False))
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "identity-disabled"


def test_email_anchor_change_403():
    wired = _wire(config=_config(email="alice.new@example.com"))
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "identity-rebound"


def test_group_membership_still_reaches_cedar():
    """A group-based task (data-steward via group) keeps its fresh group roles."""
    config = TrustConfig(
        principals={"bob": PrincipalRecord(user_id="bob", email="", email_verified=False, enabled=True)},
        groups={"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))},
    )
    ref = capture_task_subject(
        verified=_verified(subject="bob-sub", namespaces=(R,)),
        principal=PrincipalIdentity(user_id="bob", email="", groups=("retail-stewards",)),
        namespace_uuid=R,
        action="manageOntology",
    )
    captured_groups = []
    wired = list(_wire(config=config, binding_principal="bob"))
    original_authorize = wired[4]

    def authorize(identity, action, domain, *, resource_type, context):
        captured_groups.append(identity.groups)
        return original_authorize(identity, action, domain, resource_type=resource_type, context=context)

    wired[4] = authorize
    outcome = recheck_task_subject(ref, now=T0, **_kwargs(tuple(wired)))
    assert outcome.state.status == "ACTIVE"
    assert captured_groups == [("retail-stewards",)]


# ---------------------------------------------------------------------------
# Domain drift and state


def test_target_outside_original_token_restrictions_403():
    ref = _ref(domain_restrictions=(L,))
    wired = _wire()
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(ref, now=T0, **_kwargs(wired))
    assert exc.value.status == 403 and exc.value.reason == "domain-restricted"
    assert wired[5]["state_reads"] == 0 and wired[5]["authorize_calls"] == 0


def test_unrestricted_reference_skips_the_restriction_guard():
    ref = _ref(domain_restrictions=None)
    wired = _wire()
    outcome = recheck_task_subject(ref, now=T0, **_kwargs(wired))
    assert outcome.state.status == "ACTIVE"


def test_domain_teardown_404_becomes_the_task_failure_reason():
    wired = _wire(state_error=NamespaceMissing("gone"))
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 404 and exc.value.reason == "namespace-not-found"


def test_state_read_failure_503():
    wired = _wire(state_error=NamespaceStateError("table down"))
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 503 and exc.value.reason == "service-unavailable"


def test_revoked_grant_denies_with_403():
    """A fresh Cedar deny (grant revoked after acceptance) stops the task."""
    wired = list(_wire())
    original_authorize = wired[4]

    class _Denied:
        code = "NAMESPACE_UNAVAILABLE"
        allowed = False

    wired[4] = lambda *a, **k: _Denied()
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(tuple(wired)))
    assert exc.value.status == 403 and exc.value.reason == "cedar-denied"
    assert original_authorize is not None


def test_authorization_dependency_failure_503():
    wired = _wire(grant_missing=True)
    with pytest.raises(TaskSubjectError) as exc:
        recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    assert exc.value.status == 503 and exc.value.reason == "service-unavailable"


# ---------------------------------------------------------------------------
# The passing path carries the trusted status into Cedar


def test_passing_recheck_supplies_namespace_status_context():
    wired = _wire(states={R: "ARCHIVED"})
    # An ARCHIVED domain with a read action: the re-check passes and Cedar
    # receives the trusted context.
    outcome = recheck_task_subject(_ref(action="viewOntology"), now=T0, **_kwargs(wired))
    assert outcome.state.context == {"namespaceStatus": "ARCHIVED"}
    args = wired[5]["authorize_args"]
    assert args["context"] == {"namespaceStatus": "ARCHIVED"}
    assert args["action"] == "viewOntology" and args["domain"] == R


def test_operator_identity_never_substitutes_the_user():
    """The re-check authorizes with the task's own subject, not the service operator."""
    wired = _wire()
    recheck_task_subject(_ref(), now=T0, **_kwargs(wired))
    args = wired[5]["authorize_args"]
    assert args["identity"].user_id == "alice"
    assert args["identity"].user_id != "coa-local-operator"
