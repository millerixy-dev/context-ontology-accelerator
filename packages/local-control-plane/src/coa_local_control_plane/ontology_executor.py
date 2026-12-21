# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local ontology ingest executor (task 3.5).

One worker, one bounded claim at a time, on the same storage binding the
accept path uses. The state machine is the native one — ``pending → running →
completed | failed`` — extended with the independent lease the D4 evidence
demanded for restart recovery:

- a fresh claim moves a pending row to ``running`` and stamps the worker;
- a crashed worker's running row is resumed only after its lease expired;
- the terminal write is guarded by generation + owner, so a stale executor's
  late success or failure cannot land, and it clears the lease unconditionally;
- every interruption point the 3.5 acceptance lists (after the snapshot put,
  before/after the registration, before the terminal write) resumes into the
  same outcome: the snapshot is digest-identical, the registration either
  already exists (idempotent) or is created exactly once, and the terminal
  state is written exactly once.

The execution body reuses the offline governance of task 3.4 (``govern``) and
never touches the network: staged bytes → governed Turtle → immutable
snapshot (key carries the digest) → exclusive registration → terminal state.
Failed tasks release only their own ``ingesting`` placeholder, so a corrected
re-upload can win the same ontology id later. Staging objects are deleted
only after the task reaches a terminal state (the upload signature's TTL has
elapsed by then), and snapshots are never cleaned by this module.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from coa_model_runtime.graphs import parse_single_graph

from .ontology_governance import GovernanceError, govern
from .ontology_storage import (
    OntologyStorage,
    RegistrationConflictError,
    StagedObjectMismatch,
    TaskGenerationConflictError,
)

DEFAULT_LEASE_TTL_S = 300


class ExecutorError(Exception):
    """A caller-safe executor failure reason (kind mirrors the task error)."""


@dataclass(frozen=True)
class ExecutionOutcome:
    """What one run of a task did, for audit and tests."""

    job_id: str
    status: str
    registration_id: str | None
    digest: str | None
    error: str | None = None


class OntologyExecutor:
    """Claims, runs and finalizes ontology ingest tasks on the one binding."""

    def __init__(
        self,
        storage: OntologyStorage,
        *,
        worker_id: str | None = None,
        lease_ttl_s: int = DEFAULT_LEASE_TTL_S,
        now: Any | None = None,
        final_authz: Any | None = None,
    ) -> None:
        """Bind the executor to the storage and the worker identity.

        ``final_authz(job_id, namespace, ontology_id)`` runs right before the
        registration write; an exception there fails the task (the revoked
        submitter's content never registers).
        """
        self._storage = storage
        self._worker_id = worker_id or f"executor-{uuid.uuid4().hex[:8]}"
        self._lease_ttl_s = lease_ttl_s
        self._now = now or (lambda: int(time.time()))
        self._final_authz = final_authz

    # ------------------------------------------------------------------
    # Lease lifecycle

    def claim_next(self, namespace: str) -> dict[str, Any] | None:
        """Claim one pending task of the namespace, or None when none is free.

        Native rows list pending tasks oldest-first; the conditional lease
        claim makes exactly one concurrent worker win each row, and the
        pre-committed registration id is persisted with the claim.
        """
        for task in self._storage._native.list_ingest_jobs(namespace, status="pending"):
            job_id = str(task.get("job_id"))
            try:
                self._storage.claim_lease(
                    job_id,
                    namespace,
                    worker_id=self._worker_id,
                    lease_until=self._now() + self._lease_ttl_s,
                    mode="claim",
                    registration_id=uuid.uuid4().hex,
                )
            except TaskGenerationConflictError:
                continue  # another worker got this row between scan and claim
            claimed = self._storage.get_task(job_id, namespace)
            return claimed
        return None

    def resume_expired(self, namespace: str) -> dict[str, Any] | None:
        """Take over one running task whose lease has expired (restart recovery)."""
        for task in self._storage._native.list_ingest_jobs(namespace, status="running"):
            job_id = str(task.get("job_id"))
            lease_until = int(task.get("leaseUntil") or 0)
            if lease_until >= self._now():
                continue  # still owned; never take over in-flight work
            try:
                self._storage.claim_lease(
                    job_id,
                    namespace,
                    worker_id=self._worker_id,
                    lease_until=self._now() + self._lease_ttl_s,
                    mode="resume",
                    now=self._now(),
                )
            except TaskGenerationConflictError:
                continue  # lost the takeover race
            return self._storage.get_task(job_id, namespace)
        return None

    def _extend_lease(self, job_id: str, namespace: str) -> None:
        self._storage.claim_lease(
            job_id,
            namespace,
            worker_id=self._worker_id,
            lease_until=self._now() + self._lease_ttl_s,
            mode="extend",
            now=self._now(),
        )

    # ------------------------------------------------------------------
    # Execution

    def run(self, namespace: str) -> ExecutionOutcome:
        """Claim and execute one task end-to-end (single-worker convenience)."""
        task = self.claim_next(namespace)
        if task is None:
            task = self.resume_expired(namespace)
        if task is None:
            raise ExecutorError("no_task", "No claimable task in this namespace.")
        return self.execute(task, namespace)

    def execute(self, task: dict[str, Any], namespace: str) -> ExecutionOutcome:
        """Run one claimed task; every interruption resumes into the same state.

        The body is idempotent by construction: the snapshot put is
        digest-addressed, the registration is exclusive (and recognizes its
        own pre-existing success), and the terminal write is generation- and
        owner-guarded.
        """
        job_id = str(task["job_id"])
        ontology_id = str(task["ontology_id"])
        task_input = task.get("taskInput") or {}
        s3_key = task_input.get("s3Key")
        registration_id = str(task.get("registrationId") or uuid.uuid4().hex)
        digest: str | None = None

        try:
            # 1) Read the staged object and govern it (offline; 3.4 rules).
            raw = self._load_staged(s3_key, task_input.get("stagedSha256"))
            governed = govern(raw)
            digest = governed.digest

            # 2) Fix the immutable snapshot (digest-addressed key; same digest
            #    after a crash is a no-op, different content is a hard error).
            snapshot_key = OntologyStorage.snapshot_key(registration_id, digest)
            self._put_snapshot_idempotent(snapshot_key, governed.turtle, digest)

            # 3) Exclusive registration — first writer wins; a finished row
            #    makes this task lose cleanly, unless the finished row is this
            #    task's own registration (the crash-after-registration resume).
            already = self._storage.get_registration(namespace, ontology_id)
            if already is not None and already.get("status") != "ingesting":
                if already.get("registered_by_job") == job_id and already.get("parseStatus") == "loaded":
                    # The original run registered before crashing; rebuild the
                    # receipt from the row instead of re-registering.
                    registration_id = str(already.get("registrationId") or registration_id)
                    digest = str(already.get("digest") or digest or "")
                    self._storage.advance_task(
                        job_id,
                        namespace,
                        status="completed",
                        generation=int(task.get("generation") or 0),
                        expected_owner_job=str(task.get("ownerJob") or job_id),
                        result={
                            "registrationId": registration_id,
                            "digest": digest,
                            "snapshotKey": already.get("snapshotKey"),
                        },
                    )
                    return ExecutionOutcome(job_id, "completed", registration_id, digest)
                return self._finish_conflict(namespace, job_id, ontology_id, registration_id, already)

            # Final permission recheck as late as possible: revocation between
            # accept and here fails the task instead of registering content.
            if self._final_authz is not None:
                try:
                    self._final_authz(job_id, namespace, ontology_id)
                except Exception as exc:  # noqa: BLE001  any denial shape fails the task
                    return self._finish_failed(namespace, task, job_id, ontology_id, "authorization", str(exc))

            self._storage.register_exclusive(
                namespace,
                ontology_id,
                payload_tag=task_input.get("format") or "turtle",
                job_id=job_id,
                item={
                    "uri": f"local://{namespace}/{ontology_id}",
                    "parseStatus": "loaded",
                    "registrationId": registration_id,
                    "snapshotKey": snapshot_key,
                    "digest": digest,
                },
            )

            # 4) Complete the row through the native writer (drops the
            #    transient placeholder status; 3.1 lifecycle).
            self._storage._native.put_ontology_registry(
                namespace,
                ontology_id,
                {
                    "uri": f"local://{namespace}/{ontology_id}",
                    "parseStatus": "loaded",
                    "registrationId": registration_id,
                    "snapshotKey": snapshot_key,
                    "digest": digest,
                },
            )

            # 5) Terminal state: generation- and owner-guarded; releases the lease.
            from rdflib import OWL, RDF

            governed_graph = parse_single_graph(governed.turtle)
            class_count = len(set(governed_graph.subjects(RDF.type, OWL.Class)))
            self._storage.advance_task(
                job_id,
                namespace,
                status="completed",
                generation=int(task.get("generation") or 0),
                expected_owner_job=str(task.get("ownerJob") or job_id),
                result={
                    "registrationId": registration_id,
                    "digest": digest,
                    "snapshotKey": snapshot_key,
                    "classCount": class_count,
                },
            )
            self._cleanup_staging(s3_key)
            return ExecutionOutcome(job_id, "completed", registration_id, digest)
        except GovernanceError as error:
            return self._finish_failed(namespace, task, job_id, ontology_id, error.kind, str(error))
        except (StagedObjectMismatch, ExecutorError) as error:
            kind = getattr(error, "kind", None) or "content_mismatch"
            return self._finish_failed(namespace, task, job_id, ontology_id, kind, str(error))
        except RegistrationConflictError as error:
            return self._finish_failed(namespace, task, job_id, ontology_id, "registration_conflict", str(error))
        except TaskGenerationConflictError:
            # A stale executor (old generation, lost lease or post-terminal
            # callback): its write must not land, and the task stays as the
            # winner left it.
            raise

    # ------------------------------------------------------------------
    # Interruption-tolerant helpers

    def _load_staged(self, s3_key: Any, expected_sha256: Any) -> str:
        """The staged bytes, digest-verified against the accept-time value.

        Staging objects are only cleaned after a terminal state, so a running
        task's object is always there; anything else is a fail-closed error.
        """
        if not s3_key or not isinstance(s3_key, str):
            raise ExecutorError("bad_input", "The task row carries no staged object key.")
        if not expected_sha256 or not isinstance(expected_sha256, str):
            raise ExecutorError("bad_input", "The task row carries no staged digest to verify against.")
        return self._storage.load_staged_object(s3_key, expected_sha256=expected_sha256)

    def _put_snapshot_idempotent(self, snapshot_key: str, content: str, digest: str) -> None:
        try:
            self._storage.put_snapshot(snapshot_key, content=content, expected_digest=digest)
            return
        except RegistrationConflictError:
            stored = self._storage.get_snapshot(snapshot_key)
            if stored == content:
                return  # the crash-after-snapshot-put resume path
            raise StagedObjectMismatch(
                f"snapshot {snapshot_key!r} exists with different content than task digest {digest}"
            ) from None

    def _finish_conflict(
        self,
        namespace: str,
        job_id: str,
        ontology_id: str,
        registration_id: str,
        existing: dict[str, Any],
    ) -> ExecutionOutcome:
        """Lose cleanly to an already-finished row: failed with the conflict reason."""
        winner = existing.get("registered_by_job")
        return self._finish_failed(
            namespace,
            self._storage.get_task(job_id, namespace) or {},
            job_id,
            ontology_id,
            "registration_conflict",
            f"ontology {ontology_id!r} was already registered by {winner!r}",
        )

    def _finish_failed(
        self,
        namespace: str,
        task: dict[str, Any],
        job_id: str,
        ontology_id: str,
        kind: str,
        message: str,
    ) -> ExecutionOutcome:
        """Write the failed terminal state and release only our own placeholder."""
        try:
            self._storage.advance_task(
                job_id,
                namespace,
                status="failed",
                generation=int(task.get("generation") or 0) if task else None,
                expected_owner_job=str(task.get("ownerJob")) if task and task.get("ownerJob") else None,
                error=f"{kind}: {message}",
            )
        except TaskGenerationConflictError:
            # Cannot finalize (stale executor): leave the row as the winner left it.
            raise
        # The placeholder only releases when it is still ours; a finished row
        # (another task won) is never touched.
        self._storage.release_own_placeholder(namespace, ontology_id, job_id=job_id)
        return ExecutionOutcome(job_id, "failed", None, None, error=f"{kind}: {message}")

    def _cleanup_staging(self, s3_key: Any) -> None:
        """Delete the staged object once the task is terminal; snapshots stay."""
        if not s3_key or not isinstance(s3_key, str):
            return
        self._storage._s3.delete_object(Bucket=self._storage.binding.bucket, Key=s3_key)
