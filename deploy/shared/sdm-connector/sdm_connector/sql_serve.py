# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The independent SQL Serve entry for SDM Tier-2 queries (VS-SDM-05, EP5).

Subclasses the native loopback query app (:mod:`coa_serve.local_query_app`)
and reuses its whole admission pipeline — token validation, namespace
admission, the Cedar ``query`` decision, audit and the transport-level error
contract. What this module adds is the SQL-side trust chain the Cypher app
does not have:

* a payload gate for the explicit ``nl_to_sql`` shape (strategy, tier pin,
  mode, execution default and the option allow-list), refused before any
  dispatch, retrieval or engine work;
* a readiness verify against the :class:`~sdm_connector.readiness.ActivationCoordinator`
  record, so a request whose activation chain has drifted stops with zero
  business reads — and a pre-delivery recheck, so a response is serialized
  only while the record still verifies;
* the trusted ``dataSourceId`` (a caller-supplied value that differs is a
  forgery and is refused) and the trusted profile rebuild that carries the
  approved table as the SQL firewall's ``tableAllowlist``.

The Tier-2 resolution itself stays native: the registered strategy is a thin
adapter (:class:`SdmSqlStrategy`) that assembles the native
:class:`~coa_serve.tier2.nl_to_sql.strategy.NLtoSQLStrategy` per request over
the 04 request-level executor. The native shot loop swallows executor
failures into correction retries — legitimate for a cloud executor, where a
corrected statement may genuinely succeed — but an SDM execution failure must
never surface as a fabricated empty result or a "no result" 404. The adapter
therefore wraps the executor in a monitoring proxy: every ``execute()``
outcome is recorded, and when the native ``resolve()`` returns after a FAILED
final execution attempt, the adapter raises the mapped controlled ServeError
instead of delivering an unverified outcome. A later fully successful attempt
inside the same request still delivers — same budget, same snapshot, the
retry discipline the design allows. Because the native Tier-2 loop treats a
strategy exception as a strategy miss (swallowing everything but a small
terminal set and letting the orchestration answer 404), the adapter also
stashes the mapped error on a request-scoped context variable; the serve
boundary restores it ahead of the orchestration 404, so the caller always
sees the SDM failure's own controlled status (403/502), never an empty
result.

Identity never travels through the payload: the adapter reads the verified
user from the rebuilt profile, the trusted source from the injected options,
and the request's column scopes from independent scope evidence (EP8.1) — the
subject grant, the source credential scope and the approval projection of the
readiness record the dispatch verified moments before, resolved per request
by :class:`~sdm_connector.scope_resolution.ScopeResolver`. Per-request state
crosses the orchestrator/tier boundary (which passes only query, namespace
and a shared context) through a context variable set by the app itself — the
native machinery is untouched, and closing this entry restores the Cypher
baseline.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import os
import signal
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from coa_common.constants import StructuredBackend
from coa_mcp.local_auth.http_identity import build_http_identity
from coa_mcp.local_auth.runtime import build_service
from coa_mcp.local_http.guard import is_loopback_host
from coa_mcp.local_query_serve import (
    DEFAULT_ALLOWED_CLIENT,
    DEFAULT_MAX_WORKERS,
    DEFAULT_QUERY_BUDGET_S,
    DEFAULT_REQUEST_TIMEOUT_S,
    JsonlAuditSink,
    _AdmittedIdentityProvider,
    _AdmittedValidator,
)
from coa_model_runtime.active import verify_deployment
from coa_serve.clients.base import SQLWriterClient
from coa_serve.deadline import Deadline
from coa_serve.exceptions import AccessDeniedError, DataSourceUnavailableError, ServeError
from coa_serve.local_query_app import (
    _ENTRY_WAIT_SLACK_S,
    _STAGE_DISPATCH,
    _STAGE_PAYLOAD,
    LocalQueryServeApp,
    LocalQueryServeDeps,
    _DispatchError,
    _validation_body,
    loopback_allowed_hosts,
)
from coa_serve.local_serve import DeferredDependency
from coa_serve.models import InvokeRequest
from coa_serve.orchestrator import Orchestrator
from coa_serve.tier2.nl_to_sql.sql_generator import SQLGenerator
from coa_serve.tier2.nl_to_sql.strategy import NLtoSQLStrategy
from coa_serve.tier2.sql_firewall import SQLFirewall
from coa_serve.tier2.strategy import StrategyOption, StructuredQueryTier
from pydantic import ValidationError as PydanticValidationError

from .api_client import SdmApiClient
from .binding_manifest import BindingManifest
from .credentials import SdmCredentialResolver
from .federation import FederatedParticipant, FederatedPlanPolicy, ParticipantResolver
from .query_credentials import (
    AUTH_MODES,
    BEARER_AUTH_MODE,
    select_query_credential_provider,
)
from .query_executor import (
    RequestBudget,
    SdmExecutionFailed,
    SdmExecutionRefused,
    SdmQueryExecutor,
    SingleModelPolicy,
    TrustedQueryContext,
)
from .readiness import (
    ActivationCoordinator,
    ReadinessRecordStore,
    ReadinessUnavailable,
    resolve_source_binding,
)
from .registry import ConnectorBinding, ConnectorRegistry
from .release_evidence import ReleaseEvidenceGate, ReleaseEvidenceStore, ReleaseEvidenceUnavailable
from .runtime_contract import RuntimeContractResolver
from .scope_resolution import (
    CredentialScopeStore,
    ModelScopeEvidence,
    RequestScopePin,
    ScopeResolver,
    SubjectScopeStore,
)
from .service_token import ServiceTokenProvider
from .sql_pushdown import SDM_BACKEND_NAME, SdmPushdownEngine, SdmSqlClient
from .ttl_context import ActiveTtlWriter, TtlWriter
from .version_manifest import VersionManifest

logger = logging.getLogger("sdm_connector.sql_serve")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8903
DEFAULT_BUDGET_FALLBACK_S = 120.0

# The serve's readiness audit stage; the payload/dispatch stages come from the
# native app module.
_STAGE_READINESS = "readiness"

_QUERY_ACTION = "query"


# -- request-scoped trust -----------------------------------------------------


@dataclass(frozen=True)
class RequestTrust:
    """The per-request facts verified by the app, stashed for the strategy.

    ``bearer_header`` is the exact Authorization header admission validated —
    the executor's authorization probe re-runs admission against it.
    ``record`` is the readiness record the dispatch verified for the primary
    model; ``records`` carries one record per federated participant bound so
    far (EP10.1), the primary first. ``verify_participant`` re-verifies one
    companion on demand — readiness, acceptance version and release evidence
    — and records it, so the pre-delivery recheck covers exactly the
    participants the approved plan bound. The adapter reads the approved
    columns from each record's fingerprint instead of freezing an
    assembly-time copy that a later re-activation would silently outdate.
    """

    bearer_header: str
    record: dict[str, Any] | None = None
    records: dict[str, dict[str, Any]] | None = None
    verify_participant: Callable[[str], dict[str, Any]] | None = None


_REQUEST_TRUST: ContextVar[RequestTrust | None] = ContextVar("sdm_sql_request_trust", default=None)

# The mapped controlled failure of the last SDM execution attempt. The native
# Tier-2 loop treats a strategy exception as a miss and moves on — a final
# orchestration 404 the MCP layer then renders as a fabricated empty result.
# The serve boundary restores the mapped error instead, so an SDM execution
# failure always surfaces as its own controlled status (403/502), never as an
# empty answer.
_MAPPED_FAILURE: ContextVar[ServeError | None] = ContextVar("sdm_sql_mapped_failure", default=None)


# -- payload gate --------------------------------------------------------------


SQL_STRATEGY = "nl_to_sql"

# Top-level payload keys an explicit SQL request may carry — the same set as
# the Cypher gate: one non-streaming question, identity always rebuilt.
ALLOWED_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"query", "namespace", "profile", "options", "requestId"})

# ``dataSourceId`` is allowed ONLY so the serve can overwrite it with the
# trusted value; a caller-supplied value that differs is refused outright.
ALLOWED_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "strategy",
        "tierOverride",
        "mode",
        "execute",
        "maxResults",
        "timeoutMs",
        "includeSupporting",
        "includeDebugInfo",
        "allowClarification",
        "nameCatalog",
        "dataSourceId",
    }
)


class SqlPayloadError(ValueError):
    """An explicit SQL request carried a parameter the matrix forbids.

    Raised before any dispatch, retrieval or engine work. ``field`` names the
    refused field without echoing its value.
    """

    def __init__(self, field: str, reason: str) -> None:
        """Carry the refused field name and the caller-safe refusal reason."""
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


def _require_int(value: object, field: str) -> int:
    """Return ``value`` as a genuine integer, refusing booleans and strings."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SqlPayloadError(field, "must be an integer")
    return value


def _require_bool(value: object, field: str) -> bool:
    """Return ``value`` as a genuine boolean."""
    if not isinstance(value, bool):
        raise SqlPayloadError(field, "must be a boolean")
    return value


def validate_sql_payload(payload: dict[str, Any]) -> None:
    """Validate the raw payload of an explicit SDM SQL request.

    Runs after identity and namespace admission but before dispatch,
    readiness verification and orchestration, so a refused request reads no
    trust state and calls no engine. Raises :class:`SqlPayloadError`.

    The execution default follows the native contract: ``execute`` true or
    omitted both mean native execution; only an explicit ``false`` is refused,
    and here it is refused outright (the SQL serve never plans without
    executing).
    """
    unknown_top = sorted(set(payload) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown_top:
        raise SqlPayloadError(unknown_top[0], "not an accepted payload field")

    options = payload.get("options")
    if options is None:
        raise SqlPayloadError("options.strategy", "must be nl_to_sql")
    if not isinstance(options, dict):
        raise SqlPayloadError("options", "must be an object")

    unknown = sorted(set(options) - ALLOWED_OPTION_KEYS)
    if unknown:
        raise SqlPayloadError(f"options.{unknown[0]}", "not an accepted option")

    if options.get("strategy") != SQL_STRATEGY:
        raise SqlPayloadError("options.strategy", "must be nl_to_sql")

    tier = options.get("tierOverride")
    if tier is None:
        raise SqlPayloadError("options.tierOverride", "must be pinned to 2")
    if _require_int(tier, "options.tierOverride") != 2:
        raise SqlPayloadError("options.tierOverride", "must be pinned to 2")

    mode = options.get("mode")
    if mode is not None and mode != "standard":
        raise SqlPayloadError("options.mode", "only standard is supported")

    execute = options.get("execute")
    if execute is not None and _require_bool(execute, "options.execute") is False:
        raise SqlPayloadError("options.execute", "must not disable execution")

    if options.get("dimensions"):
        raise SqlPayloadError("options.dimensions", "not supported")

    max_results = options.get("maxResults")
    if max_results is not None and _require_int(max_results, "options.maxResults") < 1:
        raise SqlPayloadError("options.maxResults", "must be a positive integer")

    timeout_ms = options.get("timeoutMs")
    if timeout_ms is not None and _require_int(timeout_ms, "options.timeoutMs") < 1:
        raise SqlPayloadError("options.timeoutMs", "must be a positive integer")

    source = options.get("dataSourceId")
    if source is not None and (not isinstance(source, str) or not source.strip()):
        raise SqlPayloadError("options.dataSourceId", "must be a non-empty string when supplied")

    for field in ("includeSupporting", "includeDebugInfo", "allowClarification", "nameCatalog"):
        value = options.get(field)
        if value is not None:
            _require_bool(value, f"options.{field}")


# -- monitored executor --------------------------------------------------------


class _MonitoredExecutor:
    """Proxy over the request executor recording every ``execute()`` outcome.

    The native NL→SQL shot loop classifies executor failures and retries, and
    can end on an empty fallback or a decline. For the SDM executor a final
    outcome is only deliverable when the LAST execution attempt completed —
    a full read whose pages, version, snapshot and delivery probe all
    verified. The adapter consults :meth:`unverified_failure` after the native
    ``resolve()`` returns and refuses otherwise; a successful attempt clears
    the recorded failure, so an in-budget retry still delivers.
    """

    def __init__(self, executor: Any) -> None:
        self._executor = executor
        self._last_failure: BaseException | None = None

    async def execute(self, sql: str, **kwargs: Any) -> Any:
        """A correction cannot establish completeness of an ambiguous result."""
        if isinstance(self._last_failure, SdmExecutionFailed) and self._last_failure.reason == "sql-result-end":
            raise self._last_failure
        try:
            result = await self._executor.execute(sql, **kwargs)
        except BaseException as exc:
            self._last_failure = exc
            raise
        self._last_failure = None
        return result

    def __getattr__(self, name: str) -> Any:
        """Every other executor capability passes through unchanged."""
        return getattr(self._executor, name)

    def unverified_failure(self) -> BaseException | None:
        """The failure of the final execution attempt, or ``None``."""
        return self._last_failure


def _mapped_failure(failure: BaseException) -> ServeError:
    """Map the final executor failure onto the native controlled error shape.

    The precise SDM reason is logged server-side only; the client body never
    carries it (CWE-209).
    """
    reason = getattr(failure, "reason", "")
    logger.warning("sdm_sql_execution_unverified", extra={"failure": type(failure).__name__, "reason": str(reason)})
    if isinstance(failure, SdmExecutionRefused):
        return AccessDeniedError(str(reason) or None)
    if isinstance(failure, SdmExecutionFailed) and reason == "revoked":
        return AccessDeniedError("revoked")
    if isinstance(failure, SdmExecutionFailed) and reason in (
        "query-credential-unavailable",
        "query-credential-conflict",
    ):
        return DataSourceUnavailableError("The query credential is not configured.")
    return DataSourceUnavailableError("The query could not be completed.")


# -- the Tier-2 adapter strategy -----------------------------------------------


@dataclass(frozen=True)
class FederatedModel:
    """One companion model's assembly-level federation inputs (EP6).

    The manifest entry and the per-model readers come from the deployment's
    trusted discovery, metadata and approval stores; per-request facts (the
    approved columns and the activation state) are re-read from the readiness
    record the dispatch verified, never from here.
    """

    code: str
    manifest_entry: dict[str, Any]
    protocol_reader: Callable[[], Any]
    activation_reader: Callable[[], str | None]
    candidate_reader: Callable[[], Any]


@dataclass(frozen=True)
class FederatedAssembly:
    """The assembly-side federation configuration: primary evidence plus companions."""

    primary_candidate_reader: Callable[[], Any]
    companions: tuple[FederatedModel, ...]


def _candidate_from_record(record: dict[str, Any]) -> dict[str, Any]:
    """The executor's approval-chain candidate, re-derived from a verified record."""
    fingerprint = record["fingerprint"]
    return {
        "namespaceId": str(record.get("namespaceId", "")),
        "sourceId": str(record.get("sourceId", "")),
        "code": str(record.get("code", "")),
        "modelVersion": str(fingerprint.get("modelVersion", "")),
        "discoveryDigest": str(fingerprint.get("discoveryDigest", "")),
        "primaryKey": tuple(str(column) for column in fingerprint.get("orderKeys", [])),
        "release": str(fingerprint.get("release", "")),
    }


class SdmSqlStrategy:
    """The one registered Tier-2 strategy: native NL→SQL over the 04 executor.

    Constructed once by the assembly with the deployment's trusted binding,
    manifest entry and read-side dependencies. Every ``resolve()`` builds the
    request-level :class:`SdmQueryExecutor` from the trust the dispatch just
    verified — identity from the rebuilt profile, the approved columns from
    the readiness record's fingerprint — and runs the native strategy
    unchanged against it.
    """

    name: str = StrategyOption.NL_TO_SQL
    supported_backends: frozenset[StructuredBackend] = frozenset({StructuredBackend.SQL})

    def __init__(
        self,
        *,
        sql_generator: SQLGenerator | None,
        ttl_writer: TtlWriter | ActiveTtlWriter | None = None,
        firewall: SQLFirewall,
        binding: ConnectorBinding,
        manifest_entry: dict[str, Any],
        protocol_reader: Callable[[], Any],
        snapshot_basis: str,
        probe_factory: Callable[[str, str], Callable[[], None]],
        activation_reader: Callable[[], str | None],
        oss_ontology_index: str = "",
        health_reader: Callable[[], Any] | None = None,
        budget_fallback_s: float = DEFAULT_BUDGET_FALLBACK_S,
        federation: FederatedAssembly | None = None,
        backend_factory: Callable[[], Any] | None = None,
        scope_resolver: ScopeResolver | None = None,
    ) -> None:
        """Bind the trusted assembly inputs; nothing here touches the network."""
        self._ttl_writer = ttl_writer
        self._sql_generator = sql_generator
        self._firewall = firewall
        self._binding = binding
        self._manifest = manifest_entry
        self._protocol_reader = protocol_reader
        self._snapshot_basis = snapshot_basis
        self._probe_factory = probe_factory
        self._activation_reader = activation_reader
        self._oss_ontology_index = oss_ontology_index
        self._health_reader = health_reader
        self._budget_fallback_s = budget_fallback_s
        self._federation = federation
        self._backend_factory = backend_factory
        self._scope_resolver = scope_resolver

    async def resolve(self, query: str, namespace: str, context: Any) -> Any:
        """Assemble the request executor and run the native strategy over it."""
        trust = _REQUEST_TRUST.get()
        if trust is None or trust.record is None:
            raise RuntimeError("the SQL serve dispatch verified no readiness record for this request")
        user_id = str(context.profile.get("userId", ""))
        data_source_id = str(context.options.get("dataSourceId", ""))
        if not user_id or not data_source_id:
            raise RuntimeError("the trusted profile or dataSourceId is missing from the dispatch")
        # The executor's approval chain re-checks the candidate the dispatch
        # verified: the cited discovery snapshot and the active release all
        # come from the readiness record, never from assembly-time copies or
        # request payload. The query credential rides only with the SQL
        # submission, resolved per request through the assembly's provider.
        records = trust.records if trust.records is not None else {str(trust.record["code"]): trust.record}

        # EP8.1 — the request's scopes come from independent evidence, never
        # from copying the approval projection into both fields. A missing
        # provider set, missing/expired evidence, an unprovable row-policy
        # equivalence or an over-broad credential refuses here, before any
        # executor — and therefore before any business read — exists.
        scopes, resolver = self._scope_evidence(user_id, namespace, records)
        # EP10.3 — the pins grow as the federated policy binds a companion,
        # so every later probe covers it too.
        pins = {code: self._scope_pin(user_id, namespace, scope) for code, scope in scopes.items()}

        if self._federation is None:
            scope = scopes[str(trust.record["code"])]
            authorized, credential_scope = scope.authorized_columns, scope.credential_scope_columns
            policy: SingleModelPolicy | FederatedPlanPolicy = SingleModelPolicy(
                binding=self._binding,
                manifest_entry=self._manifest,
                protocol_reader=self._protocol_reader,
                binding_candidate=_candidate_from_record(trust.record),
                activation_reader=self._activation_reader,
            )
        else:
            policy, authorized, credential_scope = self._federated_policy(
                records, scopes, pins, user_id, namespace, trust
            )

        admission = self._request_probe(user_id, trust.bearer_header, namespace, resolver, pins)
        generator = self._sql_generator
        verify_release = None
        if self._ttl_writer is not None:
            if self._federation is not None:
                raise AccessDeniedError("ttl-single-model-only")
            try:
                generator, verify_release = await asyncio.to_thread(
                    self._ttl_writer.bind,
                    namespace,
                    data_source_id,
                    trust.record,
                    frozenset(authorized & credential_scope),
                )
            except (KeyError, TypeError, ValueError, AttributeError):
                raise AccessDeniedError("ttl-release-unavailable") from None
        if generator is None:
            raise RuntimeError("missing SQL writer")

        def probe() -> None:
            admission()
            if verify_release is not None:
                try:
                    verify_release()
                except ValueError:
                    raise AccessDeniedError("ttl-release-unavailable") from None

        executor = SdmQueryExecutor(
            context=TrustedQueryContext(
                subject=user_id,
                namespace_id=namespace,
                source_id=data_source_id,
                authorized_columns=authorized,
                credential_scope_columns=credential_scope,
                snapshot_basis=self._snapshot_basis,
                authorization_probe=probe,
                budget=RequestBudget(wall_clock_seconds=self._budget_seconds(context)),
            ),
            policy=policy,
            backend_factory=self._backend_factory,
            health_reader=self._health_reader,
        )
        monitored = _MonitoredExecutor(executor)
        strategy = NLtoSQLStrategy(
            sql_generator=generator,
            firewall=self._firewall,
            query_executor=monitored,
            oss_ontology_index=self._oss_ontology_index,
            graph_client=None,
        )
        if self._ttl_writer is not None:
            try:
                async with asyncio.timeout(self._budget_seconds(context)):
                    result = await strategy.resolve(query, namespace, context)
            except TimeoutError:
                unavailable = DataSourceUnavailableError("The query timed out", reason="timeout")
                _MAPPED_FAILURE.set(unavailable)
                raise unavailable from None
        else:
            result = await strategy.resolve(query, namespace, context)
        failure = monitored.unverified_failure()
        if failure is not None:
            mapped = _mapped_failure(failure)
            _MAPPED_FAILURE.set(mapped)
            raise mapped
        if result is None and self._ttl_writer is not None:
            unavailable = DataSourceUnavailableError("SQL generation did not produce a verified answer.")
            _MAPPED_FAILURE.set(unavailable)
            raise unavailable
        return result

    def _scope_evidence(
        self, user_id: str, namespace: str, records: Mapping[str, dict[str, Any]]
    ) -> tuple[dict[str, ModelScopeEvidence], ScopeResolver]:
        """The per-model scope evidence the request context carries (EP8.1).

        The approval projection comes from the readiness fingerprints the
        dispatch verified; the subject grants and credential scopes come from
        the resolver's independent providers. Every refusal maps onto the
        controlled 403 the serve boundary delivers — the client body never
        carries the precise reason (CWE-209).
        """
        resolver = self._scope_resolver
        if resolver is None:
            logger.warning("sdm_sql_scope_refused", extra={"reason": "scope-evidence-missing"})
            raise AccessDeniedError("scope-evidence-missing")
        approvals = {
            code: frozenset(str(column) for column in record["fingerprint"]["approvedColumns"])
            for code, record in records.items()
        }
        try:
            return resolver.resolve(user_id, namespace, approvals), resolver
        except SdmExecutionRefused as error:
            logger.warning("sdm_sql_scope_refused", extra={"reason": error.reason})
            raise AccessDeniedError(error.reason) from None

    def _scope_pin(self, user_id: str, namespace: str, scope: ModelScopeEvidence) -> RequestScopePin:
        """The EP8.3 pin of one model's resolved scope, re-proved at every probe."""
        return RequestScopePin(
            subject=user_id,
            namespace_id=namespace,
            model_code=scope.model_code,
            credential_ref=self._binding.query_credential_ref,
            authorized_columns=scope.authorized_columns,
            credential_scope_columns=scope.credential_scope_columns,
            authorization_version=scope.subject_version,
            credential_version=scope.credential_version,
            row_policy_ref=scope.row_policy_ref,
            detail_fetch_allowed=scope.detail_fetch_allowed,
        )

    def _request_probe(
        self,
        user_id: str,
        bearer_header: str,
        namespace: str,
        resolver: ScopeResolver,
        pins: dict[str, RequestScopePin],
    ) -> Callable[[], None]:
        """The EP8.3 probe: the deployment's admission re-check plus the scope pins.

        The composed probe keeps the existing admission re-verification and,
        at every stage the executor probes (first read, each page turn,
        before delivery), re-proves the request's scope pins against freshly
        re-read evidence. A withdrawal, expiry, version switch or narrowing
        below what the plan was approved to read terminates the request with
        the native revocation mapping. ``pins`` is the request's live pin set:
        a companion the federated policy binds (EP10.1) joins it, so the
        frozen participant set is what later probes re-check (EP10.3).
        """
        admission = self._probe_factory(bearer_header, namespace)

        def probe() -> None:
            admission()
            resolver.verify_pins(pins)

        return probe

    def _federated_policy(
        self,
        records: Mapping[str, dict[str, Any]],
        scopes: Mapping[str, ModelScopeEvidence],
        pins: dict[str, RequestScopePin],
        user_id: str,
        namespace: str,
        trust: RequestTrust,
    ) -> tuple[FederatedPlanPolicy, frozenset[str], frozenset[str]]:
        """The federated plan policy seeded with the primary only (EP10.1).

        Each participant's SingleModelPolicy re-runs its own approval chain
        and live protocol checks; the join structure, its approved relation
        and the per-model scope evidence are the federated policy's checks. A
        companion is bound on demand when a plan names it: its readiness
        record comes from the dispatch's participant hook and its scope
        evidence from the request's independent resolver, never from an
        assembly-time copy. The request context carries only the primary's
        proven scopes — they feed the shared context checks, while every
        per-model authorization uses that model's own evidence record; the
        bare-name union never authorizes a column across models.
        """
        assert self._federation is not None
        scope_resolver = self._scope_resolver
        if scope_resolver is None or trust.verify_participant is None:
            raise RuntimeError("the federated strategy is missing its scope resolver or participant hook")
        primary_code = str(self._manifest["code"])
        primary = FederatedParticipant(
            code=primary_code,
            manifest_entry=self._manifest,
            policy=SingleModelPolicy(
                binding=self._binding,
                manifest_entry=self._manifest,
                protocol_reader=self._protocol_reader,
                binding_candidate=_candidate_from_record(records[primary_code]),
                activation_reader=self._activation_reader,
            ),
        )

        def bind(model: Any, record: Mapping[str, Any]) -> tuple[FederatedParticipant, ModelScopeEvidence]:
            code = str(model.code)
            approvals = {code: frozenset(str(column) for column in record["fingerprint"]["approvedColumns"])}
            try:
                bound = scope_resolver.resolve(user_id, namespace, approvals)
            except SdmExecutionRefused as error:
                logger.warning("sdm_sql_scope_refused", extra={"reason": error.reason})
                raise
            scope = bound[code]
            pins[code] = self._scope_pin(user_id, namespace, scope)
            manifest_entry = dict(model.manifest_entry)
            participant = FederatedParticipant(
                code=code,
                manifest_entry=manifest_entry,
                policy=SingleModelPolicy(
                    binding=self._binding,
                    manifest_entry=manifest_entry,
                    protocol_reader=model.protocol_reader,
                    binding_candidate=_candidate_from_record(dict(record)),
                    activation_reader=model.activation_reader,
                ),
            )
            return participant, scope

        resolver = ParticipantResolver(
            primary=primary,
            primary_record=records[primary_code],
            primary_scope=scopes[primary_code],
            companions=self._federation.companions,
            record_of=trust.verify_participant,
            bind=bind,
            primary_candidate_reader=self._federation.primary_candidate_reader,
        )
        primary_scope = scopes[primary_code]
        return (
            FederatedPlanPolicy(primary=primary, resolver=resolver, binding=self._binding),
            primary_scope.authorized_columns,
            primary_scope.credential_scope_columns,
        )

    def _budget_seconds(self, context: Any) -> float:
        """The wall-clock budget the request's deadline still allows."""
        deadline = getattr(context, "deadline", None)
        remaining = getattr(deadline, "remaining_s", None)
        if remaining is None:
            return self._budget_fallback_s
        return max(remaining(), 0.0)


# -- the serve app --------------------------------------------------------------


_OPS_VERIFY_PATH = "/ops/deploy-verify"
_OPS_MAX_BODY_BYTES = 64 * 1024


class SqlServeApp(LocalQueryServeApp):
    """The native loopback query app with the SDM SQL trust chain.

    Admission (token, namespace, Cedar, audit, transport errors) is entirely
    the native pipeline. The dispatch override adds the SQL payload gate, the
    readiness verify, the release-evidence gate (EP9.2), the controlled
    acceptance binding, the trusted source injection and the pre-delivery
    recheck; everything between follows the native dispatch shape.
    """

    def __init__(
        self,
        deps: LocalQueryServeDeps,
        *,
        allowed_hosts: frozenset[str],
        coordinator: ActivationCoordinator,
        source_id: str,
        model_code: str,
        approved_table: str,
        model_codes: tuple[str, ...] | None = None,
        approved_tables: tuple[str, ...] | None = None,
        release_gate: ReleaseEvidenceGate | None = None,
        acceptance_subject: str = "",
        acceptance_candidate_version: str = "",
        ops_release_root: Path | None = None,
    ) -> None:
        """Pin the trust sources the dispatch override rechecks per request."""
        super().__init__(deps, allowed_hosts=allowed_hosts)
        self._coordinator = coordinator
        self._source_id = source_id
        self._model_code = model_code
        self._approved_table = approved_table
        self._model_codes = model_codes or (model_code,)
        self._approved_tables = approved_tables or (approved_table,)
        self._release_gate = release_gate
        self._acceptance_subject = acceptance_subject
        self._acceptance_candidate_version = acceptance_candidate_version
        self._ops_release_root = ops_release_root

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        """Serve the engine's reader-confirm endpoint beside the native /invoke."""
        if (
            self._ops_release_root is not None
            and scope.get("type") == "http"
            and scope.get("method") == "POST"
            and scope.get("path") == _OPS_VERIFY_PATH
        ):
            await self._deploy_verify(scope, receive, send, self._ops_release_root)
            return
        await super().__call__(scope, receive, send)

    async def _deploy_verify(self, scope: dict, receive: Callable, send: Callable, release_root: Path) -> None:
        """The deployment's readers step: read exactly the named candidate, digest it, answer.

        Only the trusted deployment identity arrives; the candidate is resolved
        from the shared release root here and is never consulted for routing.
        Every refusal answers ``ok: false`` so the engine's step fails by name.
        """
        if not self._host_allowed(scope):
            await self._json(send, 421, {"ok": False, "error": "host_forbidden"})
            return
        try:
            body = await self._ops_body(receive)
            digest = await asyncio.to_thread(
                verify_deployment, body["namespaceId"], body["deploymentId"], release_root=release_root
            )
        except KeyError:
            await self._json(send, 400, {"ok": False, "error": "namespaceId and deploymentId are required"})
        except ValueError as e:
            await self._json(send, 200, {"ok": False, "error": str(e)[:200]})
        except Exception:  # noqa: BLE001 - the step must fail, not crash the listener
            await self._json(send, 500, {"ok": False, "error": "deploy verify failed"})
        else:
            await self._json(send, 200, {"ok": True, "digest": digest})

    async def _ops_body(self, receive: Callable) -> dict[str, Any]:
        """Read one bounded JSON body from the ASGI receive channel."""
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > _OPS_MAX_BODY_BYTES:
                raise ValueError("ops body too large")
            chunks.append(chunk)
            if not message.get("more_body"):
                break
        doc = json.loads(b"".join(chunks))
        if not isinstance(doc, dict):
            raise ValueError("ops body must be a JSON object")
        return doc

    async def _authenticate(self, loop: Any, scope: dict) -> Any:
        """Run the native admission, then stash the validated bearer for the probe."""
        identity = await super()._authenticate(loop, scope)
        header = next(
            (
                value.decode("latin-1")
                for key, value in scope.get("headers") or []
                if key.decode("latin-1").lower() == "authorization"
            ),
            "",
        )
        _REQUEST_TRUST.set(RequestTrust(bearer_header=header))
        return identity

    async def _dispatch(
        self, loop: Any, payload: dict[str, Any], identity: Any, decision: Any, request_id: str
    ) -> dict[str, Any]:
        """The SQL trust chain around the native dispatch shape."""
        _MAPPED_FAILURE.set(None)
        try:
            validate_sql_payload(payload)
        except SqlPayloadError as error:
            raise _DispatchError(
                _STAGE_PAYLOAD, "invalid_payload", _validation_body(f"Invalid {error.field}.", request_id)
            ) from None

        options = payload.get("options") or {}
        supplied = options.get("dataSourceId")
        if supplied is not None and supplied != self._source_id:
            raise _DispatchError(
                _STAGE_PAYLOAD, "invalid_payload", _validation_body("Invalid options.dataSourceId.", request_id)
            ) from None
        options["dataSourceId"] = self._source_id

        if self._acceptance_subject and self._user_id(identity) != self._acceptance_subject:
            # EP9.2 — the acceptance entry is bound to one subject at assembly
            # time; no tool parameter selects an acceptance identity.
            logger.warning("sdm_sql_acceptance_refused", extra={"reason": "acceptance-subject"})
            raise _DispatchError(
                _STAGE_DISPATCH,
                "AccessDeniedError",
                AccessDeniedError("The acceptance entry is bound to another subject.").to_dict(request_id),
            ) from None

        namespace = payload["namespace"]
        # EP10.1 — entry verifies the primary only. A companion's readiness,
        # acceptance version and release evidence are verified on demand when
        # a plan names it, so a companion that is not ready never blocks the
        # primary's single-table path.
        records: dict[str, dict[str, Any]] = {self._model_codes[0]: self._verify_readiness(namespace, request_id)}
        if self._acceptance_candidate_version:
            self._verify_acceptance_version(records[self._model_codes[0]], request_id)
        self._verify_release_evidence(namespace, records, request_id, "sdm_sql_release_refused")

        def verify_participant(code: str) -> dict[str, Any]:
            """Verify one companion the plan names; its refusal cancels the whole plan.

            The refusal rides the executor's controlled failure (never a
            dispatch-stage body): the plan is already past the entry gates.
            """
            record = self._verify_participant_readiness(namespace, code)
            if self._acceptance_candidate_version and not self._at_acceptance_version(record):
                logger.warning("sdm_sql_acceptance_refused", extra={"reason": "participant-version"})
                raise SdmExecutionRefused("participant-version", f"model '{code}' is not at the acceptance version")
            if self._release_gate is not None:
                try:
                    self._release_gate.verify(namespace, self._source_id, code, record)
                except ReleaseEvidenceUnavailable as error:
                    logger.warning("sdm_sql_release_refused", extra={"reason": error.reason})
                    raise SdmExecutionRefused(
                        "participant-release-evidence", f"model '{code}' has no valid release evidence"
                    ) from None
            records[code] = record
            return record

        stashed = _REQUEST_TRUST.get()
        _REQUEST_TRUST.set(
            RequestTrust(
                bearer_header=stashed.bearer_header if stashed else "",
                record=records[self._model_codes[0]],
                records=records,
                verify_participant=verify_participant,
            )
        )

        # The body's claims never grant anything: the trusted profile is
        # rebuilt from the verified identity, with the approved tables as the
        # firewall's table allowlist.
        payload["profile"] = {
            "userId": self._user_id(identity),
            "namespace": namespace,
            "tableAllowlist": list(self._approved_tables),
            # Only admission can supply Cedar roles. Ignore every profile claim from the wire.
            "globalRoles": list(getattr(decision, "global_roles", ())),
            "resourceRoles": list(getattr(decision, "resource_roles", ())),
        }
        payload["requestId"] = request_id
        try:
            request = InvokeRequest(**payload)
        except PydanticValidationError as error:
            raise _DispatchError(
                _STAGE_PAYLOAD, "invalid_payload", _validation_body(str(error.errors()[0]["msg"]), request_id)
            ) from None

        deadline = Deadline.from_budget(self._deps.query_budget_s, options.get("timeoutMs"))
        try:
            response = await asyncio.wait_for(
                self._deps.orchestrator.resolve(request, deadline=deadline),
                timeout=deadline.budget_s + _ENTRY_WAIT_SLACK_S,
            )
        except TimeoutError:
            raise _DispatchError(
                _STAGE_DISPATCH,
                "timeout",
                DataSourceUnavailableError("The query timed out", reason="timeout").to_dict(request_id),
            ) from None
        except ServeError as error:
            # An SDM execution failure the native tier loop recorded as a miss
            # surfaces here as the orchestration 404; the mapped controlled
            # error — its own status, never an empty answer — takes precedence.
            mapped = _MAPPED_FAILURE.get()
            if mapped is not None:
                raise _DispatchError(_STAGE_DISPATCH, mapped.error_type, mapped.to_dict(request_id)) from None
            raise _DispatchError(_STAGE_DISPATCH, error.error_type, error.to_dict(request_id)) from None
        except Exception as error:  # noqa: BLE001 - the boundary maps every unknown to a controlled body
            raise _DispatchError(
                _STAGE_DISPATCH,
                f"unexpected:{type(error).__name__}",
                {"error": "InternalError", "message": "Internal error", "requestId": request_id, "statusCode": 500},
            ) from None

        # Pre-delivery recheck: drift after the read stops the delivery, even
        # though the rows are already computed. Every participant the approved
        # plan bound — the primary and the companions it resolved — must still
        # verify; one drifted model stops the whole delivery.
        try:
            for code in records:
                records[code] = self._coordinator.verify(namespace, self._source_id, code)
        except ReadinessUnavailable as error:
            logger.warning("sdm_sql_delivery_refused", extra={"reason": error.reason})
            raise _DispatchError(
                _STAGE_READINESS,
                "not_ready",
                DataSourceUnavailableError("The data source is no longer ready for queries.").to_dict(request_id),
            ) from None
        self._verify_release_evidence(namespace, records, request_id, "sdm_sql_release_delivery_refused")
        return response.model_dump(by_alias=True, exclude_none=True, mode="json")

    def _verify_readiness(self, namespace: str, request_id: str) -> dict[str, Any]:
        """The primary model's readiness record at entry, or the controlled not-ready body."""
        try:
            return self._coordinator.verify(namespace, self._source_id, self._model_codes[0])
        except ReadinessUnavailable as error:
            logger.warning("sdm_sql_readiness_refused", extra={"reason": error.reason})
            raise _DispatchError(
                _STAGE_READINESS,
                "not_ready",
                DataSourceUnavailableError("The data source is not ready for queries.").to_dict(request_id),
            ) from None

    def _verify_participant_readiness(self, namespace: str, code: str) -> dict[str, Any]:
        """A companion's readiness record; an unready participant fails the whole plan (EP10.1)."""
        try:
            return self._coordinator.verify(namespace, self._source_id, code)
        except ReadinessUnavailable as error:
            logger.warning("sdm_sql_participant_refused", extra={"reason": error.reason})
            raise SdmExecutionFailed("participant-not-ready", f"model '{code}' is not ready for queries") from None

    def _at_acceptance_version(self, record: Mapping[str, Any]) -> bool:
        return str(record.get("publishedVersion", "")) == self._acceptance_candidate_version

    def _verify_acceptance_version(self, record: Mapping[str, Any], request_id: str) -> None:
        """EP9.2 — a record must still carry the acceptance entry's candidate version."""
        if not self._at_acceptance_version(record):
            logger.warning("sdm_sql_acceptance_refused", extra={"reason": "acceptance-version"})
            raise _DispatchError(
                _STAGE_DISPATCH,
                "AccessDeniedError",
                AccessDeniedError("The acceptance entry is bound to another model version.").to_dict(request_id),
            ) from None

    def _verify_release_evidence(
        self, namespace: str, records: Mapping[str, dict[str, Any]], request_id: str, warning: str
    ) -> None:
        """The EP9.2 gate: real-comparison evidence must still cover every bound model.

        The store re-reads its file per call, so a withdrawal lands on the
        next check without a restart; missing, superseded, expired or
        out-of-scope evidence closes the query with the controlled denial.
        """
        if self._release_gate is None:
            return
        try:
            for code in records:
                self._release_gate.verify(namespace, self._source_id, code, records[code])
        except ReleaseEvidenceUnavailable as error:
            logger.warning(warning, extra={"reason": error.reason})
            raise _DispatchError(
                _STAGE_DISPATCH,
                "AccessDeniedError",
                AccessDeniedError("The binding has no valid release evidence.").to_dict(request_id),
            ) from None


# -- assembly and entry ---------------------------------------------------------


class SqlServeConfigError(RuntimeError):
    """A trusted serve input is missing or invalid; the entry never starts."""


@dataclass(frozen=True)
class SqlServeConfig:
    """The validated serve configuration: one namespace, one source, its models.

    ``federation_models`` lists the companion codes (EP6) the deployment
    enables for same-source multi-model JOIN plans; empty keeps the
    single-model serve. ``query_auth_mode`` selects the outbound query
    credential kind (EP7.3): ``bearer`` keeps the legacy compat entry, and
    ``api_key`` resolves an ``X-API-Key`` per request — never via the bearer
    field. SQL executes only through the approved SDM service (VS-SDM-014):
    ``sqlQueryPath`` must name that submission path, and the retired
    ``executionBackend`` field refuses the start with a migration pointer.
    ``subject_scope_path`` and ``credential_scope_path`` name the two
    independent scope evidence stores (EP8.1); either without the other
    refuses at startup, both absent keeps the serve startable while every
    target query refuses its scope evidence. ``release_evidence_path`` names
    the real-comparison evidence store (EP9.2); when set, every model's
    normal query additionally needs valid release evidence beyond readiness.
    ``acceptance_subject`` and ``acceptance_candidate_version`` bind the
    controlled acceptance entry to one subject and one candidate version
    (EP9.2); either without the other refuses at startup.
    """

    namespace_id: str
    source_id: str
    model_code: str
    registry_path: str
    version_manifest_path: str
    binding_manifest_path: str
    readiness_store_path: str
    snapshot_basis: str
    federation_models: tuple[str, ...] = ()
    query_auth_mode: str = BEARER_AUTH_MODE
    sql_query_path: str = ""
    subject_scope_path: str = ""
    credential_scope_path: str = ""
    release_evidence_path: str = ""
    acceptance_subject: str = ""
    acceptance_candidate_version: str = ""


def load_sql_serve_config(path: Path) -> SqlServeConfig:
    """Read and validate the operator's serve configuration file."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise SqlServeConfigError(f"serve config {path} is unreadable: {type(error).__name__}") from None
    except ValueError as error:
        raise SqlServeConfigError(f"serve config {path} is not valid JSON: {type(error).__name__}") from None
    if not isinstance(raw, dict):
        raise SqlServeConfigError("serve config must be a JSON object")
    fields = {
        "namespaceId": "namespace_id",
        "sourceId": "source_id",
        "modelCode": "model_code",
        "registryPath": "registry_path",
        "versionManifestPath": "version_manifest_path",
        "bindingManifestPath": "binding_manifest_path",
        "readinessStorePath": "readiness_store_path",
    }
    values: dict[str, str] = {}
    for key, attribute in fields.items():
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise SqlServeConfigError(f"serve config field '{key}' must be a non-empty string")
        values[attribute] = value
    snapshot = str(raw.get("snapshotBasis", ""))
    if not snapshot.strip():
        raise SqlServeConfigError("serve config field 'snapshotBasis' must name the deployed snapshot basis")
    auth_mode = str(raw.get("queryAuthMode", BEARER_AUTH_MODE))
    if auth_mode not in AUTH_MODES:
        raise SqlServeConfigError(
            f"serve config field 'queryAuthMode' must be one of {', '.join(AUTH_MODES)}, got {auth_mode!r}"
        )
    if "executionBackend" in raw:
        raw_backend = raw["executionBackend"]
        if raw_backend == SDM_BACKEND_NAME or (
            isinstance(raw_backend, str) and raw_backend.strip() == SDM_BACKEND_NAME
        ):
            # VS-SDM-014 — the explicit default stays legal for operator configs.
            pass
        else:
            raise SqlServeConfigError(
                "serve config field 'executionBackend' was removed by vs-sdm-014-sdm-only-execution: SQL "
                "executes only through the approved SDM SQL service; remove the field (or set it to "
                f"'{SDM_BACKEND_NAME}') and configure 'sqlQueryPath' — see deploy/shared/sdm-connector/README.md "
                "section 'SQL Serve 单入口部署与迁移'"
            )
    sql_query_path = raw.get("sqlQueryPath")
    if not isinstance(sql_query_path, str) or not sql_query_path.strip():
        raise SqlServeConfigError(
            "serve config field 'sqlQueryPath' must name the approved SDM SQL service submission path"
        )
    sql_query_path = sql_query_path.strip()
    if not _is_sql_path(sql_query_path):
        raise SqlServeConfigError("serve config field 'sqlQueryPath' must be a usable path on the approved origin")
    if _is_console_trial_path(sql_query_path) or _is_rowset_query_path(sql_query_path):
        raise SqlServeConfigError(
            "serve config field 'sqlQueryPath' must name the approved SQL service submission path; "
            "console trial and published rowset addresses never take plan submissions"
        )
    subject_scope_path = str(raw.get("subjectScopePath", ""))
    if subject_scope_path and not subject_scope_path.strip():
        raise SqlServeConfigError("serve config field 'subjectScopePath' must name a subject scope store file")
    credential_scope_path = str(raw.get("credentialScopePath", ""))
    if credential_scope_path and not credential_scope_path.strip():
        raise SqlServeConfigError("serve config field 'credentialScopePath' must name a credential scope store file")
    release_evidence_path = str(raw.get("releaseEvidencePath", ""))
    if release_evidence_path and not release_evidence_path.strip():
        raise SqlServeConfigError("serve config field 'releaseEvidencePath' must name a release evidence store file")
    acceptance_subject = str(raw.get("acceptanceSubject", ""))
    acceptance_candidate_version = str(raw.get("acceptanceCandidateVersion", ""))
    if bool(acceptance_subject.strip()) != bool(acceptance_candidate_version.strip()):
        raise SqlServeConfigError(
            "serve config fields 'acceptanceSubject' and 'acceptanceCandidateVersion' must be configured together"
        )
    raw_models = raw.get("federationModels", [])
    if not isinstance(raw_models, list):
        raise SqlServeConfigError("serve config field 'federationModels' must be a list of model codes")
    federation_models: list[str] = []
    for item in raw_models:
        if not isinstance(item, str) or not item.strip():
            raise SqlServeConfigError("serve config field 'federationModels' must be a list of model codes")
        if item == values["model_code"]:
            raise SqlServeConfigError("serve config field 'federationModels' must not repeat the primary model")
        if item in federation_models:
            raise SqlServeConfigError("serve config field 'federationModels' must not repeat a model code")
        federation_models.append(item)
    return SqlServeConfig(
        snapshot_basis=snapshot.strip(),
        federation_models=tuple(federation_models),
        query_auth_mode=auth_mode,
        sql_query_path=sql_query_path,
        subject_scope_path=subject_scope_path.strip(),
        credential_scope_path=credential_scope_path.strip(),
        release_evidence_path=release_evidence_path.strip(),
        acceptance_subject=acceptance_subject.strip(),
        acceptance_candidate_version=acceptance_candidate_version.strip(),
        **values,
    )


def _is_sql_path(sql_path: str) -> bool:
    """Whether the configured SQL service path is a usable path on one origin."""
    import re

    return bool(re.fullmatch(r"/[A-Za-z0-9._~/-]+", sql_path)) and "//" not in sql_path


def _is_console_trial_path(sql_path: str) -> bool:
    """Whether the path addresses the console trial interface instead of the SQL service."""
    return sql_path.startswith("/v1/console/views/") or sql_path.endswith("/execute-sql")


def _is_rowset_query_path(sql_path: str) -> bool:
    """Whether the path addresses the published rowset API instead of the SQL service."""
    return sql_path.startswith("/api/v1/semantic/") and sql_path.endswith("/query")


def sources_reader_from_env() -> Callable[[str, str], dict[str, Any] | None]:
    """The sources-table row reader over the ambient DynamoDB endpoint."""
    import boto3

    table_name = os.environ.get("SOURCES_TABLE", "")
    if not table_name:
        raise SqlServeConfigError("SOURCES_TABLE is not set; cannot read source records")
    resource = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1")).Table(table_name)

    def read(namespace_id: str, source_id: str) -> dict[str, Any] | None:
        return resource.get_item(Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"}).get("Item")

    return read


def _client_from_factory_env(env_name: str) -> Any:
    """Instantiate the deployment-provided client factory (``module:callable``).

    The SQL writer needs a concrete LLM/vector client; the serve never
    imports one itself, so a deployment that names none stays down.
    """
    target = os.environ.get(env_name, "").strip()
    if not target:
        raise SqlServeConfigError(f"{env_name} is not set; the SQL writer needs a deployment-provided client")
    module_name, _, attribute = target.partition(":")
    if not module_name or not attribute:
        raise SqlServeConfigError(f"{env_name} must name a factory as 'module:callable'")
    try:
        factory = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as error:
        raise SqlServeConfigError(f"{env_name} names an unimportable factory: {type(error).__name__}") from None
    return factory()


def _admission_probe_factory(
    validator: Any,
    identity_provider_factory: Callable[[], Any],
    allowed_clients: frozenset[str],
) -> Callable[[str, str], Callable[[], None]]:
    """The default probe: re-run admission for the stashed bearer and namespace.

    Any failure — expired token, withdrawn grant, removed client — surfaces as
    an executor revocation and aborts the whole query with zero delivery.
    """

    def factory(bearer_header: str, namespace: str) -> Callable[[], None]:
        def probe() -> None:
            token = validator.validate(bearer_header)
            if allowed_clients and getattr(token, "client_id", "") not in allowed_clients:
                raise PermissionError("client_not_permitted_for_query")
            identity = identity_provider_factory().resolve(token)
            allows = getattr(identity, "allows_namespace", None)
            if callable(allows) and not allows(namespace):
                raise PermissionError("namespace_not_allowed")
            decision = build_service().require(identity.principal, _QUERY_ACTION, namespace)
            if not getattr(decision, "allowed", False):
                raise PermissionError("cedar_denied")

        return probe

    return factory


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser; every argument documents its trusted source."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"loopback bind address ({', '.join(sorted({'127.0.0.1', '::1', 'localhost'}))})",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="explicit port for the /invoke endpoint")
    parser.add_argument("--config", type=Path, required=True, help="serve configuration file (source and model)")
    parser.add_argument("--oidc-config", type=Path, help="trusted issuer/client configuration file")
    parser.add_argument("--trust-config", type=Path, help="trusted local principal configuration file")
    parser.add_argument("--test-accounts", type=Path, help="loopback fixed test credential file")
    parser.add_argument(
        "--allowed-client",
        action="append",
        default=[],
        dest="allowed_clients",
        help="azp values permitted on the /invoke route (default: " + DEFAULT_ALLOWED_CLIENT + ")",
    )
    parser.add_argument("--audit-jsonl", type=Path, default=None, help="JSONL file for sanitized audit records")
    parser.add_argument(
        "--max-workers", type=int, default=DEFAULT_MAX_WORKERS, help="bounded blocking worker pool size"
    )
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_S,
        help="per-request blocking admission timeout in seconds",
    )
    parser.add_argument(
        "--query-budget",
        type=float,
        default=DEFAULT_QUERY_BUDGET_S,
        help="entry wall-clock budget for one query, in seconds",
    )
    return parser


def select_ttl_writer(
    config: SqlServeConfig, llm: SQLWriterClient
) -> tuple[TtlWriter | ActiveTtlWriter | None, Path | None]:
    """Choose the serving source once at assembly: the ACTIVE pointer or the static manifest.

    Naming both is a configuration error, not a precedence choice; both sources
    refuse federation, since route B serves exactly one model. The second value
    is the release root that turns on the ``/ops/deploy-verify`` reader endpoint.
    """
    ttl_root = os.environ.get("COA_TTL_RELEASE_ROOT")
    ttl_path = os.environ.get("SDM_SQL_TTL_MANIFEST")
    if ttl_root is not None and ttl_path is not None:
        raise SqlServeConfigError(
            "set one TTL source: COA_TTL_RELEASE_ROOT (ACTIVE) or SDM_SQL_TTL_MANIFEST (static), not both"
        )
    if ttl_root is not None and (not Path(ttl_root).is_absolute() or config.federation_models):
        raise SqlServeConfigError("COA_TTL_RELEASE_ROOT requires an absolute path and a single model")
    if ttl_path is not None and (not Path(ttl_path).is_absolute() or config.federation_models):
        raise SqlServeConfigError("SDM_SQL_TTL_MANIFEST requires an absolute path and a single model")
    writer: TtlWriter | ActiveTtlWriter | None = (
        ActiveTtlWriter(Path(ttl_root), llm) if ttl_root else TtlWriter(Path(ttl_path), llm) if ttl_path else None
    )
    return writer, (Path(ttl_root) if ttl_root else None)


def build_sql_serve_runtime(args: argparse.Namespace) -> SqlServeApp:
    """Assemble the guarded SQL app from validated inputs (no port bound yet)."""
    host = args.host.strip().lower()
    if not is_loopback_host(host):
        raise SqlServeConfigError(f"host must be a loopback address, got {args.host!r}")
    config = load_sql_serve_config(args.config)
    requested_clients = frozenset(args.allowed_clients or [DEFAULT_ALLOWED_CLIENT])
    validator, identity_provider_factory = build_http_identity(
        oidc_config=args.oidc_config,
        trust_config=args.trust_config,
        test_accounts=args.test_accounts,
        allowed_clients=requested_clients,
    )
    sink = JsonlAuditSink(args.audit_jsonl) if args.audit_jsonl else None

    sources_reader = sources_reader_from_env()
    registry = ConnectorRegistry.from_path(config.registry_path)
    versions = VersionManifest(config.version_manifest_path)
    binding_manifest = BindingManifest(config.binding_manifest_path)
    coordinator = ActivationCoordinator(
        registry=registry,
        version_manifest=versions,
        binding_manifest=binding_manifest,
        readiness_store=ReadinessRecordStore(config.readiness_store_path),
        sources_reader=sources_reader,
    )
    entry = versions.entry(config.namespace_id, config.source_id, config.model_code)
    if entry is None:
        raise SqlServeConfigError(
            f"model {config.model_code!r} has no discovered contract; run discovery before starting the serve"
        )
    row = sources_reader(config.namespace_id, config.source_id)
    if row is None:
        raise SqlServeConfigError(
            f"source {config.source_id!r} has no sources-table record; run scan before starting the serve"
        )
    binding = resolve_source_binding(registry, config.namespace_id, row)
    resolver = SdmCredentialResolver()

    def read_active_release() -> str | None:
        record = coordinator.verify(config.namespace_id, config.source_id, config.model_code)
        return str(record["fingerprint"]["release"])

    metadata_client = SdmApiClient(
        binding.endpoint,
        bearer=(
            ServiceTokenProvider(binding.endpoint, resolver, binding.metadata_credential_ref).resolve
            if binding.published_model_codes
            else resolver.bearer_for(binding.metadata_credential_ref)
        ),
        published_model_codes=dict(binding.published_model_codes),
    )
    # EP7.1: one contract resolver for the primary and every companion model —
    # console metadata reads go to each model's trusted viewId, and the
    # approved query declaration is validated before the serve starts.
    runtime_contracts = RuntimeContractResolver(
        version_manifest=versions,
        metadata_client=metadata_client,
        namespace_id=config.namespace_id,
        source_id=config.source_id,
    )
    for code in (config.model_code, *config.federation_models):
        try:
            runtime_contracts.contract(code)
        except SdmExecutionRefused as error:
            raise SqlServeConfigError(f"model {code!r} has no usable runtime contract: {error.reason}") from None
    companion_models: list[FederatedModel] = []
    approved_tables = [str(entry["table"])]
    seen_tables = {str(entry["table"])}
    for code in config.federation_models:
        companion_entry = versions.entry(config.namespace_id, config.source_id, code)
        if companion_entry is None:
            raise SqlServeConfigError(
                f"federation model {code!r} has no discovered contract; run discovery before starting the serve"
            )
        table = str(companion_entry["table"])
        if table in seen_tables:
            raise SqlServeConfigError(
                f"models {config.model_code!r} and {code!r} share logical table {table!r}; "
                "a federated plan needs distinct logical tables"
            )
        seen_tables.add(table)
        approved_tables.append(table)

        def read_companion_release(code: str = code) -> str | None:
            record = coordinator.verify(config.namespace_id, config.source_id, code)
            return str(record["fingerprint"]["release"])

        def read_companion_candidate(code: str = code) -> Any:
            return binding_manifest.candidate(config.namespace_id, config.source_id, code)

        companion_models.append(
            FederatedModel(
                code=code,
                manifest_entry=companion_entry,
                protocol_reader=runtime_contracts.protocol_reader(code),
                activation_reader=read_companion_release,
                candidate_reader=read_companion_candidate,
            )
        )
    query_credentials = select_query_credential_provider(
        config.query_auth_mode, resolver=resolver, ref=binding.query_credential_ref, endpoint=binding.endpoint
    )
    # VS-SDM-014 — one execution route: whole approved plans are submitted to
    # the configured SQL service on the approved origin, with the EP7.3
    # credential provider resolving the query credential per submission.
    sql_client = SdmSqlClient(
        binding.endpoint,
        config.sql_query_path,
        credential_provider=query_credentials,
    )

    def build_pushdown_backend() -> Any:
        return SdmPushdownEngine(client=sql_client)

    backend_factory: Callable[[], Any] = build_pushdown_backend
    # EP8.1 — the two scope evidence stores are independent sources; both or
    # neither. A half-configured deployment would refuse every query at
    # resolution time, so the misconfiguration surfaces at startup instead.
    scope_resolver: ScopeResolver | None = None
    if config.subject_scope_path or config.credential_scope_path:
        if not config.subject_scope_path or not config.credential_scope_path:
            raise SqlServeConfigError(
                "serve config fields 'subjectScopePath' and 'credentialScopePath' must be configured together"
            )
        scope_resolver = ScopeResolver(
            subject_provider=SubjectScopeStore(Path(config.subject_scope_path)),
            credential_provider=CredentialScopeStore(Path(config.credential_scope_path)),
        )
    # EP9.2 — the release gate composes beyond the readiness re-check when the
    # deployment names an evidence store: without valid real-comparison
    # evidence the binding's normal queries stay closed. Loopback stacks that
    # name no store keep the existing semantics.
    release_gate: ReleaseEvidenceGate | None = None
    if config.release_evidence_path:
        release_gate = ReleaseEvidenceGate(ReleaseEvidenceStore(Path(config.release_evidence_path)))
    # One serving source: the engine's ACTIVE pointer (route B) or the static
    # manifest (pre-012 shape). Naming both is a configuration error, not a
    # precedence choice, so the misconfiguration surfaces at startup.
    llm = _client_from_factory_env("SDM_SQL_LLM_FACTORY")
    ttl_writer, ops_release_root = select_ttl_writer(config, llm)
    strategy = SdmSqlStrategy(
        ttl_writer=ttl_writer,
        sql_generator=None
        if ttl_writer is not None
        else SQLGenerator(
            llm_client=llm,
            vector_client=_client_from_factory_env("SDM_SQL_VECTOR_FACTORY"),
            dialect="trino",
        ),
        firewall=SQLFirewall(),
        binding=binding,
        manifest_entry=entry,
        protocol_reader=runtime_contracts.protocol_reader(config.model_code),
        snapshot_basis=config.snapshot_basis,
        probe_factory=_admission_probe_factory(validator, identity_provider_factory, requested_clients),
        activation_reader=read_active_release,
        backend_factory=backend_factory,
        scope_resolver=scope_resolver,
        federation=(
            FederatedAssembly(
                primary_candidate_reader=lambda: binding_manifest.candidate(
                    config.namespace_id, config.source_id, config.model_code
                ),
                companions=tuple(companion_models),
            )
            if companion_models
            else None
        ),
    )
    orchestrator = Orchestrator(
        metric_resolver=DeferredDependency("metric_resolver"),
        knowledge_retriever=DeferredDependency("knowledge_retriever"),
        structured_query_tier=StructuredQueryTier(strategies=[strategy]),
    )
    deps = LocalQueryServeDeps(
        validator=_AdmittedValidator(validator),
        identity_provider_factory=lambda: _AdmittedIdentityProvider(identity_provider_factory()),
        authorization_service_factory=build_service,
        orchestrator=orchestrator,
        executor=ThreadPoolExecutor(max_workers=max(1, args.max_workers), thread_name_prefix="coa-sdm-sql"),
        request_timeout_s=args.request_timeout,
        query_budget_s=max(1.0, args.query_budget),
        allowed_clients=requested_clients,
        audit_sink=sink,
    )
    return SqlServeApp(
        deps,
        allowed_hosts=loopback_allowed_hosts(host, args.port),
        coordinator=coordinator,
        source_id=config.source_id,
        model_code=config.model_code,
        approved_table=str(entry["table"]),
        model_codes=(config.model_code, *config.federation_models) if companion_models else None,
        approved_tables=tuple(approved_tables) if companion_models else None,
        release_gate=release_gate,
        acceptance_subject=config.acceptance_subject,
        acceptance_candidate_version=config.acceptance_candidate_version,
        ops_release_root=ops_release_root,
    )


def main(argv: list[str] | None = None) -> None:
    """Validate all trusted inputs, then serve /invoke on the loopback port."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        app = build_sql_serve_runtime(args)
    except Exception as exc:  # trusted configuration failures exit early
        parser.error(f"{type(exc).__name__}: {exc}")

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=args.host.strip().lower(),
            port=args.port,
            log_level="warning",
            lifespan="on",
        )
    )
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(server, "should_exit", True))
    print(f"sdm sql serve listening on http://{args.host}:{args.port}/invoke", flush=True)
    server.run()


if __name__ == "__main__":
    main()
