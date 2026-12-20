# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""原生 DAO 与策略模块的构造入口；所有导入都经过 runtime 的基线核对。"""

from __future__ import annotations

import os
from typing import Any

from .runtime import native_import


def dao(table_name: str) -> Any:
    """用原生 DAO 类构造绑定本轮表的实例；端点由进程环境决定。"""
    cls = native_import("coa_common.dao").DynamoDBDAO
    return cls(table_name, region=os.environ.get("AWS_REGION", "us-east-1"))
