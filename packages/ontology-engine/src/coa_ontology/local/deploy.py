# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Release deployment: load every graph, verify per graph, then switch conditionally.

Design steps 3-4 ("装载" and "核验与切换"): a release's complete manifest is loaded
into an **empty isolated candidate slot**, including the graphs that did not
change. The candidate only becomes ACTIVE when all of the following hold:

* the default graph is empty (``unionDefaultGraph`` is off on both slots);
* the named-graph set on the slot is exactly the manifest's set;
* every graph reads back isomorphic to its snapshot revision.

Serialization order may differ — isomorphism is the test, not byte equality. A
missing graph, a residual extra graph, a dropped property, or a merged triple set
whose triples sit in the wrong graph all block the switch. Only after the
candidate passes is its write surface sealed and the SQLite pointer moved with a
conditional update, so an interruption or a concurrent switch leaves the previous
deployment in place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from rdflib.compare import isomorphic

from .artifacts import LocalArtifacts
from .control import LocalControl, ReleaseGraphRecord
from .graphs import parse_single_graph
from .jena import JenaGraphAdapter

log = logging.getLogger(__name__)

ONTOLOGY_FILE = "ontology.ttl"


class DeploymentVerificationError(Exception):
    """The candidate slot did not match the release manifest; the switch is refused."""

    def __init__(self, failures: list[str]) -> None:
        """Record every verification failure so the operator can locate them all.

        Args:
            failures: human-readable descriptions, one per failed check.
        """
        self.failures = list(failures)
        super().__init__("; ".join(self.failures))


class DeploymentConflictError(Exception):
    """The conditional switch failed; the previous deployment stays in place."""


class DeploymentRefusedError(Exception):
    """The deployment was refused before anything was written to the candidate slot."""


@dataclass(frozen=True)
class DeploymentResult:
    """Outcome of one successful deployment."""

    domain_key: str
    release: str
    update_seq: int
    dataset: str
    read_endpoint: str
    graphs_loaded: tuple[str, ...]


@dataclass
class VerificationReport:
    """What the candidate slot was checked against, and what failed.

    Attributes:
        domain_key: the business domain.
        release: the release being verified.
        expected_graphs: graph IRIs the manifest lists.
        actual_graphs: graph IRIs the slot actually holds.
        default_graph_empty: whether the default graph held no triple.
        isomorphic: per graph IRI, whether the read-back matched its snapshot.
        failures: every failed check; empty when the candidate may be switched in.
    """

    domain_key: str
    release: str
    expected_graphs: tuple[str, ...] = ()
    actual_graphs: tuple[str, ...] = ()
    default_graph_empty: bool = True
    isomorphic: dict[str, bool] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True when no check failed."""
        return not self.failures


class ReleaseDeployer:
    """Loads a registered release into a candidate slot and switches it in."""

    def __init__(self, control: LocalControl, artifacts: LocalArtifacts) -> None:
        """Bind a deployer to one state directory's control store and artifact store.

        Args:
            control: the SQLite control library.
            artifacts: the immutable revision and manifest store.
        """
        self._control = control
        self._artifacts = artifacts

    # ── loading ───────────────────────────────────────────────────────────────

    def load_release(self, domain_key: str, release: str, candidate: JenaGraphAdapter) -> tuple[str, ...]:
        """PUT every graph of a release into the candidate slot, replacing each one.

        The manifest is verified first, so a tampered or incomplete release never
        reaches the slot. Every graph is loaded, including the ones a new release
        did not change: the candidate must hold the complete release on its own.

        Args:
            domain_key: registered local domain key.
            release: the registered release to load.
            candidate: adapter bound to the empty candidate slot.

        Returns:
            The graph IRIs that were loaded, in manifest order.

        Raises:
            ManifestIncompleteError / ManifestTamperedError: the release is not
                usable, so nothing was written.
        """
        self._artifacts.verify_release(domain_key, release)
        entries = self._control.release_graphs(domain_key, release)
        loaded: list[str] = []
        for entry in entries:
            turtle = self._artifacts.read_revision_file(domain_key, entry.ontology_id, entry.revision, ONTOLOGY_FILE)
            if turtle is None:
                raise DeploymentVerificationError(
                    [f"Revision {entry.ontology_id}/{entry.revision} has no {ONTOLOGY_FILE}"]
                )
            candidate.load_turtle(entry.ontology_id, turtle)
            loaded.append(entry.graph_iri)
        log.info("loaded release %s of %s: %d graphs", release, domain_key, len(loaded))
        return tuple(loaded)

    # ── verification ──────────────────────────────────────────────────────────

    def verify_candidate(self, domain_key: str, release: str, candidate: JenaGraphAdapter) -> VerificationReport:
        """Check the candidate slot against the release manifest, collecting every failure.

        Checks the default graph is empty, the named-graph set matches the
        manifest exactly, and each graph reads back isomorphic to its snapshot.

        Args:
            domain_key: registered local domain key.
            release: the release the candidate should hold.
            candidate: adapter bound to the candidate slot.

        Returns:
            A report whose ``failures`` list is empty only when the switch may proceed.
        """
        entries = self._control.release_graphs(domain_key, release)
        expected = tuple(entry.graph_iri for entry in entries)
        report = VerificationReport(domain_key=domain_key, release=release, expected_graphs=expected)

        report.default_graph_empty = candidate.default_graph_is_empty()
        if not report.default_graph_empty:
            report.failures.append("default graph is not empty; unionDefaultGraph must stay off")

        actual = tuple(candidate.named_graphs())
        report.actual_graphs = actual
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        for graph_iri in missing:
            report.failures.append(f"graph {graph_iri} is missing from the candidate slot")
        for graph_iri in extra:
            report.failures.append(f"graph {graph_iri} is present on the candidate but not in the manifest")

        for entry in entries:
            if entry.graph_iri in missing:
                continue
            report.isomorphic[entry.graph_iri] = self._graph_matches_snapshot(domain_key, entry, candidate)
            if not report.isomorphic[entry.graph_iri]:
                report.failures.append(
                    f"graph {entry.graph_iri} does not read back isomorphic to {entry.ontology_id}/{entry.revision}"
                )

        return report

    def _graph_matches_snapshot(self, domain_key: str, entry: ReleaseGraphRecord, candidate: JenaGraphAdapter) -> bool:
        """Compare one slot graph with its snapshot revision by isomorphism."""
        snapshot = self._artifacts.read_revision_file(domain_key, entry.ontology_id, entry.revision, ONTOLOGY_FILE)
        read_back = candidate.get_graph_turtle(entry.ontology_id)
        if snapshot is None or read_back is None:
            return False
        return isomorphic(parse_single_graph(snapshot), parse_single_graph(read_back))

    # ── switching ─────────────────────────────────────────────────────────────

    def _require_deployable(self, domain_key: str, release: str, operator: str) -> None:
        """Refuse a release that may not become ACTIVE, before anything is written.

        A release must be registered in this domain and must not be retired, and
        the operator must be authorized. Every check runs before the first write,
        so a refused deployment leaves the candidate slot untouched.

        Raises:
            UnauthorizedOperatorError: the operator may not mutate the control library.
            UnknownReleaseError: the release is not registered in this domain.
            DeploymentRefusedError: the release was retired.
        """
        self._control.require_admin(operator)
        self._control.release_graphs(domain_key, release)  # raises UnknownReleaseError
        if self._control.is_retired(domain_key, release):
            raise DeploymentRefusedError(f"Release {release!r} of {domain_key!r} is retired and may not become ACTIVE")

    def _require_isolated_slot(self, domain_key: str, dataset: str) -> None:
        """Refuse a candidate that reuses the dataset currently serving the domain.

        Design step 6: the slot a request may still be reading must not be
        reused as the candidate. A rollback or a rebuild therefore needs a
        different dataset identifier than the ACTIVE deployment's.
        """
        current = self._control.current_deployment(domain_key)
        if current is not None and current.dataset == dataset:
            raise DeploymentRefusedError(
                f"Dataset {dataset!r} currently serves {domain_key!r}; the candidate must be an isolated slot"
            )

    def _switch(
        self,
        domain_key: str,
        release: str,
        candidate: JenaGraphAdapter,
        *,
        operator: str,
        dataset: str,
        read_endpoint: str,
        expected_seq: int,
    ) -> DeploymentResult:
        """Load, verify, seal the candidate, then conditionally move the pointer."""
        loaded = self.load_release(domain_key, release, candidate)
        report = self.verify_candidate(domain_key, release, candidate)
        if not report.passed:
            raise DeploymentVerificationError(report.failures)

        # Seal before the pointer moves: nothing may write to the candidate
        # between verification and the switch.
        candidate.seal()

        try:
            new_seq = self._control.set_active(
                domain_key,
                release,
                expected_seq=expected_seq,
                operator=operator,
                dataset=dataset,
                read_endpoint=read_endpoint,
            )
        except Exception as exc:
            raise DeploymentConflictError(f"Conditional switch to {release!r} failed: {exc}") from exc

        log.info("deployed %s of %s as seq %d on %s", release, domain_key, new_seq, dataset)
        return DeploymentResult(
            domain_key=domain_key,
            release=release,
            update_seq=new_seq,
            dataset=dataset,
            read_endpoint=read_endpoint,
            graphs_loaded=loaded,
        )

    def deploy(
        self,
        domain_key: str,
        release: str,
        candidate: JenaGraphAdapter,
        *,
        operator: str,
        dataset: str,
        read_endpoint: str,
        expected_seq: int,
    ) -> DeploymentResult:
        """Load a release into the candidate, verify it, then conditionally switch the pointer.

        The pointer moves only after verification passes. A verification failure
        raises before any control write, so the previous deployment, its sequence
        and its history are untouched.

        Args:
            domain_key: registered local domain key.
            release: the registered release to deploy.
            candidate: adapter bound to the empty candidate slot.
            operator: authorized administrator performing the deployment.
            dataset: identifier of the dataset the release was loaded into.
            read_endpoint: reference to the read-only endpoint serving that dataset.
            expected_seq: the update sequence the caller believes is current.

        Returns:
            The deployment outcome, including the new update sequence.

        Raises:
            UnauthorizedOperatorError: the operator may not mutate the control library.
            UnknownReleaseError: the release is not registered in this domain.
            DeploymentRefusedError: the release was retired. Nothing was written.
            DeploymentVerificationError: the candidate did not match the manifest.
                Nothing was switched.
            DeploymentConflictError: the conditional update failed. The previous
                deployment stays in place.
        """
        self._require_deployable(domain_key, release, operator)
        return self._switch(
            domain_key,
            release,
            candidate,
            operator=operator,
            dataset=dataset,
            read_endpoint=read_endpoint,
            expected_seq=expected_seq,
        )

    def rollback(
        self,
        domain_key: str,
        release: str,
        candidate: JenaGraphAdapter,
        *,
        operator: str,
        dataset: str,
        read_endpoint: str,
        expected_seq: int,
    ) -> DeploymentResult:
        """Roll the whole domain back to an earlier release.

        A rollback is a whole-version switch, not a partial restore: the target
        release's complete manifest is loaded into an isolated candidate, every
        graph is verified against its snapshot, and only then does the pointer
        move. The slot currently serving the domain is never reused as the
        candidate, so an in-flight request keeps reading the version it started
        with.

        Args:
            domain_key: registered local domain key.
            release: the earlier registered release to return to.
            candidate: adapter bound to an isolated candidate slot.
            operator: authorized administrator performing the rollback.
            dataset: identifier of the isolated dataset the release is loaded into.
            read_endpoint: reference to the read-only endpoint serving that dataset.
            expected_seq: the update sequence the caller believes is current.

        Returns:
            The deployment outcome, including the new update sequence.

        Raises:
            UnauthorizedOperatorError: the operator may not mutate the control library.
            UnknownReleaseError: the release is not registered in this domain, so
                a cross-domain rollback is refused.
            DeploymentRefusedError: the release was retired, or the candidate
                reuses the dataset currently serving the domain. Nothing was written.
            DeploymentVerificationError: the candidate did not match the manifest.
            DeploymentConflictError: the conditional update failed.
        """
        self._require_deployable(domain_key, release, operator)
        self._require_isolated_slot(domain_key, dataset)
        return self._switch(
            domain_key,
            release,
            candidate,
            operator=operator,
            dataset=dataset,
            read_endpoint=read_endpoint,
            expected_seq=expected_seq,
        )

    def rebuild(
        self,
        domain_key: str,
        release: str,
        candidate: JenaGraphAdapter,
        *,
        operator: str,
        dataset: str,
        read_endpoint: str,
        expected_seq: int,
    ) -> DeploymentResult:
        """Rebuild one release from its complete snapshots into an empty isolated slot.

        Used when the online data is damaged or the old slot was reclaimed: the
        release's full revisions are loaded again, verified per graph and only
        then switched in. The candidate must be empty before loading, so a
        rebuild can never inherit content from whatever the slot held before.

        Args:
            domain_key: registered local domain key.
            release: the registered release to rebuild.
            candidate: adapter bound to an empty isolated slot.
            operator: authorized administrator performing the rebuild.
            dataset: identifier of the isolated dataset.
            read_endpoint: reference to the read-only endpoint serving that dataset.
            expected_seq: the update sequence the caller believes is current.

        Returns:
            The deployment outcome, including the new update sequence.

        Raises:
            UnauthorizedOperatorError: the operator may not mutate the control library.
            UnknownReleaseError: the release is not registered in this domain.
            DeploymentRefusedError: the release was retired, the candidate reuses
                the serving dataset, or the candidate slot is not empty.
            DeploymentVerificationError: the rebuilt candidate did not match the manifest.
            DeploymentConflictError: the conditional update failed.
        """
        self._require_deployable(domain_key, release, operator)
        self._require_isolated_slot(domain_key, dataset)
        residual = tuple(candidate.named_graphs())
        if residual or not candidate.default_graph_is_empty():
            raise DeploymentRefusedError(
                f"Rebuild needs an empty isolated slot; {dataset!r} still holds "
                f"{len(residual)} named graph(s) or default-graph triples"
            )
        return self._switch(
            domain_key,
            release,
            candidate,
            operator=operator,
            dataset=dataset,
            read_endpoint=read_endpoint,
            expected_seq=expected_seq,
        )


def resolve_read_endpoint(base_url: str, service: str = "coa") -> str:
    """Return the read-only query endpoint reference for one slot."""
    return f"{base_url.rstrip('/')}/{service}/query"


__all__ = [
    "ONTOLOGY_FILE",
    "DeploymentConflictError",
    "DeploymentRefusedError",
    "DeploymentResult",
    "DeploymentVerificationError",
    "ReleaseDeployer",
    "VerificationReport",
    "resolve_read_endpoint",
]
