# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Correlatable, sanitized execution records.

One audit per execution attempt, correlatable by request id, distinguishable
by outcome — an executed read, a refusal (before or at delivery, with its
stage and controlled reason) and a fixed-plan replay. The record holds digests
only: the statement's structure digest, the model and source version digests
and the already-sanitized authorization digest. Raw questions, plaintext
business parameters, credentials and connection addresses never enter it.

Executors emit through an injected ``audit_sink``; nothing here logs by
itself.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

EXECUTED = "executed"
REFUSED = "refused"
REPLAYED = "replayed"

ENGINE_NL_TO_CYPHER = "nl_to_cypher"


@dataclass(frozen=True)
class ExecutionAudit:
    """What one execution attempt did, without anything sensitive.

    Attributes:
        request_id: The caller's correlation id; empty when none was supplied.
        outcome: ``executed``, ``refused`` or ``replayed``.
        engine: The actual engine that ran — ``nl_to_cypher``.
        model_digests: Compact model/source version digest string.
        authorization_digest: The sanitized subject/scope digest.
        statement_digest: sha256 of the statement text, truncated.
        duration_ms: Wall time from attempt start to outcome.
        row_count: Rows delivered; ``None`` when nothing was delivered.
        truncated: Whether the caller-facing cap truncated the rows.
        stage: Where a refusal or termination happened (bind/authorize/read/delivery).
        reason: The controlled refusal or termination reason.
        replay_of: The recorded request a fixed-plan replay answers to.
    """

    request_id: str
    outcome: str
    engine: str
    model_digests: str
    authorization_digest: str
    statement_digest: str
    duration_ms: int
    row_count: int | None = None
    truncated: bool | None = None
    stage: str | None = None
    reason: str | None = None
    replay_of: str | None = None

    def to_json(self) -> str:
        """Serialize the record; by construction it contains digests only."""
        return json.dumps(asdict(self), sort_keys=True)


def statement_digest(statement: str) -> str:
    """A stable digest of the statement's structure, never its parameters."""
    return hashlib.sha256(statement.encode()).hexdigest()[:16]
