"""Validate private initialization, compatible schemas and fully internal manifests."""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev"
BOOTSTRAP = DIRECTORY / "bootstrap/initialize.py"


def test_private_configuration_is_idempotent_and_rejects_identity_changes(tmp_path):
    command = [
        sys.executable,
        DIRECTORY / "prepare_config.py",
        "--output",
        tmp_path,
        "--admin-user",
        "operator",
        "--admin-email",
        "operator@example.invalid",
    ]
    subprocess.run(command, check=True)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    subprocess.run(command, check=True)
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert (tmp_path / "infra.env").stat().st_mode & 0o777 == 0o600
    result = subprocess.run(command[:-1] + ["someone@example.invalid"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "differs" in result.stderr


@mock_aws
def test_schema_initialization_preserves_data_and_rejects_incompatible_tables(monkeypatch):
    module = runpy.run_path(str(BOOTSTRAP))
    for variable in module["table_specs"]():
        monkeypatch.setenv(variable, "fixture-" + variable.lower().replace("_", "-"))
    client = boto3.client("dynamodb", region_name="us-east-1")
    module["ensure_tables"](client)
    resource = boto3.resource("dynamodb", region_name="us-east-1")
    table = resource.Table(os.environ["ROLES_TABLE"])
    module["put_once"](table, {"PK": "GLOBAL", "SK": "ROLE#admin", "value": "original"})
    module["put_once"](table, {"PK": "GLOBAL", "SK": "ROLE#admin", "value": "changed"})
    module["ensure_tables"](client)
    assert table.get_item(Key={"PK": "GLOBAL", "SK": "ROLE#admin"})["Item"]["value"] == "original"
    assert (
        client.describe_time_to_live(TableName=os.environ["IDEMPOTENCY_TABLE"])["TimeToLiveDescription"][
            "AttributeName"
        ]
        == "ttl"
    )
    name = os.environ["SDM_CONNECTOR_CATALOGS_TABLE"]
    client.delete_table(TableName=name)
    client.create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "wrong", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "wrong", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    with pytest.raises(ValueError, match="Incompatible primary"):
        module["ensure_tables"](client)


def test_every_install_phase_uses_internal_images_and_persistent_storage(tmp_path):
    subprocess.run(
        [
            sys.executable,
            DIRECTORY / "render.py",
            "--tag",
            "b" * 40,
            "--storage-class",
            "fixture-csi",
            "--output",
            tmp_path,
        ],
        check=True,
    )
    names = set()
    for filename in ("infra.yaml", "bootstrap.yaml", "apps.yaml"):
        for obj in yaml.safe_load_all((tmp_path / filename).read_text()):
            assert obj["metadata"]["namespace"] == "yypt-dev"
            names.add(obj["metadata"]["name"])
            spec = obj.get("spec", {})
            for claim in spec.get("volumeClaimTemplates", []):
                assert claim["spec"]["storageClassName"] == "fixture-csi"
            for container in spec.get("template", {}).get("spec", {}).get("containers", []):
                assert container["image"].startswith("registry-3rd.xhszjs.com/")
                assert ":local" not in container["image"]
    assert {"coa-extenddb", "coa-seaweedfs", "coa-postgres", "coa-keycloak", "coa-infra-bootstrap"} <= names
    lock = json.loads((DIRECTORY / "infra/images.lock.json").read_text())
    assert len(lock) == 5
    assert all(item["platform"] == "linux/amd64" for item in lock)


def test_empty_configuration_inputs_fail_before_applying(tmp_path):
    fake = tmp_path / "kubectl"
    log = tmp_path / "applied"
    fake.write_text(f"#!/bin/sh\necho called >> '{log}'\nexit 0\n")
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", DIRECTORY / "install.sh"],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "COA_CONFIG_DIR": str(tmp_path / "absent"),
            "COA_OUTPUT_DIR": str(tmp_path / "render"),
            "COMMIT_ID": "a" * 40,
            "STORAGE_CLASS": "test",
            "COA_KUBECTL": str(fake),
            "COA_PYTHON": sys.executable,
        },
    )
    assert result.returncode != 0
