# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The SQL capability contract and its evidence ledger (VS-SDM-07, EP7.4).

Published row reads and SQL submission are recorded separately. Four call
kinds exist in the deployment landscape, and only replay evidence distinguishes
what each one proves:

* ``model-execute`` — the console executes a *saved* view definition; it does
  not execute arbitrary SQL and proves no per-model SQL permission.
* ``console-sql-trial`` — the console trial endpoint executes COUNT, GROUP BY
  and two-model JOINs over model codes, but physical passthrough there proves
  neither per-model permission nor a bound published version, and it must
  never become the default SQL submission address.
* ``published-rowset`` — the published interface reads one approved model's
  paged rows under the runtime contract; it declares no SQL surface at all.
* ``formal-sql-service`` — the only kind a business SQL submission may target;
  its endpoint and governance contract are pending verification, so it starts
  with no evidence at all.

The ledger records verified replays only, freezes them into a
:class:`SqlCapabilityContract` bound to the runtime contract's identity
(source, viewId, code, published version, contract digest), and stores the
query credential *reference* — never a value. :meth:`SqlCapabilityLedger.
require_sql_submission` is the gate the SQL pushdown slice (12) calls before
submitting business SQL: missing evidence refuses
``sql-capability-unverified`` and a version or digest that no longer matches
the recorded evidence refuses ``sql-capability-drift`` — old evidence stops
being usable the moment the contract moves.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sdm_connector.query_executor import SdmExecutionRefused
from sdm_connector.runtime_contract import ModelRuntimeContract

MODEL_EXECUTE = "model-execute"
CONSOLE_SQL_TRIAL = "console-sql-trial"
PUBLISHED_ROWSET = "published-rowset"
FORMAL_SQL_SERVICE = "formal-sql-service"
SQL_CALL_KINDS = (MODEL_EXECUTE, CONSOLE_SQL_TRIAL, PUBLISHED_ROWSET, FORMAL_SQL_SERVICE)


@dataclass(frozen=True)
class SqlCallEvidence:
    """One replayed call's desensitized evidence and its proven limits.

    ``endpoint_path`` is the path the replay addressed — never a guessed or
    default address. ``rows`` carries the replayed row count when the call
    reads rows; the observed real-world scale stays in ``limits`` as text.
    """

    kind: str
    endpoint_path: str
    scope: str
    limits: tuple[str, ...] = ()
    rows: int | None = None


@dataclass(frozen=True)
class SqlCapabilityContract:
    """The frozen capability facts one approved model's SQL surface carries.

    The identity fields come from the runtime contract the resolver froze, so
    the capability and the row reads always cite the same approval. A
    submission is only ever allowed while :attr:`sql_submittable` holds — that
    is, while formal-SQL-service evidence exists for exactly this version and
    digest.
    """

    namespace_id: str
    source_id: str
    view_id: str
    code: str
    published_version: str
    contract_digest: str
    query_credential_ref: str
    endpoint: str
    evidence: tuple[SqlCallEvidence, ...] = ()
    exclusions: tuple[str, ...] = ()

    @property
    def sql_submittable(self) -> bool:
        """Whether a formal SQL service has verified evidence for this identity."""
        return any(entry.kind == FORMAL_SQL_SERVICE for entry in self.evidence)

    def to_dict(self) -> dict[str, Any]:
        """The JSON-able contract shape; carries references only, never values."""
        return {
            "namespaceId": self.namespace_id,
            "sourceId": self.source_id,
            "viewId": self.view_id,
            "code": self.code,
            "publishedVersion": self.published_version,
            "contractDigest": self.contract_digest,
            "queryCredentialRef": self.query_credential_ref,
            "endpoint": self.endpoint,
            "sqlSubmittable": self.sql_submittable,
            "evidence": [
                {
                    "kind": entry.kind,
                    "endpointPath": entry.endpoint_path,
                    "scope": entry.scope,
                    "limits": list(entry.limits),
                    "rows": entry.rows,
                }
                for entry in self.evidence
            ],
            "exclusions": list(self.exclusions),
        }


@dataclass
class _LedgerState:
    """The mutable accumulation behind one ledger's frozen contracts."""

    evidence: list[SqlCallEvidence] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)


class SqlCapabilityLedger:
    """Record verified SQL capability for one approved model and gate submissions."""

    def __init__(
        self,
        *,
        namespace_id: str,
        source_id: str,
        view_id: str,
        code: str,
        published_version: str,
        contract_digest: str,
        query_credential_ref: str,
        endpoint: str,
    ) -> None:
        """Bind the runtime contract's identity and the trusted origin.

        The endpoint is the deployment's trusted binding origin — capability
        evidence never introduces an address of its own.
        """
        self._identity = {
            "namespace_id": namespace_id,
            "source_id": source_id,
            "view_id": view_id,
            "code": code,
            "published_version": published_version,
            "contract_digest": contract_digest,
            "query_credential_ref": query_credential_ref,
            "endpoint": endpoint.rstrip("/"),
        }
        self._state = _LedgerState()

    @classmethod
    def from_runtime_contract(
        cls, contract: ModelRuntimeContract, *, query_credential_ref: str, endpoint: str
    ) -> SqlCapabilityLedger:
        """A ledger over the resolver's frozen contract; one identity, one source."""
        return cls(
            namespace_id=contract.namespace_id,
            source_id=contract.source_id,
            view_id=contract.view_id,
            code=contract.code,
            published_version=contract.published_version,
            contract_digest=contract.contract_digest,
            query_credential_ref=query_credential_ref,
            endpoint=endpoint,
        )

    def record_replay(
        self,
        kind: str,
        *,
        endpoint_path: str,
        scope: str,
        limits: Sequence[str] = (),
        rows: int | None = None,
    ) -> SqlCallEvidence:
        """Record one verified replay of ``kind`` with its proven scope and limits.

        Raises:
            ValueError: ``kind`` is not one of the declared call kinds, or the
                path is not a usable request path. The fixture supplies the
                replay facts; a malformed record is a programming error.
        """
        if kind not in SQL_CALL_KINDS:
            raise ValueError(f"unknown SQL call kind {kind!r}; expected one of {', '.join(SQL_CALL_KINDS)}")
        if not endpoint_path.startswith("/") or "?" in endpoint_path or "#" in endpoint_path:
            raise ValueError(f"the replayed {kind} address must be a request path, got {endpoint_path!r}")
        evidence = SqlCallEvidence(
            kind=kind,
            endpoint_path=endpoint_path,
            scope=scope,
            limits=tuple(limits),
            rows=rows,
        )
        self._state.evidence.append(evidence)
        return evidence

    def record_exclusion(self, text: str) -> None:
        """Record one boundary that narrows every SQL kind for this model."""
        self._state.exclusions.append(text)

    def contract(self) -> SqlCapabilityContract:
        """The frozen contract over the evidence recorded so far."""
        return SqlCapabilityContract(
            evidence=tuple(self._state.evidence),
            exclusions=tuple(self._state.exclusions),
            **self._identity,
        )

    def require_sql_submission(self, *, published_version: str, contract_digest: str) -> SqlCapabilityContract:
        """The gate a business SQL submission must pass before any SQL read.

        The submission cites the identity it runs under; the ledger refuses a
        version or digest that no longer matches the recorded evidence (the
        old evidence stops being usable) and refuses any submission while no
        formal-SQL-service evidence exists — console trial success never
        promotes the trial address into a submission address.

        Returns:
            SqlCapabilityContract: the frozen contract the submission may cite.

        Raises:
            SdmExecutionRefused: ``sql-capability-drift`` when the cited
                identity moved, ``sql-capability-unverified`` when no formal
                evidence exists.
        """
        if (
            published_version != self._identity["published_version"]
            or contract_digest != self._identity["contract_digest"]
        ):
            raise SdmExecutionRefused(
                "sql-capability-drift",
                "the cited model version or contract digest no longer matches the recorded SQL capability "
                "evidence; rescan and re-verify before submitting SQL",
            )
        contract = self.contract()
        if not contract.sql_submittable:
            raise SdmExecutionRefused(
                "sql-capability-unverified",
                "no formal SQL service evidence is verified for this model; console and rowset "
                "capabilities never authorize a SQL submission",
            )
        return contract
