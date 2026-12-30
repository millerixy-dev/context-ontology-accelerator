# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Independent scope evidence for the SQL serve trust chain (VS-SDM-08, EP8.1).

The approval projection (``approvedColumns`` in the readiness fingerprint) is
what the catalog approved for the model — not what a subject may read, and not
what the source credential can return. Before a plan is approved, this module
resolves the three independent facts the request context needs:

* the subject grant — one subject's readable columns and row-policy reference
  over one model in one namespace, from the deployment's trusted authorization
  records (:class:`SubjectScopeStore`);
* the credential scope — the columns the source-side query credential can
  actually return, with its row-policy proof and credential version, from the
  deployment's reachability declaration (:class:`CredentialScopeStore`);
* the approval projection — the readiness fingerprint the dispatch verified,
  passed in by the strategy (ActivationCoordinator).

The three sources are independent by construction: neither store may derive
its answer from another store's record, from the approval projection, from
tool parameters or from a table allowlist. The :class:`ScopeResolver` combines
them and refuses unless every rule proves; the produced
:class:`ModelScopeEvidence` is what the request context carries. The
comparison rules:

1. Evidence presence — every participant needs a subject grant AND a
   credential scope whose ``source``, version and row-policy fields are
   present; anything else refuses with ``scope-evidence-missing``.
2. Validity — both records must still be valid at resolution time
   (``validUntil`` in the future), else ``scope-evidence-expired``.
3. Row-policy equivalence — the subject's row-policy reference must equal the
   credential's row-policy proof; a mismatch cannot prove the source returns
   only the subject's rows and refuses with ``row-policy-unproven``.
4. Credential containment — the credential may not reach beyond
   ``subject grant ∩ approval``; a wider credential refuses with
   ``credential-scope-overbroad`` instead of being clamped.
5. Derived request scopes — ``authorized_columns = subject grant ∩ approval``
   (what a plan may reference) and ``credential_scope_columns = credential
   reachable`` (what the source can return); rule 4 proves
   ``credential_scope_columns ⊆ authorized_columns``, the invariant
   :class:`~sdm_connector.query_executor.TrustedQueryContext` already states.
6. Plan feasibility — every column a plan references (projection, filter,
   sort, group, join) must sit inside BOTH derived scopes; the executor
   checks this before any business read (``column-not-authorized`` /
   ``column-outside-credential-scope``).
7. Federation keeps one evidence record per model; a column name shared by
   two models authorizes nothing across models.
8. Re-verification (EP8.3) — the request pins its evidence
   (:class:`RequestScopePin`); every probe stage re-reads both providers and
   refuses on withdrawal, expiry, version drift or narrowing below what the
   plan was approved to read (``scope-evidence-drift`` /
   ``scope-evidence-narrowed``).
9. Path proofs (EP8.4) — every participant gets one
   :class:`~sdm_connector.query_executor.ModelScopeProof` per model: its
   proven columns and versions plus whether the grant permits detail rows
   (``detailRead``). The plan's execution path is classified from the parsed
   tree (aggregation/grouping/having = ``sql-computation``, everything else =
   ``detail-fetch``) and each participant's proof must allow the path before
   any business read; a grant that permits computation only never authorizes
   fetching the model's detail rows (``detail-fetch-unproven``).

Providers are re-read per request — a grant withdrawn between requests is
visible to the next one, and no authorization result is reused across
requests. Removing the stores (no ``subjectScopePath`` / ``credentialScopePath``
configured) leaves the serve startable with discovery intact, while every
target query refuses with ``scope-evidence-missing`` — the closure behavior
EP8 requires; the old logic of copying the approval projection into both
request scopes is gone and must not come back.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from sdm_connector.query_executor import ModelScopeProof, SdmExecutionRefused

logger = logging.getLogger("sdm_connector.scope_resolution")

SUBJECT_RECORD_FIELDS = ("readableColumns", "rowPolicyRef", "source", "authorizationVersion", "validUntil")
CREDENTIAL_RECORD_FIELDS = ("reachableColumns", "rowPolicyRef", "source", "credentialVersion", "validUntil")


class ScopeEvidenceUnavailable(Exception):
    """A scope provider cannot produce usable evidence for this request.

    Raised by the stores on a lookup miss or an unusable record. The resolver
    maps every such signal — and every unexpected provider failure — onto the
    controlled ``scope-evidence-missing`` refusal, so a broken evidence source
    can never widen what a request may read.
    """


@dataclass(frozen=True)
class SubjectGrant:
    """One subject's granted scope over one model, from an independent source.

    ``readable_columns`` is what the deployment's authorization records prove
    this subject may read on the model; ``row_policy_ref`` cites the row-level
    policy those records grant; ``source`` and ``authorization_version`` name
    where the proof comes from and which revision of it; ``valid_until`` is
    the epoch second after which the proof is stale. ``detail_read`` decides
    whether the subject may fetch the model's detail rows: grants recorded
    without the field keep reading detail rows (existing deployments), while
    ``detailRead: false`` restricts the subject to SQL computation over the
    model's data.
    """

    model_code: str
    readable_columns: frozenset[str]
    row_policy_ref: str
    source: str
    authorization_version: str
    valid_until: float
    detail_read: bool = True


@dataclass(frozen=True)
class CredentialScope:
    """One query credential's source-side reachable scope and row-policy proof.

    ``reachable_columns`` is what the credential can actually return from the
    source; ``row_policy_ref`` cites the row-level policy the source enforces
    for it; ``source`` and ``credential_version`` name the declaration and its
    revision; ``valid_until`` is the epoch second after which it is stale.
    """

    model_code: str
    reachable_columns: frozenset[str]
    row_policy_ref: str
    source: str
    credential_version: str
    valid_until: float


@dataclass(frozen=True)
class ModelScopeEvidence:
    """The resolved per-model scope evidence one request context carries.

    ``authorized_columns`` is the subject grant intersected with the approval
    projection — the widest set a plan for this model may reference.
    ``credential_scope_columns`` is what the source credential can return;
    the resolver proved it stays inside ``authorized_columns``.
    """

    model_code: str
    authorized_columns: frozenset[str]
    credential_scope_columns: frozenset[str]
    row_policy_ref: str
    subject_source: str
    subject_version: str
    credential_source: str
    credential_version: str
    detail_fetch_allowed: bool


@dataclass(frozen=True)
class RequestScopePin:
    """The scope facts one request was approved under (EP8.3).

    Taken once when the strategy builds the request context; every probe
    stage re-proves the pin against freshly re-read evidence. The fields pin
    the design's request-level record: subject, authorization version,
    credential reference and version, row-policy reference and the derived
    scopes the approved plan was allowed to touch.
    """

    subject: str
    namespace_id: str
    model_code: str
    credential_ref: str
    authorized_columns: frozenset[str]
    credential_scope_columns: frozenset[str]
    authorization_version: str
    credential_version: str
    row_policy_ref: str
    detail_fetch_allowed: bool


@runtime_checkable
class SubjectScopeProvider(Protocol):
    """Reads one subject's granted scope from the deployment's trusted records."""

    def subject_grant(self, subject: str, namespace_id: str, model_code: str) -> SubjectGrant:
        """One subject's readable columns and row-policy proof for one model."""
        ...


@runtime_checkable
class CredentialScopeProvider(Protocol):
    """Reads one model's source-side credential reachability and row-policy proof."""

    def credential_scope(self, namespace_id: str, model_code: str) -> CredentialScope:
        """One model's reachable columns and the row policy the credential honors."""
        ...


class ScopeResolver:
    """Resolves the per-model scope evidence one request's participants need.

    Built once by the assembly over two independent providers; every ``resolve``
    re-reads both providers for the request's models and refuses unless every
    comparison rule proves. Refusals carry zero business reads — the strategy
    resolves scopes before any executor exists.
    """

    def __init__(self, *, subject_provider: SubjectScopeProvider, credential_provider: CredentialScopeProvider) -> None:
        """Bind the two independent evidence sources."""
        self._subjects = subject_provider
        self._credentials = credential_provider

    def resolve(
        self,
        subject: str,
        namespace_id: str,
        approvals: Mapping[str, frozenset[str]],
    ) -> dict[str, ModelScopeEvidence]:
        """One evidence record per approved model; refuses before any business read.

        Raises:
            SdmExecutionRefused: evidence is missing, expired, not provably
                equivalent, or the credential reaches beyond the proven grant.
        """
        evidence: dict[str, ModelScopeEvidence] = {}
        for model_code, approved in sorted(approvals.items()):
            grant = self._subject_evidence(subject, namespace_id, model_code)
            scope = self._credential_evidence(namespace_id, model_code)
            self._check_validity(grant, "subject grant", grant.authorization_version)
            self._check_validity(scope, "credential scope", scope.credential_version)
            if grant.row_policy_ref != scope.row_policy_ref:
                raise SdmExecutionRefused(
                    "row-policy-unproven",
                    f"the subject grant and the credential scope cite different row policies for model "
                    f"{model_code!r}; the source's row semantics cannot be proven equivalent",
                )
            beyond = scope.reachable_columns - (grant.readable_columns & approved)
            if beyond:
                raise SdmExecutionRefused(
                    "credential-scope-overbroad",
                    f"the query credential reaches {sorted(beyond)} beyond the subject's proven grant "
                    f"on model {model_code!r}",
                )
            evidence[model_code] = ModelScopeEvidence(
                model_code=model_code,
                authorized_columns=grant.readable_columns & approved,
                credential_scope_columns=scope.reachable_columns,
                row_policy_ref=grant.row_policy_ref,
                subject_source=grant.source,
                subject_version=grant.authorization_version,
                credential_source=scope.source,
                credential_version=scope.credential_version,
                detail_fetch_allowed=grant.detail_read,
            )
        return evidence

    def issue_proofs(self, evidence: Mapping[str, ModelScopeEvidence]) -> dict[str, ModelScopeProof]:
        """One scope qualification per participant (EP8.4).

        The proof travels with the request context; the executor consults it
        before any remote request once the parsed statement fixes the path.
        Detail-fetch eligibility rides the participant's own grant — SQL
        computation over the model's data is the baseline a readable-column
        grant proves, fetching its detail rows is not.
        """
        return {
            code: ModelScopeProof(
                model_code=item.model_code,
                allowed_columns=item.authorized_columns & item.credential_scope_columns,
                subject_version=item.subject_version,
                credential_version=item.credential_version,
                row_policy_ref=item.row_policy_ref,
                detail_fetch_allowed=item.detail_fetch_allowed,
            )
            for code, item in evidence.items()
        }

    def verify_pins(self, pins: Mapping[str, RequestScopePin]) -> None:
        """Re-prove every pinned participant's scope evidence (EP8.3).

        Each probe stage — before the first read, between pages and before
        delivery — re-reads both providers and compares them against the pin
        taken when the request was approved. A withdrawn, expired, version
        switched or narrowed record, or a row policy that stopped matching,
        refuses; a plan approved under one pin cannot keep running under
        weaker evidence.
        """
        for model_code, pin in sorted(pins.items()):
            grant = self._subject_evidence(pin.subject, pin.namespace_id, model_code)
            scope = self._credential_evidence(pin.namespace_id, model_code)
            self._check_validity(grant, "subject grant", grant.authorization_version)
            self._check_validity(scope, "credential scope", scope.credential_version)
            if grant.authorization_version != pin.authorization_version:
                raise SdmExecutionRefused(
                    "scope-evidence-drift",
                    f"the subject grant for model {model_code!r} moved from version "
                    f"{pin.authorization_version!r} to {grant.authorization_version!r} mid-request",
                )
            if scope.credential_version != pin.credential_version:
                raise SdmExecutionRefused(
                    "scope-evidence-drift",
                    f"the credential scope for model {model_code!r} moved from version "
                    f"{pin.credential_version!r} to {scope.credential_version!r} mid-request",
                )
            if grant.row_policy_ref != pin.row_policy_ref or scope.row_policy_ref != pin.row_policy_ref:
                raise SdmExecutionRefused(
                    "row-policy-unproven",
                    f"the row policy backing model {model_code!r} no longer matches the request's pin",
                )
            outside_grant = pin.authorized_columns - grant.readable_columns
            if outside_grant:
                raise SdmExecutionRefused(
                    "scope-evidence-narrowed",
                    f"the re-read subject grant no longer covers {sorted(outside_grant)} on model {model_code!r}",
                )
            outside_credential = pin.credential_scope_columns - scope.reachable_columns
            if outside_credential:
                raise SdmExecutionRefused(
                    "scope-evidence-narrowed",
                    f"the re-read credential scope no longer returns {sorted(outside_credential)} "
                    f"on model {model_code!r}",
                )
            if pin.detail_fetch_allowed and not grant.detail_read:
                raise SdmExecutionRefused(
                    "scope-evidence-narrowed",
                    f"the re-read subject grant no longer permits detail rows on model {model_code!r}",
                )

    def _subject_evidence(self, subject: str, namespace_id: str, model_code: str) -> SubjectGrant:
        """One subject grant, or the controlled missing-evidence refusal."""
        try:
            return self._subjects.subject_grant(subject, namespace_id, model_code)
        except ScopeEvidenceUnavailable as error:
            raise SdmExecutionRefused(
                "scope-evidence-missing",
                f"no subject grant proves {subject!r} may read model {model_code!r}: {error}",
            ) from None
        except Exception as exc:  # noqa: BLE001 — any provider failure is missing evidence
            logger.warning(
                "sdm_scope_subject_provider_failed", extra={"model": model_code, "error": type(exc).__name__}
            )
            raise SdmExecutionRefused(
                "scope-evidence-missing", f"the subject grant for model {model_code!r} could not be read"
            ) from None

    def _credential_evidence(self, namespace_id: str, model_code: str) -> CredentialScope:
        """One credential scope, or the controlled missing-evidence refusal."""
        try:
            return self._credentials.credential_scope(namespace_id, model_code)
        except ScopeEvidenceUnavailable as error:
            raise SdmExecutionRefused(
                "scope-evidence-missing",
                f"no credential scope is declared for model {model_code!r}: {error}",
            ) from None
        except Exception as exc:  # noqa: BLE001 — any provider failure is missing evidence
            logger.warning(
                "sdm_scope_credential_provider_failed", extra={"model": model_code, "error": type(exc).__name__}
            )
            raise SdmExecutionRefused(
                "scope-evidence-missing", f"the credential scope for model {model_code!r} could not be read"
            ) from None

    @staticmethod
    def _check_validity(record: SubjectGrant | CredentialScope, kind: str, version: str) -> None:
        """The record must cite its source, version and policy, and still be valid."""
        if not record.source or not version or not record.row_policy_ref:
            raise SdmExecutionRefused(
                "scope-evidence-missing",
                f"the {kind} for model {record.model_code!r} carries no source, version or row-policy reference",
            )
        if record.valid_until <= time.time():
            raise SdmExecutionRefused(
                "scope-evidence-expired", f"the {kind} for model {record.model_code!r} is no longer valid"
            )


class SubjectScopeStore:
    """The file-backed subject authorization records (one trusted store per deployment).

    Re-read on every lookup: a grant edited or withdrawn between requests is
    visible to the next request without a serve restart. Unknown subjects,
    namespaces or models refuse — the store never guesses a scope from a
    column name, a table allowlist or another store's record.
    """

    def __init__(self, path: Path) -> None:
        """Validate the store file once at assembly time; lookups re-read it."""
        self._path = Path(path)
        self._load()

    def subject_grant(self, subject: str, namespace_id: str, model_code: str) -> SubjectGrant:
        """The grant for one subject over one model in one namespace."""
        records = self._load().get(namespace_id, {}).get(model_code, {}).get(subject)
        if not isinstance(records, dict):
            raise ScopeEvidenceUnavailable(f"no recorded grant for subject {subject!r} on model {model_code!r}")
        columns = records.get("readableColumns")
        valid_until = records.get("validUntil")
        if not isinstance(columns, list) or not all(isinstance(column, str) and column.strip() for column in columns):
            raise ScopeEvidenceUnavailable(f"the recorded grant for subject {subject!r} carries no readable columns")
        if not isinstance(valid_until, (int, float)) or isinstance(valid_until, bool):
            raise ScopeEvidenceUnavailable(f"the recorded grant for subject {subject!r} carries no validity")
        detail_read = records.get("detailRead", True)
        if not isinstance(detail_read, bool):
            raise ScopeEvidenceUnavailable(
                f"the recorded grant for subject {subject!r} carries a non-boolean detailRead"
            )
        return SubjectGrant(
            model_code=model_code,
            readable_columns=frozenset(columns),
            row_policy_ref=str(records.get("rowPolicyRef", "")),
            source=str(records.get("source", "")),
            authorization_version=str(records.get("authorizationVersion", "")),
            valid_until=float(valid_until),
            detail_read=detail_read,
        )

    def _load(self) -> dict[str, Any]:
        """The parsed store document; every lookup sees the current file."""
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ScopeEvidenceUnavailable(
                f"the subject scope store {self._path} is unreadable: {type(error).__name__}"
            ) from None
        except ValueError as error:
            raise ScopeEvidenceUnavailable(
                f"the subject scope store {self._path} is not valid JSON: {type(error).__name__}"
            ) from None
        if not isinstance(document, dict):
            raise ScopeEvidenceUnavailable(f"the subject scope store {self._path} is not a JSON object")
        return document


class CredentialScopeStore:
    """The file-backed source-side credential reachability declaration.

    Written by the deployment that owns the source identity; re-read on every
    lookup so a tightened declaration takes effect without a serve restart.
    """

    def __init__(self, path: Path) -> None:
        """Validate the store file once at assembly time; lookups re-read it."""
        self._path = Path(path)
        self._load()

    def credential_scope(self, namespace_id: str, model_code: str) -> CredentialScope:
        """The declared reachability and row-policy proof for one model."""
        records = self._load().get(namespace_id, {}).get(model_code)
        if not isinstance(records, dict):
            raise ScopeEvidenceUnavailable(f"no declared credential scope for model {model_code!r}")
        columns = records.get("reachableColumns")
        valid_until = records.get("validUntil")
        if not isinstance(columns, list) or not all(isinstance(column, str) and column.strip() for column in columns):
            raise ScopeEvidenceUnavailable(
                f"the declared credential scope for model {model_code!r} carries no reachable columns"
            )
        if not isinstance(valid_until, (int, float)) or isinstance(valid_until, bool):
            raise ScopeEvidenceUnavailable(
                f"the declared credential scope for model {model_code!r} carries no validity"
            )
        return CredentialScope(
            model_code=model_code,
            reachable_columns=frozenset(columns),
            row_policy_ref=str(records.get("rowPolicyRef", "")),
            source=str(records.get("source", "")),
            credential_version=str(records.get("credentialVersion", "")),
            valid_until=float(valid_until),
        )

    def _load(self) -> dict[str, Any]:
        """The parsed store document; every lookup sees the current file."""
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ScopeEvidenceUnavailable(
                f"the credential scope store {self._path} is unreadable: {type(error).__name__}"
            ) from None
        except ValueError as error:
            raise ScopeEvidenceUnavailable(
                f"the credential scope store {self._path} is not valid JSON: {type(error).__name__}"
            ) from None
        if not isinstance(document, dict):
            raise ScopeEvidenceUnavailable(f"the credential scope store {self._path} is not a JSON object")
        return document
