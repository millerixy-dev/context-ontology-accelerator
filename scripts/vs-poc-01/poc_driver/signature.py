# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""存储签名正负例：只调用 ListTables，凭据与响应统一脱敏。"""

from __future__ import annotations

from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .evidence import redact


def probe(
    *,
    endpoint_url: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    connect_timeout: int = 2,
    read_timeout: int = 8,
) -> dict[str, Any]:
    """用给定凭据发一次最小签名请求，返回脱敏结果。"""
    import boto3

    client = boto3.client(
        "dynamodb",
        region_name=region,
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries={"max_attempts": 0},
        ),
    )
    try:
        client.list_tables()
        return {"outcome": "accepted", "error_type": "", "error_message": ""}
    except ClientError as exc:
        error = exc.response.get("Error", {})
        return {
            "outcome": "rejected",
            "error_type": str(error.get("Code", "ClientError")),
            "error_message": redact(str(error.get("Message", ""))),
        }
    except BotoCoreError as exc:
        return {"outcome": "error", "error_type": type(exc).__name__, "error_message": redact(str(exc))}
