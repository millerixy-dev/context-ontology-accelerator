# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""端点与凭据环境：在导入 boto3/原生模块之前构造并校验。

凭据只从调用进程的 VS_POC_* 变量读取，映射到 AWS_* 后交给 SDK；任何返回值
与日志都不含凭据值。代理和宿主凭据文件被显式移除，防止 SDK 绕开本轮端点。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

from .config import AWS_REGION, ROLES_TABLE, RRM_TABLE

PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
CREDENTIAL_FILE_VARS = (
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_PROFILE",
)
ALLOWED_HOSTS = frozenset({"127.0.0.1", "::1"})


@dataclass(frozen=True)
class BackendEndpoint:
    """当轮唯一允许的端点配置。"""

    alias: str
    url: str
    port: int
    credential_source: str


EXTENDDB = BackendEndpoint("A", "http://127.0.0.1:18080", 18080, "extenddb-dev")
DYNAMODB_LOCAL = BackendEndpoint("B", "http://127.0.0.1:8000", 8000, "dynamodb-local")
BACKENDS: dict[str, BackendEndpoint] = {"A": EXTENDDB, "B": DYNAMODB_LOCAL}


def build_environment(
    endpoint: BackendEndpoint,
    *,
    access_key_id: str,
    secret_access_key: str,
    region: str = AWS_REGION,
    roles_table: str = ROLES_TABLE,
    rrm_table: str = RRM_TABLE,
) -> dict[str, str]:
    """生成 SDK 环境；仅设置本轮端点并关闭元数据与代理。"""
    env = {
        "AWS_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "ROLES_TABLE_NAME": roles_table,
        "RRM_TABLE_NAME": rrm_table,
        "AWS_ENDPOINT_URL_DYNAMODB": endpoint.url,
        "AWS_ACCESS_KEY_ID": access_key_id,
        "AWS_SECRET_ACCESS_KEY": secret_access_key,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_METADATA_SERVICE_TIMEOUT": "1",
        "AWS_METADATA_SERVICE_NUM_ATTEMPTS": "1",
        "NO_PROXY": "*",
        "no_proxy": "*",
    }
    for name in (*PROXY_VARS, *CREDENTIAL_FILE_VARS):
        env[name] = ""
    return env


def validate_environment(env: dict[str, str], endpoint: BackendEndpoint) -> list[str]:
    """返回配置错误列表；不接触网络，不输出凭据值。"""
    errors: list[str] = []
    for name in (
        "AWS_REGION",
        "ROLES_TABLE_NAME",
        "RRM_TABLE_NAME",
        "AWS_ENDPOINT_URL_DYNAMODB",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    ):
        if not env.get(name):
            errors.append(f"missing:{name}")

    if env.get("ROLES_TABLE_NAME") and env["ROLES_TABLE_NAME"] == env.get("RRM_TABLE_NAME"):
        errors.append("table_names_not_distinct")

    actual = env.get("AWS_ENDPOINT_URL_DYNAMODB", "")
    parsed = urlparse(actual)
    if parsed.scheme != "http":
        errors.append("endpoint_scheme_not_http")
    if parsed.hostname not in ALLOWED_HOSTS:
        errors.append("endpoint_host_not_loopback")
    if parsed.port != endpoint.port:
        errors.append("endpoint_port_mismatch")
    if parsed.path not in ("", "/"):
        errors.append("endpoint_path_not_allowed")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        errors.append("endpoint_contains_extra_components")

    if endpoint.credential_source == "extenddb-dev":
        access_key = env.get("AWS_ACCESS_KEY_ID", "")
        if access_key and not access_key.startswith("AKIA"):
            errors.append("access_key_prefix_invalid")
    if (env.get("AWS_EC2_METADATA_DISABLED") or "").lower() != "true":
        errors.append("metadata_not_disabled")
    for name in PROXY_VARS:
        if env.get(name):
            errors.append(f"proxy_set:{name}")
    for name in CREDENTIAL_FILE_VARS:
        if env.get(name):
            errors.append(f"credential_file_set:{name}")
    return errors


def install_environment(env: dict[str, str]) -> None:
    """把已校验的环境写入当前进程；必须在任何原生模块导入前调用。"""
    for name, value in env.items():
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)


def from_process_env(endpoint: BackendEndpoint) -> dict[str, str]:
    """从 VS_POC_* 读取本轮凭据并构造 SDK 环境。"""
    missing = [name for name in ("VS_POC_ACCESS_KEY_ID", "VS_POC_SECRET_ACCESS_KEY") if not os.environ.get(name)]
    if missing:
        raise ValueError("缺少凭据环境变量: " + ", ".join(missing))
    return build_environment(
        endpoint,
        access_key_id=os.environ["VS_POC_ACCESS_KEY_ID"],
        secret_access_key=os.environ["VS_POC_SECRET_ACCESS_KEY"],
    )
