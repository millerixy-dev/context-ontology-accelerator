# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unique external identity bindings on the controlled ExtendDB endpoint.

One binding row maps the verified pair ``(issuer, subject)`` to an already
registered local principal. Only trusted operators may create bindings
through the ``coa-auth oidc bind`` command; logins never write. The primary
key uses the issuer verbatim and the sort key the subject verbatim, so no
email normalization, merging or reverse-unique assumption can borrow another
account's authorization. Every read uses strong consistency and a missing
table, damaged record or read failure is reported as a dependency fault
instead of falling back to stale data or another endpoint.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError
from coa_common.dao import DynamoDBDAO

DEFAULT_BINDING_TABLE = "coa-poc-oidc-bindings"
PK_ATTR = "PK"
SK_ATTR = "SK"
CONDITIONAL_FAILURE = "ConditionalCheckFailedException"
_MISSING_TABLE = "ResourceNotFoundException"


class OidcBindingError(Exception):
    """Base error for the external identity binding store."""


class BindingValidationError(OidcBindingError):
    """The binding input is not a valid trusted issuer/subject pair."""


class BindingConflictError(OidcBindingError):
    """Another concurrent binding already mapped this identity elsewhere."""


class BindingUnavailableError(OidcBindingError):
    """The binding table or record cannot be read (dependency fault)."""


@dataclass(frozen=True)
class BindingRecord:
    """One persisted external identity binding."""

    issuer: str
    subject: str
    principal_id: str
    bound_by: str
    created_at: str

    def to_item(self) -> dict[str, str]:
        """Serialize this record into the raw table item."""
        return {
            PK_ATTR: self.issuer,
            SK_ATTR: self.subject,
            "principal_id": self.principal_id,
            "bound_by": self.bound_by,
            "createdAt": self.created_at,
        }

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> BindingRecord:
        """Parse a raw item; raise BindingUnavailableError when damaged."""
        try:
            issuer = item[PK_ATTR]
            subject = item[SK_ATTR]
            principal_id = item["principal_id"]
            for value in (issuer, subject, principal_id):
                if not isinstance(value, str) or not value:
                    raise ValueError("binding fields must be non-empty strings")
            return cls(
                issuer=issuer,
                subject=subject,
                principal_id=principal_id,
                bound_by=str(item.get("bound_by", "")),
                created_at=str(item.get("createdAt", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise BindingUnavailableError(f"damaged binding record: {exc}") from exc


def table_definition(table_name: str) -> dict[str, Any]:
    """Return the CreateTable parameters for the binding table."""
    return {
        "TableName": table_name,
        "KeySchema": [
            {"AttributeName": PK_ATTR, "KeyType": "HASH"},
            {"AttributeName": SK_ATTR, "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": PK_ATTR, "AttributeType": "S"},
            {"AttributeName": SK_ATTR, "AttributeType": "S"},
        ],
        "BillingMode": "PAY_PER_REQUEST",
    }


def ensure_binding_table(
    client: Any,
    table_name: str,
    *,
    forbidden_names: frozenset[str] = frozenset(),
    timeout_s: float = 60.0,
) -> str:
    """Create the binding table if absent and wait until ACTIVE.

    Raises ``BindingValidationError`` when *table_name* collides with an
    existing authorization table name so the binding store can never silently
    share a table with roles or grants.
    """
    if not table_name:
        raise BindingValidationError("binding_table_blank")
    if table_name in forbidden_names:
        raise BindingValidationError(f"binding_table_conflicts:{table_name}")
    try:
        client.describe_table(TableName=table_name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != _MISSING_TABLE:
            raise BindingUnavailableError(f"cannot inspect binding table: {exc}") from exc
        client.create_table(**table_definition(table_name))
    deadline = time.monotonic() + timeout_s
    while True:
        status = client.describe_table(TableName=table_name)["Table"]["TableStatus"]
        if status == "ACTIVE":
            return status
        if time.monotonic() > deadline:
            raise BindingUnavailableError(f"binding table not ready: {table_name} ({status})")
        time.sleep(0.5)


class BindingStore:
    """Strongly consistent read/write access to the binding table."""

    def __init__(self, dao: DynamoDBDAO) -> None:
        """Bind the store to one DAO instance; never share it across requests."""
        self._dao = dao

    def bind(
        self,
        *,
        issuer: str,
        subject: str,
        principal_id: str,
        bound_by: str,
    ) -> tuple[BindingRecord, bool]:
        """Create one binding; return ``(record, idempotent)``.

        The conditional write only succeeds when the identity is unbound.
        On a lost race the current row is re-read with strong consistency:
        the same target is an idempotent success, a different target is a
        conflict that leaves the existing row untouched. When the outcome
        cannot be confirmed the fault is reported instead of guessing.
        """
        if not issuer or not isinstance(issuer, str):
            raise BindingValidationError("issuer_blank")
        if not subject or not isinstance(subject, str):
            raise BindingValidationError("subject_blank")
        if not principal_id or not isinstance(principal_id, str):
            raise BindingValidationError("principal_id_blank")
        record = BindingRecord(
            issuer=issuer,
            subject=subject,
            principal_id=principal_id,
            bound_by=bound_by,
            created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        try:
            self._dao.put(
                record.to_item(),
                condition=f"attribute_not_exists({PK_ATTR})",
                auto_timestamp=False,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != CONDITIONAL_FAILURE:
                raise BindingUnavailableError(f"binding write failed: {exc}") from exc
            existing = self._read_strict(issuer, subject)
            if existing is None:
                raise BindingUnavailableError("binding conflict but no readable row") from None
            if existing.principal_id != principal_id:
                raise BindingConflictError(f"identity already bound to {existing.principal_id!r}") from None
            return existing, True
        return record, False

    def resolve(self, *, issuer: str, subject: str) -> str | None:
        """Return the bound principal id, or None when the identity is unbound.

        A missing table, damaged record or read failure raises
        ``BindingUnavailableError`` so callers can answer 503 instead of
        guessing an authorization key.
        """
        if not issuer or not isinstance(issuer, str):
            raise BindingValidationError("issuer_blank")
        if not subject or not isinstance(subject, str):
            raise BindingValidationError("subject_blank")
        existing = self._read_strict(issuer, subject)
        if existing is None:
            return None
        return existing.principal_id

    def _read_strict(self, issuer: str, subject: str) -> BindingRecord | None:
        """Strongly consistent single-item read with strict failure handling."""
        try:
            item = self._dao.get(
                {PK_ATTR: issuer, SK_ATTR: subject},
                consistent_read=True,
                raise_on_missing_table=True,
            )
        except ClientError as exc:
            raise BindingUnavailableError(f"binding read failed: {exc}") from exc
        except Exception as exc:  # DAO/network faults must never degrade to a guess
            raise BindingUnavailableError(f"binding read error: {exc}") from exc
        if item is None:
            return None
        return BindingRecord.from_item(item)
