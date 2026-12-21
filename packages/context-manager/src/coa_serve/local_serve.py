# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local assembly of the verified model and the minimal query rules.

The native serve entry builds its dependencies for a cloud deployment; a local
deployment assembles the same contracts from an operator-written configuration
file instead (design.md §A2). This module is the assembly seam, not a second
implementation: it constructs the existing :class:`ModelReader` and
:class:`TrustedQueryAuthorizationProvider` from validated config and returns
them to the caller — no native entry point, processor or default route learns
about local mode.

Everything here fails closed. A configuration file that cannot be parsed, a
rule file that does not validate, or a graph target without its password
environment all disable the query path at assembly time rather than at query
time. Passwords never appear in config: targets name a password *environment
variable*, and the credential lookup stays with the executor.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
from coa_model_runtime import ReadOnlyProof, load_registry
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel

from .tier2.cypher.authorization import TrustedQueryAuthorizationProvider, load_grants
from .tier2.cypher.bound_executor import BoundNeo4jExecutor, BoundRequest
from .tier2.cypher.executor import ExecutionTicket
from .tier2.cypher.model_reader import ModelReader
from .tier2.cypher.verified_executor import ExpectedBinding, VerifiedNeo4jExecutor

if TYPE_CHECKING:
    from .orchestrator import Orchestrator
    from .tier1.metric_resolver import MetricResolver
    from .tier3.knowledge_retriever import KnowledgeRetriever


class LocalAssemblyError(Exception):
    """The local query assembly is misconfigured and must not start.

    Carries the config field that failed so the operator can fix the file;
    the message never contains file *contents*.
    """

    def __init__(self, field: str, reason: str):
        """Record which trusted input failed and why."""
        self.field = field
        super().__init__(f"{field}: {reason}")


class LocalQueryConfigModel(BaseModel):
    """The validated shape of the operator's local query configuration file."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    state_dir: Path
    query_sources: dict[str, str]
    registry_path: Path
    grants_path: Path
    # The two read-only registrations the formal executor gates on. Optional in
    # the schema so a rehearsal-only assembly (reader + rules) stays valid; the
    # formal executor refuses to build without both (design.md §A4).
    activation_proof_path: Path | None = None
    query_proof_path: Path | None = None


@dataclass(frozen=True)
class LocalQueryConfig:
    """One assembled local query configuration: paths and the domain-to-source map."""

    state_dir: Path
    query_sources: dict[str, str]
    registry_path: Path
    grants_path: Path
    activation_proof_path: Path | None = None
    query_proof_path: Path | None = None


def load_local_query_config(path: Path) -> LocalQueryConfig:
    """Read and validate the operator's local query configuration file.

    Raises:
        LocalAssemblyError: The file is missing, unparsable or carries fields
            outside the contract — the query path stays off rather than half-on.
    """
    try:
        payload = json.loads(Path(path).read_bytes())
    except OSError as error:
        raise LocalAssemblyError("config", f"unreadable:{type(error).__name__}") from None
    except ValueError as error:
        raise LocalAssemblyError("config", f"unparsable:{type(error).__name__}") from None
    try:
        model = LocalQueryConfigModel.model_validate(payload)
    except ValidationError as error:
        raise LocalAssemblyError("config", f"invalid:{error.errors()[0]['loc'][0]}") from None
    if not model.state_dir.is_dir():
        raise LocalAssemblyError("stateDir", "not_a_directory")
    return LocalQueryConfig(
        state_dir=model.state_dir,
        query_sources=dict(model.query_sources),
        registry_path=model.registry_path,
        grants_path=model.grants_path,
        activation_proof_path=model.activation_proof_path,
        query_proof_path=model.query_proof_path,
    )


def build_model_reader(config: LocalQueryConfig, *, probe_transport: httpx.BaseTransport | None = None) -> ModelReader:
    """Assemble the existing ModelReader from the local configuration.

    The graph registry is the operator-approved target list (no credentials);
    the declaration probe transport is injectable so local tests never leave
    the process while production uses the real endpoint.

    Raises:
        LocalAssemblyError: The registry file is missing or does not validate.
    """
    try:
        registry = load_registry(config.registry_path)
    except FileNotFoundError:
        raise LocalAssemblyError("registryPath", "missing") from None
    except (ValidationError, OSError) as error:
        raise LocalAssemblyError("registryPath", f"invalid:{type(error).__name__}") from None
    return ModelReader(
        state_dir=config.state_dir,
        query_sources=config.query_sources,
        registry=registry,
        probe_transport=probe_transport,
    )


def build_query_authorization(
    config: LocalQueryConfig,
    *,
    clock: Any | None = None,
) -> TrustedQueryAuthorizationProvider:
    """Assemble the deployment authorization over a versioned rule file.

    The rules callable re-reads and re-validates the file on every check, so a
    deployed revision bump takes effect without a restart and a file that
    becomes unreadable closes the path instead of serving stale rules.

    Raises:
        LocalAssemblyError: The rule file is missing at assembly time.
    """
    grants_path = config.grants_path
    if not grants_path.is_file():
        raise LocalAssemblyError("grantsPath", "missing")
    # The file is validated once here so a malformed rule list stops startup;
    # the provider then re-reads per check for version updates, and a file
    # that becomes unreadable later closes the path at query time.
    try:
        load_grants(grants_path)
    except ValueError as error:
        raise LocalAssemblyError("grantsPath", f"invalid:{type(error).__name__}") from None
    return TrustedQueryAuthorizationProvider(rules=lambda: load_grants(grants_path), clock=clock)


# ── A4: the formal executor and the local orchestrator assembly ──────────────


def _load_proof(path: Path | None, field: str) -> ReadOnlyProof:
    """Read one operator-supplied read-only proof file, failing closed."""
    if path is None:
        raise LocalAssemblyError(field, "missing")
    if not path.is_file():
        raise LocalAssemblyError(field, "not_a_file")
    try:
        return ReadOnlyProof.model_validate_json(path.read_bytes())
    except (ValidationError, OSError, ValueError) as error:
        raise LocalAssemblyError(field, f"invalid:{type(error).__name__}") from None


def build_query_executor(
    config: LocalQueryConfig,
    *,
    clock: Any | None = None,
    credentials: Any | None = None,
    audit_sink: Any | None = None,
    driver_factory: Any | None = None,
    driver_available: Any | None = None,
) -> VerifiedNeo4jExecutor:
    """Assemble the formal executor behind its two read-only registrations.

    The activation and query proofs are operator-supplied deployment artifacts
    (design.md §A4); a configuration that does not name both files never
    reaches a running query path. Everything the proofs claim is re-validated
    per request inside the executor — assembly only refuses to start without
    them.

    Raises:
        LocalAssemblyError: A proof file is missing, unreadable or invalid.
    """
    activation = _load_proof(config.activation_proof_path, "activationProofPath")
    query = _load_proof(config.query_proof_path, "queryProofPath")
    return VerifiedNeo4jExecutor(
        control_db=config.state_dir / "control.sqlite3",
        activation_proof=activation,
        query_proof=query,
        credentials=credentials if credentials is not None else os.environ.get,
        clock=clock,
        audit_sink=audit_sink,
        driver_factory=driver_factory,
        driver_available=driver_available,
    )


def bound_executor_factory(executor: VerifiedNeo4jExecutor) -> Any:
    """Build the per-request executor factory the CypherStrategy wires in.

    The strategy reads one verified model, then asks this factory for the
    executor bound to exactly that snapshot (design.md §A4): the request-level
    adapter freezes the model's binding identity and hands every read to the
    formal executor's controlled entry. The placeholder ticket is replaced by
    the strategy's own per-request ticket at execution time.
    """

    def factory(model: Any) -> BoundNeo4jExecutor:
        return BoundNeo4jExecutor(
            executor=executor,
            request=BoundRequest(
                domain=model.domain,
                graph_source=model.graph_source,
                expected=ExpectedBinding.from_model(model),
                ticket=ExecutionTicket(request_id="", subject_digest=""),
            ),
        )

    return factory


class DeferredDependency:
    """The stand-in for an orchestrator dependency the explicit path never calls.

    The orchestrator requires a metric resolver and a knowledge retriever, but
    a pinned ``nl_to_cypher`` request terminates in Tier 2 before either tier
    runs (design.md §A2): constructing the real ones would drag in the cloud
    clients the local deployment deliberately isolates. Every attribute access
    is recorded and raises, so an accidental engagement is loud and testable.
    """

    def __init__(self, name: str):
        """Name the dependency this stand-in replaces."""
        self._name = name
        self.touches: list[str] = []

    def __getattr__(self, attribute: str) -> Any:
        """Record and refuse any use; the explicit Cypher path must not touch this."""
        self.touches.append(attribute)
        raise RuntimeError(f"{self._name} is not available on the local explicit Cypher path (touched: {attribute})")


def build_orchestrator(
    config: LocalQueryConfig,
    *,
    model_reader: ModelReader,
    authorization: TrustedQueryAuthorizationProvider,
    executor: Any | None = None,
    executor_factory: Any | None = None,
    column_types: dict[str, type] | None = None,
) -> Orchestrator:
    """Assemble the existing orchestrator over the single local Cypher strategy.

    Reuses today's orchestrator, tier machinery and termination semantics
    unchanged; the only strategies registered are the one Cypher strategy, so
    the explicit pinned path is the only reachable resolution. The metric
    resolver and knowledge retriever are deferred stand-ins — the explicit path
    never calls them, and any touch raises with a recorded access.

    One of ``executor`` (a fixed read-only executor) or ``executor_factory``
    (the formal per-snapshot binding) must be wired.
    """
    from .orchestrator import Orchestrator
    from .tier2.cypher.strategy import CypherStrategy
    from .tier2.strategy import StructuredQueryTier

    strategy = CypherStrategy(
        model_reader=model_reader,
        authorization=authorization,
        executor=executor,
        executor_factory=executor_factory,
        column_types=column_types,
    )
    return Orchestrator(
        metric_resolver=cast("MetricResolver", DeferredDependency("metric_resolver")),
        knowledge_retriever=cast("KnowledgeRetriever", DeferredDependency("knowledge_retriever")),
        structured_query_tier=StructuredQueryTier(strategies=[strategy]),
    )
