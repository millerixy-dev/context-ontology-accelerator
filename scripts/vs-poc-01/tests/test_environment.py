# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""环境预检：只接受本轮回环端点与隔离凭据。"""

from __future__ import annotations

from poc_driver.environment import (
    BACKENDS,
    build_environment,
    validate_environment,
)


def _env(**overrides: str) -> dict[str, str]:
    env = build_environment(
        BACKENDS["A"],
        access_key_id="AKIAPOCLOCAL0000000000",
        secret_access_key="local-only-value",
    )
    env.update(overrides)
    return env


def test_valid_environment_has_no_errors() -> None:
    assert validate_environment(_env(), BACKENDS["A"]) == []


def test_missing_and_out_of_range_endpoint_rejected() -> None:
    assert "missing:AWS_ENDPOINT_URL_DYNAMODB" in validate_environment(
        _env(AWS_ENDPOINT_URL_DYNAMODB=""), BACKENDS["A"]
    )
    assert "endpoint_host_not_loopback" in validate_environment(
        _env(AWS_ENDPOINT_URL_DYNAMODB="http://192.168.1.9:18080"), BACKENDS["A"]
    )
    assert "endpoint_port_mismatch" in validate_environment(
        _env(AWS_ENDPOINT_URL_DYNAMODB="http://127.0.0.1:8000"), BACKENDS["A"]
    )


def test_proxy_metadata_and_credential_files_rejected() -> None:
    errors = validate_environment(
        _env(HTTP_PROXY="http://proxy.example:8080", AWS_EC2_METADATA_DISABLED="false", AWS_PROFILE="dev"),
        BACKENDS["A"],
    )
    assert "proxy_set:HTTP_PROXY" in errors
    assert "metadata_not_disabled" in errors
    assert "credential_file_set:AWS_PROFILE" in errors


def test_secret_value_never_appears_in_errors() -> None:
    errors = validate_environment(_env(AWS_SECRET_ACCESS_KEY="super-secret-value"), BACKENDS["A"])
    assert all("super-secret-value" not in error for error in errors)


def test_extenddb_requires_akia_prefix() -> None:
    env = build_environment(BACKENDS["A"], access_key_id="notakia", secret_access_key="local-only-value")
    assert "access_key_prefix_invalid" in validate_environment(env, BACKENDS["A"])


def test_dynamodb_local_uses_own_port() -> None:
    env = build_environment(BACKENDS["B"], access_key_id="local", secret_access_key="local")
    assert validate_environment(env, BACKENDS["B"]) == []
    assert "endpoint_port_mismatch" in validate_environment(env, BACKENDS["A"])
