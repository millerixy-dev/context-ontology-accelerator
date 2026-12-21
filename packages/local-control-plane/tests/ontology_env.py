# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared ExtendDB environment install for storage-backed tests.

The tests run against the round-b ExtendDB container on 127.0.0.1:18090 — the
same endpoint the 1.7 evidence validated. Callers must reset the native module
caches and the boto3 default session after installing (see the storage fixtures).
"""

from __future__ import annotations

import os

ENDPOINT = "http://127.0.0.1:18090"
REGION = "us-east-1"
TABLE = "vs-onto01-ontology"
IDEMPOTENCY_TABLE = "vs-onto01-idempotency"
# extenddb-dev 的内置示例凭据（见 scripts/vs-ontology-01/storage_env.py）。
EXAMPLE_ACCESS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
EXAMPLE_SECRET_ACCESS_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def extenddb_endpoint() -> str:
    return ENDPOINT


def install_extenddb_env(*, endpoint: str = ENDPOINT) -> None:
    """Install the controlled endpoint environment before the first native import."""
    os.environ["AWS_ENDPOINT_URL_DYNAMODB"] = endpoint
    os.environ["DYNAMODB_TABLE"] = TABLE
    os.environ["DYNAMODB_REGION"] = REGION
    os.environ["IDEMPOTENCY_TABLE"] = IDEMPOTENCY_TABLE
    os.environ["ONTOLOGY_ARTIFACTS_BUCKET"] = "vs-onto01-artifacts"
    os.environ["AWS_ACCESS_KEY_ID"] = EXAMPLE_ACCESS_KEY_ID
    os.environ["AWS_SECRET_ACCESS_KEY"] = EXAMPLE_SECRET_ACCESS_KEY
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)
