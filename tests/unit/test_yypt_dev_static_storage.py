"""Validate static pre-binding, storage drift rejection and offline filesystem probes."""

import copy
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev"
MODULE = runpy.run_path(str(DIRECTORY / "static_storage.py"))
PROBE = DIRECTORY / "static-storage/nfs_probe.py"


@pytest.fixture(params=[1, 2])
def plan_file(tmp_path, request):
    plan = json.loads((DIRECTORY / "static-storage/storage.example.json").read_text())
    plan["local"]["node"] = "fixture-db-worker"
    plan["version"] = request.param
    if request.param == 1:
        plan["nfs"] = {"server": "192.0.2.1", "root": "/exports/coa/yypt-dev", "mountOptions": ["hard", "proto=tcp"]}
    path = tmp_path / "storage-static.json"
    path.write_text(json.dumps(plan))
    return path


def render_static(path, output, *extra):
    return subprocess.run(
        [
            sys.executable,
            DIRECTORY / "render.py",
            "--tag",
            "b" * 40,
            "--storage-mode",
            "static",
            "--static-storage-config",
            path,
            "--output",
            output,
            *extra,
        ],
        capture_output=True,
        text=True,
    )


def test_static_storage_reserves_exactly_six_distinct_paths_and_claims(plan_file, tmp_path):
    output = tmp_path / "render"
    result = render_static(plan_file, output)
    assert result.returncode == 0, result.stderr
    pvs = list(yaml.safe_load_all((output / "storage-pvs.yaml").read_text()))
    claims = list(yaml.safe_load_all((output / "storage-claims.yaml").read_text()))
    assert len(pvs) == len(claims) == 6
    by_claim = {pv["spec"]["claimRef"]["name"]: pv for pv in pvs}
    assert set(by_claim) == {claim["metadata"]["name"] for claim in claims}
    fingerprints = {claim["metadata"]["annotations"][MODULE["PLAN_ANNOTATION"]] for claim in claims}
    assert len(fingerprints) == 1
    nfs_paths, local_paths = set(), set()
    for pv in pvs:
        spec = pv["spec"]
        assert "namespace" not in pv["metadata"]
        assert spec["storageClassName"] == ""
        assert spec["persistentVolumeReclaimPolicy"] == "Retain"
        assert spec["claimRef"]["namespace"] == "yypt-dev"
        if "nfs" in spec:
            assert spec["claimRef"]["name"].startswith("coa-sdm-ttl-")
            assert spec["mountOptions"] == ["hard", "proto=tcp"]
            nfs_paths.add(spec["nfs"]["path"])
        else:
            local_paths.add(spec["local"]["path"])
            assert spec["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"] == [
                {"key": "kubernetes.io/hostname", "operator": "In", "values": ["fixture-db-worker"]}
            ]
    version = json.loads(plan_file.read_text())["version"]
    assert len(nfs_paths) == (3 if version == 1 else 0)
    assert len(local_paths) == (3 if version == 1 else 6)
    expected_roles = {"extenddb", "seaweedfs", "postgres"}
    if version == 2:
        expected_roles |= {"ttl-releases", "ttl-revisions", "sdm-state"}
        assert all("mountOptions" not in pv["spec"] for pv in pvs)
    assert {Path(path).name for path in local_paths} == expected_roles
    seen = set()
    for phase in ("infra", "apps"):
        for obj in yaml.safe_load_all((output / f"{phase}.yaml").read_text()):
            if obj["kind"] == "PersistentVolumeClaim":
                references = [(obj["metadata"]["name"], obj)]
            else:
                references = [
                    (f"{claim['metadata']['name']}-{obj['metadata']['name']}-0", claim)
                    for claim in obj.get("spec", {}).get("volumeClaimTemplates", [])
                ]
            for name, claim in references:
                assert claim["spec"]["storageClassName"] == ""
                assert claim["spec"]["volumeName"] == by_claim[name]["metadata"]["name"]
                assert claim["metadata"]["annotations"][MODULE["PLAN_ANNOTATION"]] in fingerprints
                seen.add(name)
    assert seen == set(by_claim)


@pytest.mark.parametrize("invalid", ["placeholder-node", "shared-root", "soft", "nolock", "duplicate-version"])
def test_invalid_storage_plans_are_rejected_before_manifests_are_written(plan_file, tmp_path, invalid):
    plan = json.loads(plan_file.read_text())
    if invalid == "placeholder-node":
        plan["local"]["node"] = "REPLACE_NODE"
    elif invalid == "shared-root":
        plan["local"]["root"] = "/shared"
    else:
        plan["nfs"] = {"server": "192.0.2.1", "root": "/exports/coa/yypt-dev", "mountOptions": ["hard", "proto=tcp"]}
        if invalid in {"soft", "nolock"}:
            plan["nfs"]["mountOptions"].append(invalid)
        else:
            plan["nfs"]["mountOptions"] += ["nfsvers=3", "nfsvers=4.1"]
    plan_file.write_text(json.dumps(plan))
    output = tmp_path / "render"
    assert render_static(plan_file, output).returncode != 0
    assert not list(output.glob("*.yaml"))


@pytest.mark.parametrize("failure", ["", "pending", "wrong-pv", "wrong-plan", "wrong-class", "missing"])
def test_claim_verification_requires_all_six_matching_bound_claims(plan_file, tmp_path, failure):
    plan = MODULE["load_plan"](plan_file)
    _, expected = MODULE["storage_manifests"](plan)
    items = copy.deepcopy(list(expected.values()))
    for item in items:
        item["status"] = {"phase": "Bound"}
    if failure == "pending":
        items[0]["status"]["phase"] = "Pending"
    elif failure == "wrong-pv":
        items[0]["spec"]["volumeName"] = "another-business-volume"
    elif failure == "wrong-plan":
        items[0]["metadata"]["annotations"][MODULE["PLAN_ANNOTATION"]] = "old-plan"
    elif failure == "wrong-class":
        items[0]["spec"]["storageClassName"] = "default"
    elif failure == "missing":
        items.pop()
    response = tmp_path / "claims.json"
    response.write_text(json.dumps({"items": items}))
    fake = tmp_path / "kubectl"
    fake.write_text(f"#!/bin/sh\ncat '{response}'\n")
    fake.chmod(0o755)
    if failure:
        with pytest.raises(ValueError):
            MODULE["verify_bound_claims"](plan, str(fake))
    else:
        MODULE["verify_bound_claims"](plan, str(fake))


def test_static_install_stops_before_config_mutations_when_pvcs_are_pending(plan_file, tmp_path):
    private = tmp_path / "private"
    for name in [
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
    ]:
        path = private / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    _, claims = MODULE["storage_manifests"](MODULE["load_plan"](plan_file))
    for item in claims.values():
        item["status"] = {"phase": "Pending"}
    response = tmp_path / "claims.json"
    response.write_text(json.dumps({"items": list(claims.values())}))
    log = tmp_path / "calls"
    fake = tmp_path / "api-kubectl"
    fake.write_text(f"#!/bin/sh\necho \"$*\" >> '{log}'\nif [ \"$1\" = --namespace ]; then cat '{response}'; fi\n")
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", DIRECTORY / "install.sh"],
        env={
            **os.environ,
            "COA_CONFIG_DIR": str(private),
            "COA_OUTPUT_DIR": str(tmp_path / "render"),
            "COMMIT_ID": "b" * 40,
            "COA_STORAGE_MODE": "static",
            "COA_STATIC_STORAGE_CONFIG": str(plan_file),
            "STORAGE_CLASS": "",
            "COA_KUBECTL": str(fake),
            "COA_PYTHON": sys.executable,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "not Bound" in result.stderr
    calls = log.read_text()
    assert "get pvc" in calls
    assert not any(word in calls for word in ("storageclass", "apply", "create", "rollout"))


def test_probe_checks_atomic_io_and_interprocess_locks_without_cluster_access(tmp_path):
    subprocess.run([sys.executable, PROBE, tmp_path], check=True)
    holder = subprocess.Popen(
        [sys.executable, PROBE, tmp_path, "--mode", "hold", "--seconds", "2"], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout.readline().strip() == "LOCKS_HELD"
        subprocess.run([sys.executable, PROBE, tmp_path, "--mode", "contend"], check=True)
        blocked = subprocess.run([sys.executable, PROBE, tmp_path, "--mode", "acquire"], capture_output=True)
        assert blocked.returncode != 0
        assert holder.wait(timeout=5) == 0
        subprocess.run([sys.executable, PROBE, tmp_path, "--mode", "acquire"], check=True)
    finally:
        if holder.poll() is None:
            holder.terminate()
            holder.wait(timeout=5)
