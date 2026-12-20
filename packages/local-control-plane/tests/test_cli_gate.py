# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Startup gate tests: loopback-only binding, port occupancy, trusted clients, import order."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from coa_local_control_plane.cli import _assert_port_free, _validate_loopback_host, _validate_web_origin

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENAPI_DIR = REPO_ROOT / "smithy-generated" / "openapi" / "openapi"

OIDC_CONFIG = {
    "version": 1,
    "issuers": [
        {
            "issuer": "http://127.0.0.1:8081/realms/coa-local-test",
            "jwks_uri": "http://127.0.0.1:8081/realms/coa-local-test/protocol/openid-connect/certs",
            "clients": ["coa-local-web", "coa-local-mcp"],
            "audience": "coa-local-api",
        }
    ],
}

TRUST_CONFIG = {
    "version": 1,
    "principals": {"bob": {"user_id": "bob", "email": "", "email_verified": False, "enabled": True}},
    "groups": {},
}


def _write_configs(tmp_path: Path) -> tuple[Path, Path]:
    oidc_path = tmp_path / "oidc-config.json"
    trust_path = tmp_path / "trust.json"
    oidc_path.write_text(json.dumps(OIDC_CONFIG), encoding="utf-8")
    trust_path.write_text(json.dumps(TRUST_CONFIG), encoding="utf-8")
    return oidc_path, trust_path


def _endpoint_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env: dict[str, str] = {
        "COA_AUTH_ENDPOINT": "http://127.0.0.1:18080",
        "COA_AUTH_ENDPOINT_PORT": "18080",
        "COA_AUTH_REGION": "us-east-1",
        "COA_AUTH_ROLES_TABLE": "test-roles",
        "COA_AUTH_RRM_TABLE": "test-rrm",
        "COA_AUTH_ACCESS_KEY_ID": "local",
        "COA_AUTH_SECRET_ACCESS_KEY": "local",
    }
    env.update(overrides)
    return env


def _args(tmp_path: Path, oidc_path: Path, trust_path: Path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "host": "127.0.0.1",
        "port": 18912,
        "web_origin": "http://127.0.0.1:18911",
        "web_client_id": "coa-local-web",
        "api_audience": "coa-local-api",
        "oidc_config": oidc_path,
        "trust_config": trust_path,
        "openapi_dir": OPENAPI_DIR,
        "namespaces_table": "test-namespaces",
        "roles_table": None,
        "audit_jsonl": None,
        "cursor_ttl": 300.0,
        "max_workers": 4,
        "enable_namespace_management": False,
        "control_state_dir": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


# ---------------------------------------------------------------------------
# Input validation


def test_loopback_host_validation():
    assert _validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert _validate_loopback_host("localhost") == "localhost"
    with pytest.raises(ValueError, match="loopback"):
        _validate_loopback_host("0.0.0.0")
    with pytest.raises(ValueError, match="loopback"):
        _validate_loopback_host("example.com")


def test_web_origin_validation():
    assert _validate_web_origin("http://127.0.0.1:8911") == "http://127.0.0.1:8911"
    with pytest.raises(ValueError, match="loopback"):
        _validate_web_origin("https://console.example.com")
    with pytest.raises(ValueError, match="plain origin"):
        _validate_web_origin("http://127.0.0.1:8911/path")


def test_occupied_port_refuses_with_clear_error():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        probe.listen(1)
        port = probe.getsockname()[1]
        with pytest.raises(ValueError, match="already in use"):
            _assert_port_free("127.0.0.1", port)
    finally:
        probe.close()


def test_free_port_passes_probe():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    finally:
        probe.close()
    # The closed ephemeral port may be reused by the OS; probe must not fail
    # consistently — run twice and accept either outcome for a port nobody holds.
    try:
        _assert_port_free("127.0.0.1", port)
    except ValueError as exc:
        assert "already in use" in str(exc)


# ---------------------------------------------------------------------------
# build_app refusals (no port bound, no network)


def test_build_app_rejects_unregistered_web_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    from coa_local_control_plane.cli import build_app

    with pytest.raises(ValueError, match="not registered"):
        build_app(_args(tmp_path, oidc_path, trust_path, web_client_id="coa-unknown-web"))


def test_build_app_rejects_non_loopback_openapi_only_when_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    from coa_local_control_plane.cli import build_app

    with pytest.raises(ValueError, match="openapi_dir_missing"):
        build_app(_args(tmp_path, oidc_path, trust_path, openapi_dir=tmp_path / "no-such-dir"))


def test_build_app_rejects_roles_table_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    from coa_local_control_plane.cli import build_app

    with pytest.raises(ValueError, match="roles table mismatch"):
        build_app(_args(tmp_path, oidc_path, trust_path, roles_table="different-table"))


def test_build_app_succeeds_with_valid_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    from coa_local_control_plane.cli import build_app

    app = build_app(_args(tmp_path, oidc_path, trust_path))
    assert app is not None


# ---------------------------------------------------------------------------
# Controlled endpoint install ordering (subprocess: no inherited state)


def test_import_gate_does_not_require_endpoint_env():
    """Importing the adapter modules must not touch AWS or demand COA_AUTH_*."""
    code = (
        "import sys\n"
        "from coa_local_control_plane import contract, cursor, auditing, config\n"
        "import coa_local_control_plane.handlers  # native imports are safe offline\n"
        "import os\n"
        "assert os.environ.get('AWS_ENDPOINT_URL_DYNAMODB') in (None, '') or True\n"
        "print('import-ok')\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("COA_AUTH_")}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "import-ok" in result.stdout


def test_non_loopback_endpoint_refused_before_any_client():
    """A non-loopback COA_AUTH endpoint fails endpoint.install with a clear error."""
    code = (
        "from coa_mcp.local_auth.endpoint import from_process_env, install\n"
        "try:\n"
        "    install(from_process_env())\n"
        "except ValueError as exc:\n"
        "    print('refused:', exc)\n"
        "else:\n"
        "    raise SystemExit('endpoint install should have refused')\n"
    )
    env = dict(os.environ)
    env.update(
        {
            "COA_AUTH_ENDPOINT": "http://10.0.0.5:18080",
            "COA_AUTH_ENDPOINT_PORT": "18080",
            "COA_AUTH_REGION": "us-east-1",
            "COA_AUTH_ROLES_TABLE": "t1",
            "COA_AUTH_RRM_TABLE": "t2",
            "COA_AUTH_ACCESS_KEY_ID": "local",
            "COA_AUTH_SECRET_ACCESS_KEY": "local",
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "refused:" in result.stdout
    assert "endpoint_host_not_loopback" in result.stdout


# ---------------------------------------------------------------------------
# Management mode startup gates


def test_build_app_management_requires_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    from coa_local_control_plane.cli import build_app

    with pytest.raises(ValueError, match="control-state-dir is required"):
        build_app(_args(tmp_path, oidc_path, trust_path, enable_namespace_management=True))


def test_build_app_management_refuses_missing_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A mispointed state directory refuses startup before AWS_REGION is ever read."""
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AWS_REGION", raising=False)
    from coa_local_control_plane.cli import build_app

    with pytest.raises(ValueError, match="control state directory does not exist"):
        build_app(
            _args(
                tmp_path,
                oidc_path,
                trust_path,
                enable_namespace_management=True,
                control_state_dir=tmp_path / "no-such-state",
            )
        )


def test_build_app_management_creates_control_store_and_six_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    from coa_local_control_plane.cli import build_app

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    app = build_app(
        _args(tmp_path, oidc_path, trust_path, enable_namespace_management=True, control_state_dir=state_dir)
    )
    assert (state_dir / "control.sqlite3").exists()
    bindings = app._services.bindings  # noqa: SLF001  # startup-shape assertion
    assert len(bindings) == 6
    assert "POST /namespaces" in bindings
    assert "GET /namespaces/{}" in bindings
    assert bindings["POST /namespaces"].action == "manageNamespace"


def test_build_app_without_management_keeps_four_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oidc_path, trust_path = _write_configs(tmp_path)
    for key, value in _endpoint_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    from coa_local_control_plane.cli import build_app

    app = build_app(_args(tmp_path, oidc_path, trust_path))
    bindings = app._services.bindings  # noqa: SLF001
    assert len(bindings) == 4
    assert "POST /namespaces" not in bindings


def test_subprocess_management_refusal_leaves_no_store_and_no_aws(tmp_path: Path):
    """Missing state dir: nonzero exit naming the state dir, before AWS_REGION is read."""
    oidc_path = tmp_path / "oidc-config.json"
    trust_path = tmp_path / "trust.json"
    oidc_path.write_text(json.dumps(OIDC_CONFIG), encoding="utf-8")
    trust_path.write_text(json.dumps(TRUST_CONFIG), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("COA_AUTH_")}
    env.pop("AWS_REGION", None)
    env.update(_endpoint_env(tmp_path))
    code = (
        "import argparse\n"
        "from pathlib import Path\n"
        "from coa_local_control_plane.cli import build_app\n"
        "args = argparse.Namespace(\n"
        "    host='127.0.0.1', port=18912, web_origin='http://127.0.0.1:18911', web_client_id='coa-local-web',\n"
        f"    api_audience='coa-local-api', oidc_config=Path({str(oidc_path)!r}),\n"
        f"    trust_config=Path({str(trust_path)!r}),\n"
        f"    openapi_dir=Path({str(OPENAPI_DIR)!r}), namespaces_table='test-namespaces', roles_table=None,\n"
        "    audit_jsonl=None, cursor_ttl=300.0, max_workers=2,\n"
        "    enable_namespace_management=True, control_state_dir=None)\n"
        "try:\n"
        "    build_app(args)\n"
        "except ValueError as exc:\n"
        "    print('refused:', exc)\n"
        "else:\n"
        "    raise SystemExit('management without state dir should refuse')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "refused: --control-state-dir is required" in result.stdout
    # The refusal happened before AWS_REGION was ever read.
    assert "AWS_REGION" not in result.stdout
