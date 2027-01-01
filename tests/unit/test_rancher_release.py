"""Exercise release orchestration without accessing Rancher or Kubernetes."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/enterprise-k8s/sdm-rdflib/deploy-rancher.sh"


@pytest.mark.parametrize("failure", ["", "missing-web", "backend-rollout", "invalid-tag"])
def test_release_updates_exact_containers_and_stops_on_failure(tmp_path, failure):
    log = tmp_path / "calls.jsonl"
    rancher = tmp_path / "rancher"
    rancher.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['CALLS'], 'a') as out: out.write(json.dumps(args) + '\\n')\n"
        "failure = os.environ['FAILURE']\n"
        "if 'jsonpath={.spec.template.spec.containers[*].name}' in args:\n"
        "    if 'deployment/coa-sdm-ttl' in args: print('api sdm-worker review-worker engine mcp sql auth-db oidc')\n"
        "    elif failure != 'missing-web': print('web')\n"
        "if 'rollout' in args and 'deployment/coa-sdm-ttl' in args and failure == 'backend-rollout': sys.exit(1)\n"
    )
    rancher.chmod(0o755)
    tag = "b" * 40
    result = subprocess.run(
        ["bash", SCRIPT],
        env={
            **os.environ,
            "RANCHER_BIN": str(rancher),
            "rancherToken": "fixture-token",
            "rancherUrl": "https://fixture.test/v3",
            "rancherContext": "fixture:project",
            "rancherNamespace": "fixture-namespace",
            "REGISTRY_NS": "szcx_yypt",
            "COA_REGISTRY": "registry-3rd.xhszjs.com",
            "COMMIT_ID": tag if failure != "invalid-tag" else "short",
            "CALLS": str(log),
            "FAILURE": failure,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == (0 if not failure else 2 if failure == "invalid-tag" else 1)
    assert "fixture-token" not in result.stderr + result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    updates = [call for call in calls if "set" in call]
    if failure in {"invalid-tag", "missing-web"}:
        assert not updates
    else:
        expected = f"registry-3rd.xhszjs.com/szcx_yypt/coa-sdm-backend:{tag}"
        assert updates[0][-6:] == [
            f"{container}={expected}" for container in ("api", "sdm-worker", "review-worker", "engine", "mcp", "sql")
        ]
        assert len(updates) == (1 if failure else 2)
        if not failure:
            assert updates[1][-1] == f"web=registry-3rd.xhszjs.com/szcx_yypt/coa-sdm-web:{tag}"
        assert all(call[1:3] == ["--namespace", "fixture-namespace"] for call in calls if call[0] == "kubectl")
        assert calls[1] == ["context", "switch", "fixture:project"]
