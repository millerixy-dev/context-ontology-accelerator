# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Key-evidence validation for SDM ontology binding (VS-SDM-03).

S00017H expands a material array under one Hub ``id``: the platform-declared
Hub identifies the source record, not the material row, and the native subject
template would fall back to the first supported column without a verified
primary key — silently merging every material of a matter into one subject.
Before a composite key candidate (``id, materials_id``) may reach the catalog's
key editor, :func:`verify_keys` checks the actual result-row granularity the
candidate claims to identify. Only two evidence kinds count as a guarantee:
an attestation the SDM platform itself provides for the key, or an authorized
read of the complete, stable result. Everything else — including the mere
``platform-declared`` Hub relation — is insufficient.

The validator never falls back to a first column: every failure is collected
and reported so the candidate stays pending with its reasons, and key columns
are checked against the approved projection (a hidden column can never carry
identity, no matter what the rows look like).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

SDM_KEY_ATTESTATION = "sdm-key-attestation"
AUTHORIZED_RESULT_SCAN = "authorized-result-scan"
ACCEPTED_EVIDENCE_SOURCES = frozenset({SDM_KEY_ATTESTATION, AUTHORIZED_RESULT_SCAN})


class BindingRefused(Exception):
    """The binding stops and the candidate stays pending.

    Shared refusal contract for the evidence validator, the native key
    workflow and the candidate verification: ``details`` carries one entry per
    refused item (evidence reasons, pending relations, or the native error),
    so a steward sees every blocker in one place.
    """

    def __init__(self, reason: str, details: Sequence[str] = ()) -> None:
        """Carry the refusal reason and its per-item details."""
        self.reason = reason
        self.details = tuple(details)
        super().__init__(reason if not self.details else f"{reason}: {'; '.join(self.details)}")


@dataclass(frozen=True)
class KeyEvidence:
    """The verdict a binding workflow records for one key candidate."""

    accepted: bool
    reasons: tuple[str, ...]
    candidate_columns: tuple[str, ...]
    row_count: int
    distinct_keys: int
    hub_field: str
    model_version: str
    granularity: str
    evidence_source: str


def _cell_is_present(value: Any) -> bool:
    """A key cell identifies something only when it is non-null and not blank."""
    if value is None:
        return False
    return not (isinstance(value, str) and not value.strip())


def verify_keys(
    candidate: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    *,
    visible_columns: Collection[str],
    hub_field: str,
    model_version: str,
    granularity: str,
    evidence_source: str,
) -> KeyEvidence:
    """Verify one composite key candidate against result-row evidence.

    ``rows`` are the authorized result rows (or the SDM-attested sample) for
    the model's logical table; ``visible_columns`` is the approved, visible
    projection the candidate must live inside. Every failure is reported, not
    just the first: the workflow refuses publication until the reasons list is
    empty, and never substitutes a fallback column for a rejected candidate.
    """
    columns = tuple(dict.fromkeys(candidate))
    reasons: list[str] = []

    if evidence_source not in ACCEPTED_EVIDENCE_SOURCES:
        reasons.append(
            f"unverifiable: evidence source {evidence_source!r} is neither "
            f"{SDM_KEY_ATTESTATION} nor {AUTHORIZED_RESULT_SCAN}"
        )
    if not rows:
        reasons.append("unverifiable: no result rows were provided")
    if not columns:
        reasons.append("unverifiable: the candidate names no columns")

    for column in columns:
        if column not in visible_columns:
            reasons.append(f"hidden-key-column: {column} is not in the approved projection")

    if set(columns) == {hub_field}:
        reasons.append(
            f"hub-only: {hub_field!r} is the platform-declared Hub of the source record; "
            "the expanded material rows need a candidate beyond it"
        )

    keys: list[tuple[Any, ...]] = []
    for index, row in enumerate(rows):
        cells: list[Any] = []
        row_usable = True
        for column in columns:
            if column not in row:
                reasons.append(f"unverifiable: row {index} lacks key column {column}")
                row_usable = False
                continue
            if not _cell_is_present(row[column]):
                reasons.append(f"empty-key-value: row {index} has no usable {column}")
                row_usable = False
            cells.append(row[column])
        if row_usable:
            keys.append(tuple(cells))

    counts = Counter(keys)
    for key in sorted(keys, key=repr):
        if counts[key] > 1:
            reasons.append(f"duplicate-key: {key!r} identifies more than one row")
    reasons = list(dict.fromkeys(reasons))

    return KeyEvidence(
        accepted=not reasons,
        reasons=tuple(reasons),
        candidate_columns=columns,
        row_count=len(rows),
        distinct_keys=len(set(keys)),
        hub_field=hub_field,
        model_version=model_version,
        granularity=granularity,
        evidence_source=evidence_source,
    )
