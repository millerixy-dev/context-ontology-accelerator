"""Exercise first-install inputs after the enterprise K8s route migration."""

import contextlib
import io
import json
import runpy
import stat
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREPARE = ROOT / "deploy/enterprise-k8s/neo4j-fuseki/standalone/prepare.py"


def test_private_install_inputs_include_real_fixtures_and_are_never_overwritten():
    module = runpy.run_path(str(PREPARE))
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "inputs.json"
        with patch("sys.argv", [str(PREPARE), str(output)]), contextlib.redirect_stdout(io.StringIO()):
            module["main"]()
            data = output.read_bytes()
            resources = json.loads(data)["items"]
            by_name = {item["metadata"]["name"]: item for item in resources}
            assert "model.ttl" in by_name["coa-fuseki-datasets"]["data"]
            assert "online.ttl" in by_name["coa-fuseki-datasets"]["data"]
            assert by_name["coa-jdbc-schema"]["data"]
            assert stat.S_IMODE(output.stat().st_mode) == 0o600
            with pytest.raises(FileExistsError):
                module["main"]()
            assert output.read_bytes() == data


def test_install_inputs_cannot_be_written_inside_the_checkout():
    module = runpy.run_path(str(PREPARE))
    destination = ROOT / "enterprise-k8s-private-inputs-test.json"
    with (
        patch("sys.argv", [str(PREPARE), str(destination)]),
        contextlib.redirect_stderr(io.StringIO()),
        pytest.raises(SystemExit) as error,
    ):
        module["main"]()
    assert error.value.code == 2


@pytest.mark.parametrize("table_status", ["ACTIVE", "CREATING"])
def test_release_engine_readiness_checks_storage_before_first_activation(monkeypatch, tmp_path, table_status):
    probe = ROOT / "deploy/enterprise-k8s/sdm-rdflib/overlay/readiness.py"
    monkeypatch.setattr("sys.argv", [str(probe), "engine"])
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(tmp_path))
    monkeypatch.setenv("INDUCE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("DYNAMODB_TABLE", "control")
    with patch("urllib.request.build_opener") as opener, patch("boto3.client") as client:
        opener.return_value.open.return_value.__enter__.return_value.status = 200
        client.return_value.describe_table.return_value = {"Table": {"TableStatus": table_status}}
        if table_status == "ACTIVE":
            runpy.run_path(str(probe))
        else:
            with pytest.raises(SystemExit, match="control table is not active"):
                runpy.run_path(str(probe))
    assert client.call_args.args == ("dynamodb",)
    client.return_value.describe_table.assert_called_once_with(TableName="control")
    assert not list(tmp_path.iterdir())


def test_full_sdm_overlay_preserves_release_mounts_and_bootstrap_access():
    import shutil
    import subprocess

    import yaml

    kubectl = shutil.which("kubectl")
    if kubectl is None:
        pytest.skip("kubectl is required to render the enterprise overlay")
    overlay = ROOT / "deploy/enterprise-k8s/sdm-rdflib/full"
    rendered = subprocess.check_output([kubectl, "kustomize", str(overlay)], text=True)
    objects = {obj["metadata"]["name"]: obj for obj in yaml.safe_load_all(rendered) if obj["kind"] != "Service"}
    containers = objects["coa-sdm-ttl"]["spec"]["template"]["spec"]["containers"]
    roles = {container["name"]: container for container in containers}
    assert objects["coa-sdm-ttl"]["spec"]["template"]["spec"]["nodeSelector"]["kubernetes.io/arch"] == "amd64"
    assert len(containers) == 8
    engine_roles = {"engine", "api", "sdm-worker", "review-worker"}
    assert all(roles[name]["image"] == "coa-sdm-backend:local" for name in engine_roles)
    assert all(roles[name]["image"] == "coa-sdm-backend:local" for name in ("sql", "mcp"))
    assert objects["coa-sdm-web"]["spec"]["template"]["spec"]["containers"][0]["image"] == "coa-sdm-web:local"
    assert roles["api"]["command"] == ["python", "-m", "unified_api"]
    assert "--allowed-client" in roles["sql"]["args"]
    assert roles["sql"]["command"][-1].endswith("/wait-for-scan.py")
    for role, read_only in (("engine", True), ("sql", True), ("sdm-worker", False)):
        mount = next(mount for mount in roles[role]["volumeMounts"] if mount["name"] == "sdm-state")
        assert mount.get("readOnly", False) is read_only
    api = next(
        obj
        for obj in yaml.safe_load_all(rendered)
        if obj["kind"] == "Service" and obj["metadata"]["name"] == "coa-sdm-api"
    )
    assert api["spec"]["publishNotReadyAddresses"] is True
    assert "opensearch" not in rendered.lower()
    assert "pgvector" not in rendered.lower()


def test_scan_table_bootstrap_is_idempotent(monkeypatch):
    import boto3
    from moto import mock_aws

    prepare = ROOT / "deploy/enterprise-k8s/sdm-rdflib/scan-tables/prepare_scan_tables.py"
    for name, value in {
        "SDM_SCAN_JOBS_TABLE": "test-sdm-jobs",
        "SOURCE_SCAN_JOBS_TABLE": "test-generic-jobs",
        "SDM_CONNECTOR_CATALOGS_TABLE": "test-sdm-catalogs",
        "AWS_ENDPOINT_URL_DYNAMODB": "http://fixture.invalid",
        "AWS_REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        client = boto3.client(
            "dynamodb", region_name="us-east-1", endpoint_url="https://dynamodb.us-east-1.amazonaws.com"
        )
        with patch("boto3.client", return_value=client):
            runpy.run_path(str(prepare))
            runpy.run_path(str(prepare))
        assert set(client.list_tables()["TableNames"]) == {"test-sdm-jobs", "test-sdm-catalogs"}
