# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Endpoint gate tests: loopback-only, no proxy/metadata fallback, no secret echo."""

from __future__ import annotations

from coa_mcp.local_auth.endpoint import EndpointConfig, build_environment, validate


def _config(**overrides: object) -> EndpointConfig:
    base = dict(
        url="http://127.0.0.1:18080",
        port=18080,
        region="us-east-1",
        roles_table="roles",
        rrm_table="rrm",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="secret",
    )
    base.update(overrides)
    return EndpointConfig(**base)  # type: ignore[arg-type]


def test_valid_config_has_no_errors():
    assert validate(_config()) == []


def test_rejects_missing_endpoint_and_tables():
    errors = validate(_config(url="", roles_table="", rrm_table=""))
    assert "missing:url" in errors
    assert "missing:roles_table" in errors
    assert "missing:rrm_table" in errors


def test_rejects_non_loopback_and_wrong_port_and_scheme():
    assert "endpoint_host_not_loopback" in validate(_config(url="http://10.0.0.5:18080"))
    assert "endpoint_port_mismatch" in validate(_config(url="http://127.0.0.1:8000"))
    assert "endpoint_scheme_not_http" in validate(_config(url="https://127.0.0.1:18080"))


def test_rejects_distinct_table_names_and_extra_components():
    assert "table_names_not_distinct" in validate(_config(roles_table="same", rrm_table="same"))
    assert "endpoint_contains_extra_components" in validate(_config(url="http://user@127.0.0.1:18080/path?x=1#f"))


def test_environment_closes_proxy_and_metadata():
    env = build_environment(_config())
    assert env["AWS_EC2_METADATA_DISABLED"] == "true"
    assert env["NO_PROXY"] == "*"
    assert env["HTTP_PROXY"] == "" and env["HTTPS_PROXY"] == "" and env["ALL_PROXY"] == ""
    assert env["AWS_PROFILE"] == "" and env["AWS_SHARED_CREDENTIALS_FILE"] == ""
    assert env["AWS_ENDPOINT_URL_DYNAMODB"] == "http://127.0.0.1:18080"
