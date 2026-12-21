# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Subprocess tests: the CLI validates every input before binding the port."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

RETAIL = "11111111-1111-4111-8111-111111111111"

BASE_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "COA_AUTH_ENDPOINT": "http://127.0.0.1:18080",
    "COA_AUTH_ENDPOINT_PORT": "18080",
    "COA_AUTH_REGION": "us-east-1",
    "COA_AUTH_ROLES_TABLE": "coa-poc-roles",
    "COA_AUTH_RRM_TABLE": "coa-poc-resource-role-mappings",
    "COA_AUTH_OIDC_BINDING_TABLE": "coa-poc-oidc-bindings",
    "COA_AUTH_ACCESS_KEY_ID": "test-key",
    "COA_AUTH_SECRET_ACCESS_KEY": "test-secret",
    "COA_VS01_READER_USER": "reader",
    "COA_VS01_READER_PASSWORD": "reader-pass",
}

OIDC_CONFIG: dict[str, Any] = {
    "version": 1,
    "issuers": [
        {
            "issuer": "http://127.0.0.1:9/realms/coa-local-test",
            "jwks_uri": "http://127.0.0.1:9/realms/coa-local-test/protocol/openid-connect/certs",
            "clients": ["coa-local-mcp", "coa-local-api"],
            "audience": "coa-local-api",
        }
    ],
}

TRUST_CONFIG = {"version": 1, "principals": {"alice": {"user_id": "alice", "enabled": True}}, "groups": {}}


def prepare_workspace(tmp_path: Path) -> dict[str, Path]:
    """Create a complete, valid input set for one server start."""
    oidc_path = tmp_path / "oidc-config.json"
    trust_path = tmp_path / "trust-config.json"
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    oidc_path.write_text(json.dumps(OIDC_CONFIG), encoding="utf-8")
    trust_path.write_text(json.dumps(TRUST_CONFIG), encoding="utf-8")
    return {"oidc": oidc_path, "trust": trust_path, "state": state_dir}


def run_cli(args: list[str], env: dict[str, str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    """Run the CLI module in a subprocess with the given environment."""
    return subprocess.run(
        [sys.executable, "-m", "coa_mcp.local_http.main", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def full_args(workspace: dict[str, Path], port: int) -> list[str]:
    return [
        "--port",
        str(port),
        "--oidc-config",
        str(workspace["oidc"]),
        "--trust-config",
        str(workspace["trust"]),
        "--state",
        str(workspace["state"]),
    ]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.unit
class TestStartupFailures:
    def test_non_loopback_host_exits_before_binding(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        result = run_cli(["--host", "0.0.0.0", *full_args(workspace, free_port())], dict(BASE_ENV))
        assert result.returncode == 2
        assert "loopback" in result.stderr
        assert "listening on" not in result.stdout

    def test_ipv6_any_host_exits_before_binding(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        result = run_cli(["--host", "::", *full_args(workspace, free_port())], dict(BASE_ENV))
        assert result.returncode == 2
        assert "loopback" in result.stderr

    def test_missing_required_arguments_fail(self, tmp_path: Path) -> None:
        result = run_cli(["--port", str(free_port())], dict(BASE_ENV))
        assert result.returncode == 2
        assert "--oidc-config is required" in result.stderr

    def test_missing_reader_credentials_fail(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        env = {key: value for key, value in BASE_ENV.items() if not key.startswith("COA_VS01_READER")}
        result = run_cli(full_args(workspace, free_port()), env)
        assert result.returncode == 2
        assert "COA_VS01_READER_USER" in result.stderr

    def test_missing_state_directory_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        args = full_args(workspace, free_port())
        args[args.index(str(workspace["state"]))] = str(tmp_path / "no-such-state")
        result = run_cli(args, dict(BASE_ENV))
        assert result.returncode == 2
        assert "state directory" in result.stderr

    def test_missing_trust_config_file_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        args = full_args(workspace, free_port())
        args[args.index(str(workspace["trust"]))] = str(tmp_path / "no-trust.json")
        result = run_cli(args, dict(BASE_ENV))
        assert result.returncode == 2
        assert "trust config" in result.stderr

    def test_invalid_oidc_config_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        bad = dict(OIDC_CONFIG)
        bad["issuers"] = [
            {**OIDC_CONFIG["issuers"][0], "issuer": "https://remote.example.com/realms/x"}  # non-loopback
        ]
        workspace["oidc"].write_text(json.dumps(bad), encoding="utf-8")
        result = run_cli(full_args(workspace, free_port()), dict(BASE_ENV))
        assert result.returncode == 2
        assert "issuer_not_loopback" in result.stderr

    def test_unregistered_mcp_client_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        args = [*full_args(workspace, free_port()), "--mcp-allowed-client", "coa-unknown-client"]
        result = run_cli(args, dict(BASE_ENV))
        assert result.returncode == 2
        assert "coa-unknown-client" in result.stderr

    def test_endpoint_table_conflict_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        env = dict(BASE_ENV)
        env["COA_AUTH_RRM_TABLE"] = env["COA_AUTH_ROLES_TABLE"]  # names must be distinct
        result = run_cli(full_args(workspace, free_port()), env)
        assert result.returncode == 2
        assert "table_names_not_distinct" in result.stderr

    def test_non_loopback_allowed_origin_fails(self, tmp_path: Path) -> None:
        workspace = prepare_workspace(tmp_path)
        args = [*full_args(workspace, free_port()), "--allowed-origin", "https://example.com"]
        result = run_cli(args, dict(BASE_ENV))
        assert result.returncode == 2
        assert "allowed origin" in result.stderr


@pytest.mark.unit
class TestSuccessfulStartup:
    def test_starts_binds_loopback_and_exits_cleanly(self, tmp_path: Path) -> None:
        """The happy path binds /mcp on the loopback port, then SIGTERM exits 0."""
        import signal
        import time

        workspace = prepare_workspace(tmp_path)
        port = free_port()
        process = subprocess.Popen(
            [sys.executable, "-m", "coa_mcp.local_http.main", *full_args(workspace, port)],
            env=dict(BASE_ENV),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stream = process.stdout
            assert stream is not None
            banner = stream.readline()
            deadline = time.time() + 10
            while "listening on" not in banner and time.time() < deadline:
                banner = stream.readline()
            assert "listening on" in banner, f"no startup banner: {banner!r}"
            assert f"127.0.0.1:{port}/mcp" in banner
            # Poll until the port actually accepts loopback connections.
            deadline = time.time() + 10
            last_error: Exception | None = None
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        last_error = None
                        break
                except OSError as exc:
                    last_error = exc
                    time.sleep(0.1)
            assert last_error is None, f"port never accepted connections: {last_error}"
        finally:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=10)
        assert process.returncode == 0
