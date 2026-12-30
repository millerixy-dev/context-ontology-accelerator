# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the local Secrets Manager compat endpoint (vs-jdbc-source-local 2.1).

The endpoint must answer the EXACT wire ops the native credential path emits
(boto3 secretsmanager JSON protocol + STS query protocol), because the native
code runs unchanged against it. So these tests drive real ``boto3`` clients
against an ephemeral loopback server instead of poking the handler directly:
a response botocore cannot parse fails here, not in a browser flow.

Pinned behaviors: file parsing/validation (including the mode-600 guard), the
missing-credential path answering ResourceNotFoundException as HTTP 400 (a
DEFINITE binding refusal — task 2.3's 400-not-503 requirement), tag filtering on
ListSecrets, and the log-redaction filter.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import threading
from pathlib import Path
from types import ModuleType

import boto3
import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "secrets_endpoint.py"

if not _SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vs_onto_secrets_endpoint", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mod = _load()

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
PC_APP_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01"
OTHER_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/other-db-AbCdEf"
OTHER_PW = "other-demo-password-not-a-real-secret"
ENTRIES = [
    {
        "arn": PC_APP_ARN,
        "username": "pc_app",
        "password": "pg-demo-password-not-a-real-secret",
        "tags": {"coa:namespace": NS_A},
    },
    {"arn": OTHER_ARN, "username": "other_user", "password": OTHER_PW, "tags": {"coa:namespace": NS_B}},
]


def _write_credentials(tmp_path: Path, entries: list[dict], mode: int = 0o600) -> Path:
    file = tmp_path / "jdbc-credentials.json"
    file.write_text(json.dumps({"version": 1, "secrets": entries}), encoding="utf-8")
    file.chmod(mode)
    return file


@pytest.fixture()
def server(tmp_path: Path):
    """Real ThreadingHTTPServer on an ephemeral loopback port, real boto3 clients."""
    store = _mod.SecretStore.load(_write_credentials(tmp_path, ENTRIES))
    httpd = _mod.ThreadingHTTPServer(("127.0.0.1", 0), _mod.Handler)
    httpd.daemon_threads = True
    httpd.store = store
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture()
def sm_client(server):
    return boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        endpoint_url=server,
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


def test_get_secret_value_roundtrip(sm_client) -> None:
    resp = sm_client.get_secret_value(SecretId=PC_APP_ARN)
    assert resp["ARN"] == PC_APP_ARN
    assert resp["Name"] == "vsjdbc/pc-insurance-pcapp-L0cal01"
    assert resp["VersionStages"] == ["AWSCURRENT"]
    secret = json.loads(resp["SecretString"])
    assert secret["username"] == "pc_app"
    assert secret["password"] == "pg-demo-password-not-a-real-secret"


def test_get_secret_value_accepts_bare_name(sm_client) -> None:
    resp = sm_client.get_secret_value(SecretId="vsjdbc/other-db-AbCdEf")
    assert resp["ARN"] == OTHER_ARN


def test_missing_secret_is_resource_not_found_http_400(sm_client) -> None:
    # Task 2.3 semantics: a DEFINITE refusal must arrive as a 4xx, not a 5xx,
    # so the native binding check marks it non-retryable (registration 400s).
    with pytest.raises(ClientError) as excinfo:
        sm_client.get_secret_value(SecretId="arn:aws:secretsmanager:us-east-1:000000000000:secret:missing")
    assert excinfo.value.response["Error"]["Code"] == "ResourceNotFoundException"
    assert excinfo.value.response["ResponseMetadata"]["HTTPStatusCode"] == 400


def test_describe_secret_returns_tags_and_never_the_secret(sm_client) -> None:
    resp = sm_client.describe_secret(SecretId=PC_APP_ARN)
    assert {"Key": "coa:namespace", "Value": NS_A} in resp["Tags"]
    assert resp["Name"] == "vsjdbc/pc-insurance-pcapp-L0cal01"
    assert "SecretString" not in resp and "SecretBinary" not in resp


def test_list_secrets_tag_filters(sm_client) -> None:
    unfiltered = sm_client.list_secrets()["SecretList"]
    assert {s["ARN"] for s in unfiltered} == {PC_APP_ARN, OTHER_ARN}
    by_key = sm_client.list_secrets(Filters=[{"Key": "tag-key", "Values": ["coa:namespace"]}])["SecretList"]
    assert {s["ARN"] for s in by_key} == {PC_APP_ARN, OTHER_ARN}
    by_value = sm_client.list_secrets(Filters=[{"Key": "tag-value", "Values": [NS_B]}])["SecretList"]
    assert [s["ARN"] for s in by_value] == [OTHER_ARN]
    narrow = sm_client.list_secrets(Filters=[{"Key": "tag-key", "Values": ["coa:namespace"]}], MaxResults=1)[
        "SecretList"
    ]
    assert len(narrow) == 1


def test_sts_get_caller_identity_reports_fixed_account(server) -> None:
    sts = boto3.client(
        "sts",
        region_name="us-east-1",
        endpoint_url=server,
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    identity = sts.get_caller_identity()
    assert identity["Account"] == "000000000000"
    assert identity["Arn"].startswith("arn:aws:iam::000000000000:user/")


def test_load_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _mod.SecretStore.load(tmp_path / "absent.json")


def test_load_rejects_bad_json(tmp_path: Path) -> None:
    file = tmp_path / "bad.json"
    file.write_text("{not json", encoding="utf-8")
    file.chmod(0o600)
    with pytest.raises(ValueError):
        _mod.load_credential_file(file)


def test_load_rejects_duplicate_arn(tmp_path: Path) -> None:
    file = _write_credentials(tmp_path, [ENTRIES[0], dict(ENTRIES[0])])
    with pytest.raises(ValueError, match="duplicate"):
        _mod.load_credential_file(file)


def test_load_rejects_non_string_password(tmp_path: Path) -> None:
    entry = {**ENTRIES[0], "password": 12345}
    file = _write_credentials(tmp_path, [entry])
    with pytest.raises(ValueError, match="non-string password"):
        _mod.load_credential_file(file)


def test_load_rejects_missing_version_or_empty_secrets(tmp_path: Path) -> None:
    for doc in ({"secrets": ENTRIES}, {"version": 2, "secrets": ENTRIES}, {"version": 1, "secrets": []}):
        file = tmp_path / f"doc-{len(doc)}-{doc.get('version')}.json"
        file.write_text(json.dumps(doc), encoding="utf-8")
        file.chmod(0o600)
        with pytest.raises(ValueError):
            _mod.load_credential_file(file)


def test_load_rejects_widely_readable_file(tmp_path: Path) -> None:
    file = _write_credentials(tmp_path, ENTRIES, mode=0o644)
    with pytest.raises(PermissionError, match="group/other"):
        _mod.load_credential_file(file)


def test_log_redaction_filter_scrubs_passwords() -> None:
    record = logging.LogRecord(
        "secrets_endpoint",
        logging.INFO,
        "x.py",
        1,
        "GetSecretValue leaked %s",
        ("pg-demo-password-not-a-real-secret",),
        None,
    )
    filt = _mod.CredentialRedactingFilter(_mod.SecretStore(ENTRIES).passwords())
    assert filt.filter(record) is True
    assert "pg-demo-password-not-a-real-secret" not in record.getMessage()
    assert "***" in record.getMessage()


def test_redaction_ignores_short_values() -> None:
    record = logging.LogRecord("secrets_endpoint", logging.INFO, "x.py", 1, "pw=ab", (), None)
    filt = _mod.CredentialRedactingFilter(["ab"])
    assert filt.filter(record) is True
    assert record.getMessage() == "pw=ab"  # a 2-char "password" would scrub half the log
