"""Verify the rendered dev-only queue and its review producer/consumer wiring."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROUTE = ROOT / "deploy/enterprise-k8s/sdm-rdflib"


def test_dev_queue_is_single_instance_and_shared_by_review_clients():
    documents = list(
        yaml.safe_load_all(
            subprocess.check_output(
                ["kubectl", "kustomize", str(ROUTE / "first-deploy/yypt-dev")],
                text=True,
            )
        )
    )
    queue = next(o for o in documents if o["kind"] == "Deployment" and o["metadata"]["name"] == "coa-sdm-sqs")
    assert queue["spec"]["replicas"] == 1
    assert queue["spec"]["strategy"]["type"] == "Recreate"
    spec = queue["spec"]["template"]["spec"]
    assert spec["imagePullSecrets"] == [{"name": "coa-registry"}]
    assert spec["containers"][0]["command"] == ["python", "-m", "sqs_endpoint"]
    assert not spec.get("volumes")
    config = next(
        o for o in documents if o["kind"] == "ConfigMap" and o["metadata"]["name"].startswith("coa-sdm-dev-sqs-")
    )
    data = config["data"]
    assert data["SQS_ENDPOINT_QUEUE_URL"] == data["REVIEW_QUEUE_URL"]
    assert data["SQS_ENDPOINT_VISIBILITY_TIMEOUT"] == "600"
    backend = next(o for o in documents if o["kind"] == "Deployment" and o["metadata"]["name"] == "coa-sdm-ttl")
    containers = {c["name"]: c for c in backend["spec"]["template"]["spec"]["containers"]}
    assert len(containers) == 8
    for name in ("api", "review-worker"):
        assert containers[name]["envFrom"][-1] == {"configMapRef": {"name": config["metadata"]["name"]}}
    policy = next(o for o in documents if o["kind"] == "NetworkPolicy")
    assert policy["spec"]["ingress"][0]["from"] == [{"podSelector": {"matchLabels": {"app": "coa-sdm-ttl"}}}]
    base = subprocess.check_output(["kubectl", "kustomize", str(ROUTE / "full")], text=True)
    assert "coa-sdm-sqs" not in base
