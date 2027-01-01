"""Validate first-install targeting, credential lifetime and failure propagation offline."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = Path("deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev")
SCRIPT = ROOT / DIRECTORY / "rancher-first-deploy.sh"
INPUTS = [
    "common.env",
    "query.env",
    "scan.env",
    "infra.env",
    "s3.json",
    "dockerconfigjson",
    "oidc.json",
    "trust.json",
    "sql-serve.json",
    "llm.toml",
    "registry.json",
    "runtime-config.json",
    "engine-storage.env",
    "reader-storage.env",
    "auth.env",
    "scan-storage.env",
    "table-admin.env",
    "sql-secrets/sdm-api-keys.json",
    "scan-secrets/sdm-api-keys.json",
]


@pytest.mark.parametrize("failure", ["", "namespace", "tag", "config", "kubeconfig", "install"])
@pytest.mark.parametrize("storage_mode", ["dynamic", "static"])
def test_first_install_exports_target_kubeconfig_and_removes_it(tmp_path, failure, storage_mode):
    workspace = tmp_path / "checkout"
    assembly = workspace / DIRECTORY
    assembly.mkdir(parents=True)
    assembly.joinpath("install.sh").write_text(
        '#!/bin/bash\nset -eu\n"$COA_KUBECTL" get namespace yypt-dev\nkubectl kustomize .\n[ "$FAILURE" != install ]\n'
    )
    private = tmp_path / "private"
    for name in INPUTS:
        path = private / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    if failure == "config":
        private.joinpath("infra.env").unlink()
    if storage_mode == "static":
        private.joinpath("storage-static.json").write_text('{"version":1}')
    binary = tmp_path / "bin"
    binary.mkdir()
    log = tmp_path / "calls.jsonl"
    rancher = binary / "rancher"
    rancher.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\nargs = sys.argv[1:]\n"
        "safe = args[:-1] + ['REDACTED'] if args[0] == 'login' else args\n"
        "with open(os.environ['CALLS'], 'a') as out: out.write(json.dumps(safe) + '\\n')\n"
        "if args == ['clusters', 'kubeconfig']:\n"
        "    if os.environ['FAILURE'] == 'kubeconfig': sys.exit(1)\n"
        "    print('apiVersion: v1\\nkind: Config')\n"
    )
    kubectl = binary / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env python3\nimport json, os, stat, sys\nfrom pathlib import Path\n"
        "config = Path(os.environ['KUBECONFIG'])\n"
        "assert config.read_text().startswith('apiVersion: v1')\n"
        "assert stat.S_IMODE(config.stat().st_mode) == 0o600\n"
        "with open(os.environ['CALLS'], 'a') as out:\n"
        "    out.write(json.dumps(['kubectl', str(config), *sys.argv[1:]]) + '\\n')\n"
    )
    rancher.chmod(0o755)
    kubectl.chmod(0o755)
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", SCRIPT],
        env={
            **os.environ,
            "WORKSPACE": str(workspace),
            "rancherToken": "fixture-token",
            "COMMIT_ID": "short" if failure == "tag" else "b" * 40,
            "STORAGE_CLASS": "fixture-csi" if storage_mode == "dynamic" else "",
            "COA_STORAGE_MODE": storage_mode,
            "COA_STATIC_STORAGE_CONFIG": str(private / "storage-static.json"),
            "COA_CONFIG_DIR": str(private),
            "COA_OUTPUT_DIR": str(output),
            "RANCHER_BIN": str(rancher),
            "COA_KUBECTL": str(kubectl),
            "COA_PYTHON": sys.executable,
            "rancherUrl": "https://fixture.invalid/v3",
            "rancherContext": "fixture:project",
            "rancherNamespace": "other" if failure == "namespace" else "yypt-dev",
            "CALLS": str(log),
            "FAILURE": failure,
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    assert "fixture-token" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    if failure in {"namespace", "tag", "config"}:
        assert not calls
    else:
        assert calls[:3] == [
            ["login", "https://fixture.invalid/v3", "--token", "REDACTED"],
            ["context", "switch", "fixture:project"],
            ["clusters", "kubeconfig"],
        ]
        if failure != "kubeconfig":
            assert calls[3][2:] == ["get", "namespace", "yypt-dev"]
            assert calls[4][2:] == ["kustomize", "."]
            assert calls[3][1] == calls[4][1]
            assert not Path(calls[3][1]).exists()
    assert not list(output.glob("kubeconfig.*"))
