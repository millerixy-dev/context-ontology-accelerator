# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ACTIVE pointer is the only serving source: resolve, confirm, verify."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from coa_model_runtime.active import (
    ActiveArtifact,
    confirm_active,
    read_active,
    release_root_from_env,
    verify_deployment,
)

pytestmark = pytest.mark.unit

NS = "11111111-2222-4333-8444-555555555555"
DEPLOYMENT = "20261229T101112Z-deadbeef"
MANIFEST = b'{"release": "r1", "namespaceId": "%s"}' % NS.encode()
DIGEST = hashlib.sha256(MANIFEST).hexdigest()


@pytest.fixture()
def aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Moto-backed engine table, empty; tests seed their own ACTIVE rows."""
    import boto3
    from moto import mock_aws

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_ENDPOINT_URL_DYNAMODB", raising=False)
    monkeypatch.delenv("DYNAMODB_TABLE", raising=False)
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="ontology-engine",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield table


@pytest.fixture()
def release_root(tmp_path: Path, aws: Any) -> Path:
    """The shared root holding one committed deployment's manifest."""
    root = tmp_path / "releases"
    artifact = root / NS / DEPLOYMENT
    artifact.mkdir(parents=True)
    (artifact / "release.json").write_bytes(MANIFEST)
    aws.put_item(
        Item={
            "PK": f"NAMESPACE#{NS}",
            "SK": "ACTIVE",
            "version": 3,
            "deployment_id": DEPLOYMENT,
            "artifact_ref": f"{NS}/{DEPLOYMENT}/release.json",
            "digest": DIGEST,
        }
    )
    return root


def test_read_active_resolves_the_row_to_its_verified_artifact(release_root: Path) -> None:
    artifact = read_active(NS, release_root=release_root)
    assert isinstance(artifact, ActiveArtifact)
    assert artifact.deployment_id == DEPLOYMENT
    assert artifact.version == 3
    assert artifact.digest == DIGEST
    assert artifact.path == (release_root / NS / DEPLOYMENT / "release.json").resolve()


def test_a_missing_row_refuses_serving(release_root: Path, aws: Any) -> None:
    aws.delete_item(Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"})
    with pytest.raises(ValueError, match="no ACTIVE deployment"):
        read_active(NS, release_root=release_root)
    with pytest.raises(ValueError, match="no ACTIVE deployment"):
        confirm_active(NS, DEPLOYMENT, DIGEST, release_root=release_root)


def test_a_moved_or_tampered_pointer_refuses(release_root: Path, aws: Any) -> None:
    aws.update_item(
        Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"},
        UpdateExpression="SET artifact_ref = :r",
        ExpressionAttributeValues={":r": f"{NS}/other/release.json"},
    )
    with pytest.raises(ValueError, match="artifact ref"):
        read_active(NS, release_root=release_root)
    aws.update_item(
        Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"},
        UpdateExpression="SET artifact_ref = :r, digest = :d",
        ExpressionAttributeValues={":r": f"{NS}/{DEPLOYMENT}/release.json", ":d": "0" * 64},
    )
    with pytest.raises(ValueError, match="committed digest"):
        read_active(NS, release_root=release_root)


def test_an_unreadable_registry_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with pytest.raises(ValueError, match="unreadable"):
        read_active(NS, release_root=tmp_path)


def test_confirm_active_refuses_stale_and_redeployed_requests(release_root: Path, aws: Any) -> None:
    confirm_active(NS, DEPLOYMENT, DIGEST, release_root=release_root)
    # Same version redeployed: a new immutable directory, a new digest.
    new_id = "20261229T120000Z-cafebabe"
    new_bytes = MANIFEST.replace(b"r1", b"r2")
    (release_root / NS / new_id).mkdir()
    (release_root / NS / new_id / "release.json").write_bytes(new_bytes)
    aws.update_item(
        Key={"PK": f"NAMESPACE#{NS}", "SK": "ACTIVE"},
        UpdateExpression="SET deployment_id = :d, artifact_ref = :r, digest = :h",
        ExpressionAttributeValues={
            ":d": new_id,
            ":r": f"{NS}/{new_id}/release.json",
            ":h": hashlib.sha256(new_bytes).hexdigest(),
        },
    )
    with pytest.raises(ValueError, match="stale"):
        confirm_active(NS, DEPLOYMENT, DIGEST, release_root=release_root)
    confirm_active(NS, new_id, hashlib.sha256(new_bytes).hexdigest(), release_root=release_root)


def test_confirm_active_refuses_a_corrupted_artifact(release_root: Path) -> None:
    (release_root / NS / DEPLOYMENT / "release.json").write_bytes(MANIFEST + b" ")
    with pytest.raises(ValueError, match="no longer matches"):
        confirm_active(NS, DEPLOYMENT, DIGEST, release_root=release_root)


def test_verify_deployment_confirms_only_the_named_candidate(release_root: Path) -> None:
    digest = verify_deployment(NS, DEPLOYMENT, release_root=release_root)
    assert digest == DIGEST
    with pytest.raises(ValueError):
        verify_deployment(NS, "20261229T101112Z-missing", release_root=release_root)
    with pytest.raises(ValueError):
        verify_deployment(NS, "../escape", release_root=release_root)


def test_the_release_root_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("COA_TTL_RELEASE_ROOT", raising=False)
    with pytest.raises(ValueError, match="COA_TTL_RELEASE_ROOT"):
        release_root_from_env()
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", "relative/root")
    with pytest.raises(ValueError, match="absolute"):
        release_root_from_env()
    monkeypatch.setenv("COA_TTL_RELEASE_ROOT", str(tmp_path))
    assert release_root_from_env() == tmp_path
