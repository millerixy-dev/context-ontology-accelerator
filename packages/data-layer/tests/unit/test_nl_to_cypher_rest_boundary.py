# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The REST edge recognizes ``nl_to_cypher`` but never forwards it.

The strategy is reachable through MCP only. Both the top-level ``strategy`` and
a nested ``options.strategy`` count, so a request naming it in both — even with
conflicting values — ends here, and the Context Manager is never called.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

# The handler module reads env vars at import time.
with patch.dict(
    "os.environ",
    {
        "AGENTCORE_RUNTIME_ARN": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/test",
        "AWS_REGION": "us-east-1",
        "ALLOWED_ORIGIN": "https://app.example.com",
        "ONTOLOGY_PROXY_LAMBDA_ARN": "arn:aws:lambda:us-east-1:123456789012:function:test-ontology-proxy",
    },
):
    from coa_data_layer import handler as handler_module
    from coa_data_layer.handler import handler


def _query_event(body: dict) -> dict:
    """A minimal API Gateway proxy event for POST /query."""
    return {
        "httpMethod": "POST",
        "resource": "/namespaces/{namespaceId}/query",
        "pathParameters": {"namespaceId": "22222222-2222-4222-8222-222222222222"},
        "body": json.dumps(body),
        "headers": {"Authorization": "Bearer test-token"},
        "requestContext": {
            "authorizer": {
                "principalId": "user@example.com",
                "email": "user@example.com",
                "groups": "",
                "globalRoles": "",
            }
        },
    }


@pytest.mark.unit
class TestNlToCypherIsRefusedOnRest:
    @pytest.mark.parametrize(
        "body",
        [
            {"query": "q", "strategy": "nl_to_cypher"},
            {"query": "q", "options": {"strategy": "nl_to_cypher"}},
            {"query": "q", "strategy": "nl_to_cypher", "tierOverride": 2, "mode": "standard"},
            # Conflicting spellings: the nested one names it, so it still stops here.
            {"query": "q", "strategy": "nl_to_sql", "options": {"strategy": "nl_to_cypher"}},
            {"query": "q", "strategy": "nl_to_cypher", "options": {"strategy": "nl_to_sql"}},
        ],
    )
    def test_it_returns_400_without_calling_the_context_manager(self, body):
        with patch.object(handler_module, "_invoke_context_manager") as invoke:
            result = handler(_query_event(body), None)

        assert result["statusCode"] == 400
        assert json.loads(result["body"])["error"] == "ValidationError"
        invoke.assert_not_called()

    @pytest.mark.parametrize("enabled", ["true", "false"])
    def test_the_deployment_capability_switch_does_not_change_the_answer(self, enabled, monkeypatch):
        monkeypatch.setenv("COA_LPG_CYPHER_ENABLED", enabled)
        monkeypatch.setenv("COA_LPG_CYPHER_TARGET_VERSION", "0.4.0")
        with patch.object(handler_module, "_invoke_context_manager") as invoke:
            result = handler(_query_event({"query": "q", "strategy": "nl_to_cypher"}), None)

        assert result["statusCode"] == 400
        invoke.assert_not_called()

    @pytest.mark.parametrize("strategy", ["nl_to_sql", "ontop", "nl_to_sparql", "best"])
    def test_a_native_strategy_is_still_forwarded(self, strategy):
        with patch.object(handler_module, "_invoke_context_manager", return_value={"statusCode": 200}) as invoke:
            handler(_query_event({"query": "q", "strategy": strategy}), None)

        invoke.assert_called_once()
        assert invoke.call_args.args[0]["options"]["strategy"] == strategy

    def test_an_unknown_strategy_still_fails_validation_on_its_own_terms(self):
        with patch.object(handler_module, "_invoke_context_manager") as invoke:
            result = handler(_query_event({"query": "q", "strategy": "not_a_strategy"}), None)

        assert result["statusCode"] == 400
        invoke.assert_not_called()
