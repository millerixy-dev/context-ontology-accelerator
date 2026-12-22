# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Grant administration: validate keys and fields, write idempotently, revoke by exact key.

All records are validated with the native ``ResourceRoleMapping`` model before
any write. Invalid records produce zero writes. The ``default`` policy is not
assignable. Revocation deletes one exact primary key and leaves other sources
and other principals untouched.
"""

from __future__ import annotations

from typing import Any

from coa_common.authnz_types import NON_ASSIGNABLE_ROLE_IDS, ResourceRoleMapping
from coa_common.principal_keys import sanitize_principal_key

from .fixtures import ASSIGNABLE_ROLES, DISCOVERY_ROLE, GrantSpec, build_grant_item, discovery_role_enabled

RESOURCE_TYPES = frozenset({"Namespace", "Platform"})
PRINCIPAL_TYPES = frozenset({"User", "Group"})


def validate_grant_spec(
    spec: GrantSpec,
    *,
    registered_domains: frozenset[str] = frozenset(),
) -> list[str]:
    """Validate a grant against native rules; return error list (empty when valid)."""
    errors: list[str] = []
    if spec.principal_type not in PRINCIPAL_TYPES:
        errors.append("invalid_principal_type")
    if spec.resource_type not in RESOURCE_TYPES:
        errors.append("invalid_resource_type")
    if spec.role == DISCOVERY_ROLE:
        if not discovery_role_enabled() or spec.resource_type != "Namespace":
            errors.append("invalid_role")
    elif spec.role in NON_ASSIGNABLE_ROLE_IDS or spec.role not in ASSIGNABLE_ROLES:
        errors.append("invalid_role")
    if not spec.principal_id or not spec.principal_id.strip():
        errors.append("missing_principal_id")
    if spec.resource_type == "Platform":
        if spec.resource_id != "GLOBAL":
            errors.append("invalid_platform_resource")
    elif spec.resource_id not in registered_domains:
        errors.append("unregistered_domain")
    if errors:
        return errors
    item = build_grant_item(spec)
    try:
        ResourceRoleMapping.model_validate(item)
    except Exception as exc:
        errors.append(f"model_invalid:{type(exc).__name__}")
    return errors


def _serialize(item: dict[str, str]) -> dict[str, dict[str, str]]:
    return {key: {"S": value} for key, value in item.items()}


def _deserialize(item: dict[str, Any]) -> dict[str, Any]:
    """Convert a low-level AttributeValue map to plain values."""
    result: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, dict) and "S" in value:
            result[key] = value["S"]
        else:
            result[key] = value
    return result


class GrantAdmin:
    """Grant read/write administration over one DynamoDB-compatible client."""

    def __init__(self, client: Any, table: str, *, registered_domains: frozenset[str] = frozenset()) -> None:
        """Bind the admin to a DynamoDB-compatible client and grant table."""
        self._client = client
        self._table = table
        self._domains = registered_domains

    def grant(self, spec: GrantSpec) -> dict[str, str]:
        """Write one validated grant; repeated writes are idempotent (same key)."""
        errors = validate_grant_spec(spec, registered_domains=self._domains)
        if errors:
            raise ValueError("invalid grant: " + ", ".join(errors))
        item = build_grant_item(spec)
        self._client.put_item(TableName=self._table, Item=_serialize(item))
        return {"PK": item["PK"], "SK": item["SK"]}

    def grants(self, principal_key: str) -> list[dict[str, Any]]:
        """List all grants under one principal key, using the PrincipalIndex, all pages."""
        items: list[dict[str, Any]] = []
        start_key: dict[str, Any] | None = None
        while True:
            params: dict[str, Any] = {
                "TableName": self._table,
                "IndexName": "PrincipalIndex",
                "KeyConditionExpression": "#pk = :pk",
                "ExpressionAttributeNames": {"#pk": "principalKey"},
                "ExpressionAttributeValues": {":pk": {"S": principal_key}},
            }
            if start_key:
                params["ExclusiveStartKey"] = start_key
            response = self._client.query(**params)
            items.extend(_deserialize(raw) for raw in response.get("Items", []))
            start_key = response.get("LastEvaluatedKey")
            if not start_key:
                return items

    def revoke(
        self, *, principal_type: str, principal_id: str, role: str, resource_type: str, resource_id: str
    ) -> bool:
        """Delete one exact grant by primary key; returns True if an item was removed."""
        encoded = sanitize_principal_key(principal_id)
        resource_part = f"{resource_type}::{resource_id}"
        key = {
            "PK": {"S": f"{resource_part}#{principal_type}::{encoded}"},
            "SK": {"S": f"ROLE#{role}"},
        }
        response = self._client.delete_item(
            TableName=self._table,
            Key=key,
            ConditionExpression="attribute_exists(PK)",
            ReturnValues="ALL_OLD",
        )
        return "Attributes" in response


def principal_key_for(principal_type: str, principal_id: str) -> str:
    """Build the PrincipalIndex key for a principal id."""
    return f"{principal_type}::{sanitize_principal_key(principal_id)}"
