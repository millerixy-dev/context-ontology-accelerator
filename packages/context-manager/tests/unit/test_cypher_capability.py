# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The explicit Cypher capability gate and parameter matrix.

The gate is what separates "the contract publishes ``nl_to_cypher``" from "this
deployment runs it": an unenabled deployment, an unregistered or mismatched
target version, and a forbidden parameter combination must all stop the request
before any session read or engine call.
"""

from __future__ import annotations

import pytest
from coa_serve.tier2.cypher import capability

pytestmark = pytest.mark.unit


@pytest.fixture
def _enabled(monkeypatch):
    """A deployment that turned the strategy on and registered the supported target."""
    monkeypatch.setenv(capability.ENABLED_ENV, "true")
    monkeypatch.setenv(capability.TARGET_VERSION_ENV, capability.SUPPORTED_TARGET_VERSION)


def _payload(**options) -> dict:
    """A minimal raw Context Manager payload carrying ``options``."""
    return {"query": "q", "namespace": "ns", "profile": {}, "options": {"strategy": capability.STRATEGY, **options}}


class TestCapabilityGate:
    def test_it_is_off_by_default(self, monkeypatch):
        monkeypatch.delenv(capability.ENABLED_ENV, raising=False)
        monkeypatch.delenv(capability.TARGET_VERSION_ENV, raising=False)
        assert capability.available() is False

    def test_an_enabled_flag_alone_is_a_mixed_upgrade(self, monkeypatch):
        monkeypatch.setenv(capability.ENABLED_ENV, "true")
        monkeypatch.delenv(capability.TARGET_VERSION_ENV, raising=False)
        assert capability.enabled() is True
        assert capability.available() is False

    def test_an_unknown_target_version_is_refused(self, monkeypatch):
        monkeypatch.setenv(capability.ENABLED_ENV, "true")
        monkeypatch.setenv(capability.TARGET_VERSION_ENV, "0.3.0")
        assert capability.available() is False

    def test_a_registered_target_version_alone_does_not_enable_it(self, monkeypatch):
        monkeypatch.delenv(capability.ENABLED_ENV, raising=False)
        monkeypatch.setenv(capability.TARGET_VERSION_ENV, capability.SUPPORTED_TARGET_VERSION)
        assert capability.available() is False

    def test_both_conditions_together_allow_it(self, _enabled):
        assert capability.available() is True


class TestServePayloadMatrix:
    def test_a_minimal_pinned_request_is_accepted(self):
        capability.validate_serve_payload(_payload(tierOverride=2))

    def test_a_request_without_a_tier_pin_is_refused(self):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload(_payload())
        assert caught.value.field == "options.tierOverride"

    @pytest.mark.parametrize("tier", [1, 3, "2", 2.0, True])
    def test_only_an_integer_tier_two_pin_is_accepted(self, tier):
        with pytest.raises(capability.ExplicitCypherRequestError):
            capability.validate_serve_payload(_payload(tierOverride=tier))

    @pytest.mark.parametrize("mode", ["deep-reasoning", "agentic", 1])
    def test_only_standard_mode_is_accepted(self, mode):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload(_payload(tierOverride=2, mode=mode))
        assert caught.value.field == "options.mode"

    def test_omitting_the_mode_is_standard(self):
        capability.validate_serve_payload(_payload(tierOverride=2))

    def test_execute_false_is_refused(self):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload(_payload(tierOverride=2, execute=False))
        assert caught.value.field == "options.execute"

    def test_execute_true_is_accepted(self):
        capability.validate_serve_payload(_payload(tierOverride=2, execute=True))

    @pytest.mark.parametrize(
        "options",
        [
            {"dimensions": [{"name": "region", "value": "west"}]},
            {"nameCatalog": True},
            {"maxResults": 0},
            {"maxResults": -1},
            {"maxResults": "10"},
            {"timeoutMs": 0},
            {"includeSupporting": "yes"},
            {"includeDebugInfo": 1},
            {"allowClarification": "true"},
        ],
    )
    def test_forbidden_option_values_are_refused(self, options):
        with pytest.raises(capability.ExplicitCypherRequestError):
            capability.validate_serve_payload(_payload(tierOverride=2, **options))

    @pytest.mark.parametrize(
        "options",
        [
            {"maxResults": 1},
            {"timeoutMs": 1000},
            {"includeSupporting": True},
            {"includeDebugInfo": True},
            {"includeDebugInfo": False},
            {"allowClarification": False},
            {"nameCatalog": False},
        ],
    )
    def test_accepted_option_values_pass(self, options):
        capability.validate_serve_payload(_payload(tierOverride=2, **options))

    @pytest.mark.parametrize(
        "key",
        ["structuredRequest", "stream", "sessionId", "startSession", "answersClarification", "startTier"],
    )
    def test_a_competing_request_path_is_refused(self, key):
        payload = _payload(tierOverride=2)
        payload[key] = True
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload(payload)
        assert caught.value.field == key

    @pytest.mark.parametrize(
        "key",
        ["cypher", "statement", "endpoint", "database", "generation", "scope", "userId", "requestId"],
    )
    def test_an_undeclared_option_key_is_refused(self, key):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload(_payload(tierOverride=2, **{key: "x"}))
        assert caught.value.field == f"options.{key}"

    def test_a_payload_without_options_is_refused(self):
        with pytest.raises(capability.ExplicitCypherRequestError):
            capability.validate_serve_payload({"query": "q", "namespace": "ns"})

    def test_a_payload_naming_another_strategy_is_refused(self):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_serve_payload({"query": "q", "namespace": "ns", "options": {"strategy": "nl_to_sql"}})
        assert caught.value.field == "options.strategy"


class TestToolArgumentMatrix:
    def test_a_minimal_pinned_call_is_accepted(self):
        capability.validate_tool_arguments(
            {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher", "tierOverride": 2}
        )

    @pytest.mark.parametrize("tier", [None, 1, 3, "2", 2.0])
    def test_only_an_integer_tier_two_pin_is_accepted(self, tier):
        arguments = {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher"}
        if tier is not None:
            arguments["tierOverride"] = tier
        with pytest.raises(capability.ExplicitCypherRequestError):
            capability.validate_tool_arguments(arguments)

    @pytest.mark.parametrize(
        "key",
        ["answersClarification", "sessionId", "startTier", "stream", "structuredRequest", "cypher"],
    )
    def test_an_undeclared_tool_parameter_is_refused(self, key):
        arguments = {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher", "tierOverride": 2, key: "x"}
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_tool_arguments(arguments)
        assert caught.value.field == key

    def test_start_session_false_is_accepted(self):
        capability.validate_tool_arguments(
            {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher", "tierOverride": 2, "startSession": False}
        )

    def test_start_session_true_is_refused(self):
        with pytest.raises(capability.ExplicitCypherRequestError) as caught:
            capability.validate_tool_arguments(
                {"query": "q", "namespaceId": "ns", "strategy": "nl_to_cypher", "tierOverride": 2, "startSession": True}
            )
        assert caught.value.field == "startSession"
