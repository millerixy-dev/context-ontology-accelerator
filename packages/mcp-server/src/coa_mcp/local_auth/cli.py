# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``coa-auth`` administrative CLI for local authorization data."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import endpoint, fixtures
from .table_bootstrap import ensure_tables


def _seed_dir() -> Path:
    """Locate the built-in seed policy directory from the installed coa_authorization package."""
    import coa_authorization.policy_evaluator as evaluator

    return Path(evaluator.__file__).parent / "seed"


def _client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "dynamodb",
        region_name=os.environ["AWS_REGION"],
        endpoint_url=os.environ["AWS_ENDPOINT_URL_DYNAMODB"],
        config=Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 0}),
    )


def init(config: endpoint.EndpointConfig) -> dict[str, Any]:
    """Initialize tables, indexes, seven policies and eight grants; idempotent."""
    endpoint.install(config)
    client = _client()
    statuses = ensure_tables(client, config.roles_table, config.rrm_table)

    policy_items = fixtures.build_policy_items(_seed_dir())
    for item in policy_items:
        client.put_item(TableName=config.roles_table, Item=_serialize(item))
    for grant in fixtures.GRANTS:
        client.put_item(TableName=config.rrm_table, Item=_serialize(fixtures.build_grant_item(grant)))

    digest = hashlib.sha256(
        "\n".join(item["cedarPolicy"] for item in sorted(policy_items, key=lambda i: i["SK"])).encode("utf-8")
    ).hexdigest()
    return {
        "tables": statuses,
        "policies": len(policy_items),
        "grants": len(fixtures.GRANTS),
        "policy_digest": digest,
    }


def _serialize(item: dict[str, str]) -> dict[str, dict[str, str]]:
    """Convert plain string values to DynamoDB low-level AttributeValue maps."""
    return {key: {"S": value} for key, value in item.items()}


def build_parser() -> argparse.ArgumentParser:
    """Build the coa-auth argument parser."""
    parser = argparse.ArgumentParser(prog="coa-auth", description="Local authorization administration")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="initialize tables, policies and grants")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run the coa-auth CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    config = endpoint.from_process_env()
    if args.command == "init":
        result = init(config)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        parser.error(f"unknown command: {args.command}")


if __name__ == "__main__":
    main()
