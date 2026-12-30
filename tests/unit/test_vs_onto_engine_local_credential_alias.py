# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for self-hosted JDBC credential reference completion (vs-jdbc-credential-alias).

Pinned behaviors: blank references resolve to the first credential bound to the
request namespace, short names map to their full ARN, full ARNs pass through
unchanged (including the negative-case credentials), unknown references and
unbound namespaces fail closed with 400-shaped errors that never leak credential
values, and read responses collapse known ARNs back to short names.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY_DIR = _REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local"
_SCRIPT = _DEPLOY_DIR / "credential_alias.py"

if not _SCRIPT.exists():
    pytest.skip(
        "deploy/macos/vs-onto-engine-local/ is absent from this checkout (public mirror)",
        allow_module_level=True,
    )

if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vs_onto_credential_alias", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mod = _load()
CredentialAliasError = _mod.CredentialAliasError
CredentialAliasResolver = _mod.CredentialAliasResolver

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
ARN_OK = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01"
ARN_BADPASS = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-badpass-L0cal01"
ARN_UNREACH = "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-unreach-L0cal01"
NAME_OK = "vsjdbc/pc-insurance-pcapp-L0cal01"

ENTRIES = [
    {"arn": ARN_OK, "username": "pc_app", "password": "first-secret", "tags": {"coa:namespace": NS_A}},
    {"arn": ARN_BADPASS, "username": "pc_app", "password": "wrong-secret", "tags": {"coa:namespace": NS_A}},
    {"arn": ARN_UNREACH, "username": "pc_app", "password": "other-secret", "tags": {"coa:namespace": NS_A}},
    {"arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/other-ns", "tags": {"coa:namespace": NS_B}},
]


@pytest.fixture
def resolver() -> Any:
    return CredentialAliasResolver(ENTRIES)


def _body(credential: str | None = "") -> str:
    config: dict = {"engine": "POSTGRESQL", "host": "127.0.0.1", "port": 15432, "databaseName": "pc_insurance"}
    if credential is not None:
        config["credentialSecretArn"] = credential
    return json.dumps({"sourceType": "DATABASE", "databaseSource": {"name": "manual", "jdbcConfiguration": config}})


def test_from_env_disabled_by_default(monkeypatch):
    monkeypatch.delenv("CREDENTIAL_ALIAS", raising=False)
    assert CredentialAliasResolver.from_env() is None
    monkeypatch.setenv("CREDENTIAL_ALIAS", "0")
    assert CredentialAliasResolver.from_env() is None


def test_from_env_requires_credentials_file(monkeypatch):
    monkeypatch.setenv("CREDENTIAL_ALIAS", "1")
    monkeypatch.delenv("JDBC_CREDENTIALS_FILE", raising=False)
    with pytest.raises(SystemExit, match="JDBC_CREDENTIALS_FILE"):
        CredentialAliasResolver.from_env()


def test_blank_resolves_first_bound_credential(resolver):
    assert resolver.resolve("", NS_A) == ARN_OK
    assert resolver.resolve("   ", NS_A) == ARN_OK
    assert resolver.resolve(None, NS_B).endswith("vsjdbc/other-ns")


def test_unbound_namespace_fails_closed(resolver):
    with pytest.raises(CredentialAliasError, match="No default credential bound") as exc:
        resolver.resolve("", "99999999-9999-4999-8999-999999999999")
    assert "secret" not in str(exc.value).lower()


def test_short_name_and_full_arn(resolver):
    assert resolver.resolve(NAME_OK, NS_A) == ARN_OK
    assert resolver.resolve(ARN_BADPASS, NS_A) == ARN_BADPASS
    assert resolver.resolve(ARN_UNREACH, NS_A) == ARN_UNREACH
    assert resolver.resolve(ARN_OK, NS_B) == ARN_OK


def test_unknown_reference_fails_closed(resolver):
    with pytest.raises(CredentialAliasError, match="Unknown credential reference: bogus/name") as exc:
        resolver.resolve("bogus/name", NS_A)
    assert "first-secret" not in str(exc.value)


def test_expand_request_blank_short_and_full(resolver):
    blank = json.loads(resolver.expand_request(_body(""), NS_A))
    assert blank["databaseSource"]["jdbcConfiguration"]["credentialSecretArn"] == ARN_OK

    missing = json.loads(resolver.expand_request(_body(None), NS_A))
    assert missing["databaseSource"]["jdbcConfiguration"]["credentialSecretArn"] == ARN_OK

    short = json.loads(resolver.expand_request(_body(NAME_OK), NS_A))
    assert short["databaseSource"]["jdbcConfiguration"]["credentialSecretArn"] == ARN_OK

    full = json.loads(resolver.expand_request(_body(ARN_BADPASS), NS_A))
    assert full["databaseSource"]["jdbcConfiguration"]["credentialSecretArn"] == ARN_BADPASS


def test_expand_request_leaves_non_jdbc_and_malformed_bodies_untouched(resolver):
    other = '{"sourceType": "GLUE", "glueSource": {}}'
    assert resolver.expand_request(other, NS_A) == other
    assert resolver.expand_request("not-json", NS_A) == "not-json"
    assert resolver.expand_request("", NS_A) == ""


def test_expand_request_unknown_reference_raises(resolver):
    with pytest.raises(CredentialAliasError, match="Unknown credential reference"):
        resolver.expand_request(_body("bogus/name"), NS_A)


def test_collapse_response(resolver):
    response = json.dumps({"databaseDetails": {"jdbcConfiguration": {"credentialSecretArn": ARN_OK}}}).encode()
    collapsed = json.loads(resolver.collapse_response(response))
    assert collapsed["databaseDetails"]["jdbcConfiguration"]["credentialSecretArn"] == NAME_OK

    unknown = b'{"databaseDetails": {"jdbcConfiguration": {"credentialSecretArn": "arn:other"}}}'
    assert resolver.collapse_response(unknown) == unknown
    assert resolver.collapse_response(b"plain text") == b"plain text"
