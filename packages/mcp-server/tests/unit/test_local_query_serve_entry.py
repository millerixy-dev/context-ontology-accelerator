# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``coa-local-query-serve`` startup wiring contract.

The real-environment acceptance (5.1) exposed a wiring defect the controlled
tests could not: the startup module handed the Serve app a bare validator
function while the app calls ``deps.validator.validate(header)``. These tests
pin the object contract the startup module must hand to the app.
"""

from __future__ import annotations

import pytest
from coa_mcp.local_auth.oidc_token import LocalOidcDependencyError, LocalOidcError
from coa_mcp.local_query_serve import _AdmittedValidator
from coa_serve.local_query_app import AdmissionUnavailable, AuthenticationRequired


class FakeValidator:
    def __init__(self, outcome: Exception | object):
        self._outcome = outcome
        self.calls: list[str] = []

    def validate(self, header: str):
        self.calls.append(header)
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


def test_validator_wrapper_exposes_the_app_contract():
    """The app calls ``deps.validator.validate(header)`` — the wiring must satisfy it."""
    token = object()
    validator = _AdmittedValidator(FakeValidator(token))
    assert validator.validate("Bearer token") is token


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (LocalOidcError("bad token"), AuthenticationRequired),
        (LocalOidcDependencyError("jwks down"), AdmissionUnavailable),
        (ValueError("unexpected"), AdmissionUnavailable),
    ],
)
def test_validator_wrapper_maps_failures_to_admission_errors(error: Exception, expected: type[Exception]):
    validator = _AdmittedValidator(FakeValidator(error))
    with pytest.raises(expected):
        validator.validate("Bearer token")
