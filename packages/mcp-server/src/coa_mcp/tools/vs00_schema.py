# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS00-AUTH-01: temporary offline DescribeSchema fixture, removable as a unit."""

from pathlib import Path

from pydantic import UUID4, BaseModel

from ..contracts import DescribeSchemaToolResult, normalize_describe_schema, semantic_error_result, successful_result


class _Property(BaseModel):
    uri: str
    label: str
    range: str | None = None
    description: str | None = None


class _Class(BaseModel):
    uri: str
    label: str
    description: str | None = None
    parentClass: str | None = None
    properties: list[_Property] | None = None


class _Schema(BaseModel):
    namespaceId: UUID4
    ontologyVersion: str | None = None
    classes: list[_Class]


def describe_fixture(
    path: Path, namespace_id: str, limit: int, include_properties: bool, class_filter: str | None
) -> DescribeSchemaToolResult:
    """Read only the operator-selected fixture. Never forward credentials or invoke Lambda."""
    if limit < 1:
        return semantic_error_result("INVALID_REQUEST")
    try:
        schema = _Schema.model_validate_json(path.read_bytes())
    except (OSError, ValueError):
        return semantic_error_result("SERVICE_UNAVAILABLE")
    if namespace_id != str(schema.namespaceId):
        return semantic_error_result("NAMESPACE_UNAVAILABLE")

    classes = schema.classes
    if class_filter:
        if class_filter.endswith(("#", "/")):
            classes = [item for item in classes if item.uri.startswith(class_filter)]
        else:
            classes = [item for item in classes if item.uri == class_filter]
    exclude = set() if include_properties else {"properties"}
    payload = {
        "classes": [item.model_dump(exclude=exclude, exclude_none=True) for item in classes[: min(limit, 500)]],
        "ontologyVersion": schema.ontologyVersion,
    }
    return successful_result(normalize_describe_schema(payload))
