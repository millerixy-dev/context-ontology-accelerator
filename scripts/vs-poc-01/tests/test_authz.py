# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P02-P05 夹具构造与探针语义。"""

from __future__ import annotations

import pytest
from poc_driver.authz import Probe, caller
from poc_driver.config import DEFAULT_BASELINE, PRINCIPALS
from poc_driver.environment import BACKENDS, build_environment
from poc_driver.runtime import prepare


@pytest.fixture(autouse=True, scope="module")
def _prepared_runtime() -> None:
    env = build_environment(BACKENDS["B"], access_key_id="local", secret_access_key="local")
    assert prepare(DEFAULT_BASELINE, env, backend_alias="B").ok


def test_probe_records_only_explicit_discovery() -> None:
    probe = Probe()
    assert probe.calls == []
    probe.discover("11111111-1111-4111-8111-111111111111")
    assert probe.calls == ["11111111-1111-4111-8111-111111111111"]


def test_caller_uses_roles_for_groups_and_email_for_grants() -> None:
    bob = next(item for item in PRINCIPALS if item.alias == "bob")
    identity = caller(bob)
    assert identity.user_id == "bob"
    assert identity.roles == ["retail-stewards"]
    assert identity.namespaces == []

    alice = next(item for item in PRINCIPALS if item.alias == "alice")
    assert caller(alice).email == "alice@example.com"
    assert caller(alice, namespaces=["other"]).namespaces == ["other"]
