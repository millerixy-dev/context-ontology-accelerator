# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-request namespace-state gate for ontology and local-model routes.

Every ontology and local-model request names a target namespace UUID. Before
any Cedar decision the gate strong-reads the domain's ``NS#<uuid> / METADATA``
record from the same ExtendDB endpoint, classifying exactly four outcomes:
activated, archived, an unfinished placeholder (or a status that carries no
content) and an unreadable backend. Domains without content never reveal
names, owners or keys; a failed read stops the request with 503 instead of
guessing a status.
"""

from __future__ import annotations

import uuid as uuid_module
from dataclasses import dataclass
from typing import Any

# Statuses whose domain still serves content. Reads on an archived domain
# follow the policy (default.cedar never forbids ontology reads); writes are
# forbidden there by the trusted ``namespaceStatus`` context.
CONTENT_STATUSES = frozenset({"ACTIVE", "ARCHIVED"})

METADATA_SK = "METADATA"


class NamespaceMissing(Exception):
    """The target has no readable METADATA or carries no content; answered with 404."""


class NamespaceStateError(Exception):
    """The namespace state is not readable right now; answered with 503."""


@dataclass(frozen=True)
class NamespaceState:
    """One strong-read domain state: the target UUID and its lifecycle status."""

    uuid: str
    status: str

    @property
    def context(self) -> dict[str, str]:
        """The trusted Cedar context fact computed from this state."""
        return {"namespaceStatus": self.status}


def validate_target_uuid(value: str) -> str:
    """Validate the path's namespace id as a UUID and return its canonical form."""
    try:
        return str(uuid_module.UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("namespaceId must be a UUID.") from exc


def read_namespace_state(namespaces_dao: Any, namespace_uuid: str) -> NamespaceState:
    """Strong-read ``NS#<uuid> / METADATA`` and classify the domain state.

    ``namespaces_dao`` is a ``coa_common`` style DAO whose ``get`` accepts a
    consistent-read flag. A missing record, an unusable status attribute or a
    non-content status (a provisioning placeholder, or a domain being torn
    down) raises :class:`NamespaceMissing`; any backend failure raises
    :class:`NamespaceStateError`. Nothing here guesses a status.
    """
    key = {"PK": f"NS#{namespace_uuid}", "SK": METADATA_SK}
    try:
        record = namespaces_dao.get(key, consistent_read=True)
    except Exception as exc:
        raise NamespaceStateError(f"The namespace state is not readable right now: {type(exc).__name__}") from exc
    if record is None:
        raise NamespaceMissing(f"Namespace {namespace_uuid} does not exist.")
    status = record.get("status")
    if not isinstance(status, str) or not status:
        raise NamespaceMissing(f"Namespace {namespace_uuid} has no usable status.")
    if status not in CONTENT_STATUSES:
        raise NamespaceMissing(f"Namespace {namespace_uuid} is not serving content (status {status!r}).")
    return NamespaceState(uuid=namespace_uuid, status=status)
