# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trusted query authorization: the per-subject decision before any Cypher read.

Group 3.1 covers the provider and the deployment rule validation; group 3.2
covers the disposable-test assembly: a fixed subject with revocable in-memory
rules that no MCP parameter, auth-off local dev identity or deployment rule
file can enable.
"""

from datetime import UTC, datetime, timedelta

import pytest
from coa_serve.tier2.cypher.authorization import (
    DISCOVER_RIGHT,
    TEST_SUBJECT,
    PermissionRequest,
    QueryAccessDeniedError,
    QueryGrant,
    TestAuthorization,
    TrustedQueryAuthorizationProvider,
    load_grants,
    test_grant,
    validate_grants,
)
from coa_serve.tier2.cypher.capability import (
    ExplicitCypherRequestError,
    validate_serve_payload,
    validate_tool_arguments,
)

DOMAIN = "retail"
SOURCE = "s2-neo4j"


def request(**overrides: object):
    """One permission request: one order, its status, by order id."""
    base = {
        "node": "SalesOrder",
        "filter_key": "order_id",
        "order_key": "O001",
        "projection": frozenset({"order_id", "order_status"}),
    }
    return PermissionRequest(**{**base, **overrides})  # type: ignore[arg-type]


def provider_with(grant: QueryGrant, *, clock=None) -> TrustedQueryAuthorizationProvider:
    """A provider over a mutable rule list, so a test can revoke mid-run."""
    grants = [grant]
    return TrustedQueryAuthorizationProvider(rules=lambda: tuple(grants), clock=clock)


@pytest.fixture
def clock():
    """A clock frozen at setup time, inside the grant's validity window."""
    now = datetime.now(UTC)
    return lambda: now


def test_authorizes_a_legal_request(clock):
    grant = test_grant()
    provider = provider_with(grant, clock=clock)
    granted = provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())
    assert granted.subject == TEST_SUBJECT
    assert granted.revision == grant.revision
    assert granted.domain == DOMAIN and granted.graph_source == SOURCE


def test_missing_subject_is_denied(clock):
    provider = provider_with(test_grant(), clock=clock)
    for subject in (None, ""):
        with pytest.raises(QueryAccessDeniedError, match="subject_missing"):
            provider.authorize(subject, DOMAIN, SOURCE, request())


def test_discovery_only_grant_is_denied(clock):
    grant = test_grant(rights=frozenset({DISCOVER_RIGHT}))
    provider = provider_with(grant, clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="discovery_only"):
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())


def test_expired_and_not_yet_valid_rules_are_denied(clock):
    now = datetime.now(UTC)
    expired = test_grant(valid_from=now - timedelta(hours=2), valid_until=now - timedelta(hours=1))
    with pytest.raises(QueryAccessDeniedError, match="rule_expired"):
        provider_with(expired, clock=clock).authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())

    future = test_grant(valid_from=now + timedelta(hours=1), valid_until=now + timedelta(hours=2))
    with pytest.raises(QueryAccessDeniedError, match="rule_not_yet_valid"):
        provider_with(future, clock=clock).authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())


def test_cross_domain_or_cross_source_rules_do_not_apply(clock):
    provider = provider_with(test_grant(), clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
        provider.authorize(TEST_SUBJECT, "wholesale", SOURCE, request())
    with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
        provider.authorize(TEST_SUBJECT, DOMAIN, "other-source", request())
    # A grant held by another subject never applies either.
    other = provider_with(test_grant(subject="someone-else"), clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
        other.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())


def test_order_key_out_of_range_is_denied(clock):
    provider = provider_with(test_grant(), clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="order_key_out_of_range"):
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(order_key="O999"))
    # An explicit whole-domain permission accepts any key.
    whole = provider_with(test_grant(order_keys=None), clock=clock)
    whole.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(order_key="O999"))


def test_status_readable_amount_not_whole_request_denied(clock):
    provider = provider_with(test_grant(), clock=clock)
    asking_amount = request(projection=frozenset({"order_id", "order_status", "amount_cents"}))
    with pytest.raises(QueryAccessDeniedError, match="field_not_readable") as excinfo:
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, asking_amount)
    # The denial never enumerates which fields *are* readable.
    assert "order_status" not in str(excinfo.value)
    assert "amount_cents" not in str(excinfo.value)


def test_unapproved_node_and_filter_key_are_denied(clock):
    provider = provider_with(test_grant(), clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="node_denied"):
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(node="Customer"))
    with pytest.raises(QueryAccessDeniedError, match="filter_key_denied"):
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(filter_key="customer_id"))


def test_newest_revision_is_the_effective_rule(clock):
    grants = [test_grant(revision=1), test_grant(revision=2, order_keys=frozenset({"O003"}))]
    provider = TrustedQueryAuthorizationProvider(rules=lambda: tuple(grants), clock=clock)
    granted = provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(order_key="O003"))
    assert granted.revision == 2
    with pytest.raises(QueryAccessDeniedError, match="order_key_out_of_range"):
        provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request(order_key="O001"))


@pytest.mark.parametrize(
    "grant",
    [
        test_grant(rights=frozenset()),
        test_grant(nodes=frozenset()),
        test_grant(filter_keys=frozenset()),
        test_grant(readable_fields=frozenset()),
        test_grant(order_keys=frozenset()),
        test_grant(valid_from=datetime.now(UTC) + timedelta(hours=1), valid_until=datetime.now(UTC)),
    ],
)
def test_validate_grants_refuses_malformed_rules(grant):
    with pytest.raises(QueryAccessDeniedError):
        validate_grants((grant,))


def test_validate_grants_refuses_duplicates():
    validate_grants((test_grant(subject="ops-reader", revision=1), test_grant(subject="ops-reader", revision=2)))
    with pytest.raises(QueryAccessDeniedError, match="rules.duplicate_revision"):
        validate_grants((test_grant(subject="ops-reader", revision=1), test_grant(subject="ops-reader", revision=1)))


# ── group 3.2: the disposable-test assembly and its guards ─────────────────


def test_test_authorization_is_revocable(clock):
    provider = TestAuthorization(test_grant()).provider(clock=clock)
    provider.authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())
    authorization = TestAuthorization(test_grant())
    authorization.revoke()
    with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
        authorization.provider(clock=clock).authorize(TEST_SUBJECT, DOMAIN, SOURCE, request())


def test_test_authorization_only_accepts_the_fixed_subject():
    with pytest.raises(QueryAccessDeniedError, match="test_grant.wrong_subject"):
        TestAuthorization(test_grant(subject="someone-else"))


def test_local_dev_identity_cannot_use_the_test_authorization(clock):
    """Auth-off local dev mode identifies itself as ``local-dev`` — no rule exists for it."""
    provider = TestAuthorization(test_grant()).provider(clock=clock)
    with pytest.raises(QueryAccessDeniedError, match="no_rule_for_scope"):
        provider.authorize("local-dev", DOMAIN, SOURCE, request())


def test_deployment_rules_refuse_the_reserved_test_subject(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text(f"[{test_grant().model_dump_json()}]")
    with pytest.raises(QueryAccessDeniedError, match="rules.reserved_test_subject"):
        load_grants(rules)


def test_deployment_rules_load_when_valid(tmp_path):
    rules = tmp_path / "rules.json"
    grant = test_grant(subject="ops-reader", order_keys=None)
    rules.write_text(f"[{grant.model_dump_json()}]")
    assert load_grants(rules) == (grant,)


@pytest.mark.parametrize(
    "field", ["subject", "authorization", "executor", "adapter", "testMode", "testOnly", "runId", "container"]
)
def test_mcp_parameters_cannot_select_identity_or_executor(field):
    """Neither the tool arguments nor the Serve options can carry identity or adapter keys."""
    arguments = {
        "query": "订单 O001 的支付状态是什么？",
        "namespaceId": "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1",
        "strategy": "nl_to_cypher",
        "tierOverride": 2,
        field: TEST_SUBJECT,
    }
    with pytest.raises(ExplicitCypherRequestError) as excinfo:
        validate_tool_arguments(arguments)
    assert excinfo.value.field == field
    assert excinfo.value.reason == "not an accepted parameter"


def test_serve_payload_options_cannot_select_identity_or_executor():
    payload = {
        "query": "订单 O001 的支付状态是什么？",
        "options": {
            "strategy": "nl_to_cypher",
            "tierOverride": 2,
            "executor": "local-community",
            "subject": TEST_SUBJECT,
        },
    }
    with pytest.raises(ExplicitCypherRequestError) as excinfo:
        validate_serve_payload(payload)
    assert excinfo.value.field == "options.executor"
