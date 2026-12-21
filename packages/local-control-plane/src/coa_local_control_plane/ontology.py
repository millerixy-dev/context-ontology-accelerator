# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local ontology request-shape validation for the six bound operations.

Local clients use the Smithy field names. The adapter only tolerates the three
aliases the existing upload service already sends (``content_type``,
``s3_key``, ``ontology_type``); an alias alongside its canonical field or an
unknown control field is a modeled 400, never silently accepted. This module
is shared by the ontology operation dispatch and its parity tests.
"""

from __future__ import annotations

from typing import Any

# Canonical Smithy field names per POST operation (design decision 2).
ONTOLOGY_BODY_FIELDS: dict[str, tuple[str, ...]] = {
    "GetOntologyUploadUrl": ("filename", "contentType", "ontologyId", "title"),
    "IngestOntologyFromS3": ("s3Key", "format", "title", "ontologyType", "clientToken"),
}

# The only tolerated aliases, from the existing upload service payloads.
FIELD_ALIASES: dict[str, str] = {
    "content_type": "contentType",
    "s3_key": "s3Key",
    "ontology_type": "ontologyType",
}


class OntologyBodyError(ValueError):
    """The request body does not match the bound operation's shape; answered with 400."""


def canonicalize_ontology_body(operation_id: str, body: Any) -> dict[str, Any]:
    """Canonicalize one ontology POST body to its Smithy field names.

    Raises :class:`OntologyBodyError` when the body is not an object, when a
    field is unknown for the operation, or when an alias and its canonical
    name are both present. Returned keys are always canonical Smithy names.
    """
    if not isinstance(body, dict):
        raise OntologyBodyError("Request body must be a JSON object.")
    allowed = ONTOLOGY_BODY_FIELDS.get(operation_id)
    if allowed is None:
        raise OntologyBodyError(f"Operation {operation_id} does not accept a request body.")
    canonical: dict[str, Any] = {}
    for key, value in body.items():
        name = FIELD_ALIASES.get(key, key)
        if name not in allowed:
            raise OntologyBodyError(f"Unknown field in request body: {key!r}.")
        if name in canonical:
            alias = next((k for k, v in FIELD_ALIASES.items() if v == name), None)
            raise OntologyBodyError(
                f"Conflicting fields for {name!r}: provide the Smithy name or the alias {alias!r}, not both."
            )
        canonical[name] = value
    return canonical
