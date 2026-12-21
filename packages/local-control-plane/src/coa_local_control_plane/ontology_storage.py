# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The single storage binding for local ontology registration, tasks and intents.

Per the 1.7 evidence (docs/architecture/authorization/vs-ontology-01-storage-
validation.md): the native Registry, IngestJob and IdempotencyStore paths are
reused directly against the one ExtendDB endpoint the CLI installs before any
import; the three gaps the evidence confirmed — registration exclusivity, task
generation and single-consume upload intents — are closed by the D4-validated
conditional writes on the same table. There is no runtime re-binding, no
dual write and no fallback store.

The S3-compatible bucket separates temporary staging uploads from immutable
registration snapshots by key prefix; snapshots are written once (conditional
put) and verified against their digest before a registration completes.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

STAGING_PREFIX = "ontology-uploads"  # native structure: {prefix}/{UUID}/{uploadId}/{filename}
SNAPSHOT_PREFIX = "ontology-snapshots"  # immutable: {prefix}/{registrationId}/{digest}.ttl
INTENT_SK = "INTENT"  # upload-intent rows live in the same table as tasks

_REGISTRY_PLACEHOLDER_STATUS = "ingesting"
_TASK_TERMINAL_STATES = {"completed", "failed"}


def _error_code(exc: Exception) -> str | None:
    """The botocore error code of a client exception (or None)."""
    response = getattr(exc, "response", None) or {}
    return (response.get("Error") or {}).get("Code")


class RegistrationConflictError(Exception):
    """Another task won the exclusive registration for this ontology id."""


class TaskGenerationConflictError(Exception):
    """A stale executor (old generation or no longer the owner) tried to advance the task."""


class IntentError(Exception):
    """The upload intent is missing, already consumed or does not match the request."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which caller-safe reason applies ("missing"/"consumed"/"mismatched")."""
        super().__init__(message)
        self.kind = kind  # "missing" | "consumed" | "mismatched"


class StagedObjectMismatch(Exception):
    """The staged object's bytes do not match the digest the intent captured."""


@dataclass(frozen=True)
class StorageBinding:
    """The one storage binding, snapshotted at construction for audit."""

    table: str
    region: str
    endpoint_env: str | None
    idempotency_table: str
    bucket: str


class OntologyStorage:
    """Binds the native stores once from the process environment.

    Construction happens after the CLI has installed the controlled endpoint
    environment. The binding is captured immutably; nothing on this class can
    repoint a table, a bucket or an endpoint afterwards.
    """

    def __init__(self, *, bucket: str | None = None) -> None:
        """Bind from env: native table (registry+tasks+intents), idempotency table, bucket."""
        from coa_common.aws_config import sync_boto_config
        from coa_common.idempotency import IdempotencyStore
        from coa_common.s3 import regional_s3_client

        # The native module is imported here, after the endpoint install, so
        # its module-level table/region constants read the controlled env.
        from coa_ontology import dynamo_store as native

        self._native = native
        self._idempotency = IdempotencyStore(os.environ["IDEMPOTENCY_TABLE"])
        self._bucket = bucket or native.resolve_ontology_bucket()
        region = native.REGION
        self.binding = StorageBinding(
            table=native.TABLE_NAME,
            region=region,
            endpoint_env=os.environ.get("AWS_ENDPOINT_URL_DYNAMODB"),
            idempotency_table=os.environ["IDEMPOTENCY_TABLE"],
            bucket=self._bucket,
        )
        sync_boto_config()
        # Presigned PUTs must use SigV4: the browser sends If-None-Match and a
        # Content-Type that a SigV2 signature would not bind, and the 1.8
        # SeaweedFS validation pinned this exact client configuration.
        self._s3 = regional_s3_client(region)

    def _table(self) -> Any:
        """The native module's boto3 table (same binding, same endpoint)."""
        return self._native._get_table()

    def _put_task_item(self, item: dict[str, Any]) -> None:
        """One plain put of a task row through the native table binding."""
        self._table().put_item(Item=item)

    # ------------------------------------------------------------------
    # Registry: exclusive registration (D4-validated conditional write)

    def get_registration(self, namespace: str, ontology_id: str) -> dict[str, Any] | None:
        """The native strong read of one registry row (or its placeholder)."""
        return self._native.get_ontology_registry(namespace, ontology_id)

    def register_exclusive(
        self,
        namespace: str,
        ontology_id: str,
        *,
        payload_tag: str,
        job_id: str,
        item: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """First successful writer wins; an existing completed row is never overwritten.

        The condition mirrors the D4 evidence: the row may only be created, or
        overwritten while it is still this task's ``ingesting`` placeholder.
        A finished row (native CLI data included) makes the caller lose with
        :class:`RegistrationConflictError` and leaves the row untouched.
        """
        record = dict(item or {})
        record.setdefault("payload_tag", payload_tag)
        record.setdefault("status", _REGISTRY_PLACEHOLDER_STATUS)
        record["registered_by_job"] = job_id
        try:
            self._table().put_item(
                Item=self._registry_item(namespace, ontology_id, record),
                # Only create, or overwrite while the row is still *this task's*
                # ``ingesting`` placeholder. Another task cannot steal the
                # placeholder by overwriting ``registered_by_job``.
                ConditionExpression="attribute_not_exists(PK) OR (#st = :ing AND #rj = :job)",
                ExpressionAttributeNames={"#st": "status", "#rj": "registered_by_job"},
                ExpressionAttributeValues={":ing": _REGISTRY_PLACEHOLDER_STATUS, ":job": job_id},
            )
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                raise RegistrationConflictError(
                    f"ontology {ontology_id!r} in namespace {namespace} is already registered"
                ) from exc
            raise
        return record

    def _registry_item(self, namespace: str, ontology_id: str, record: dict[str, Any]) -> dict[str, Any]:
        """The registry row layout, identical to the native writer's keys."""
        item = dict(record)
        item["PK"] = self._native._namespace_pk(namespace)
        item["SK"] = self._native._ontology_sk(ontology_id)
        return item

    def release_own_placeholder(self, namespace: str, ontology_id: str, *, job_id: str) -> bool:
        """Delete the ``ingesting`` placeholder this task owns (failure cleanup).

        A finished row (native CLI data or another task's success) is never
        touched. Returns True when the placeholder was deleted, so the same
        ontology id can be retried with corrected content.
        """
        key = {"PK": self._native._namespace_pk(namespace), "SK": self._native._ontology_sk(ontology_id)}
        try:
            self._table().delete_item(
                Key=key,
                ConditionExpression="#st = :ing AND #rj = :job",
                ExpressionAttributeNames={"#st": "status", "#rj": "registered_by_job"},
                ExpressionAttributeValues={":ing": _REGISTRY_PLACEHOLDER_STATUS, ":job": job_id},
            )
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # Tasks: native rows, D4-validated conditional advancement

    def put_task(
        self,
        job_id: str,
        namespace: str,
        ontology_id: str,
        *,
        generation: int = 0,
        owner_job: str | None = None,
        task_input: dict[str, Any] | None = None,
    ) -> None:
        """Create the task placeholder with the D4 concurrency fields.

        The row keeps the native ``#INGESTJOB#`` layout; ``generation`` and
        ``ownerJob`` are the attributes the conditional advancement guards on.
        ``task_input`` carries the execution inputs (staged object key, format,
        title) the executor reads back on recovery.
        """
        now = datetime.now(UTC).isoformat()
        item: dict[str, Any] = {
            "PK": self._native._ingest_job_pk(namespace, job_id),
            "SK": "STATUS",
            "job_id": job_id,
            "namespace": namespace,
            "ontology_id": ontology_id,
            "status": "pending",
            "error": None,
            "result": None,
            "created_at": now,
            "updated_at": now,
            "generation": generation,
            "ownerJob": owner_job or job_id,
            # The independent task lease: empty until a worker claims the row.
            "leaseOwner": None,
            "leaseUntil": 0,
        }
        if task_input:
            item["taskInput"] = task_input
        self._put_task_item(item)

    def claim_lease(
        self,
        job_id: str,
        namespace: str,
        *,
        worker_id: str,
        lease_until: int,
        mode: str,
        now: int = 0,
        registration_id: str | None = None,
        pk: str | None = None,
    ) -> None:
        """Atomically claim or recover the independent task lease.

        ``mode`` selects the check-and-set, all in one conditional
        ``update_item``:

        - ``"claim"`` — a pending row, empty lease: move it to ``running`` and
          stamp this worker (the accept→run handoff and concurrent workers);
        - ``"resume"`` — a running row whose lease has expired: take it over
          (restart recovery; ``now`` decides expiry);
        - ``"extend"`` — a running row this worker still owns: push the lease
          deadline forward (lease renewal while the work continues).

        ``registration_id`` is the pre-committed snapshot owner: persisted at
        claim time so a crash before the snapshot put resumes onto the same
        digest-addressed key instead of orphaning a second snapshot.

        ``pk`` overrides the row key (deployment rows use their own prefix);
        ingest tasks keep the native ``#INGESTJOB#`` layout.
        """
        names: dict[str, str] = {
            "#s": "status",
            "#u": "updated_at",
            "#lo": "leaseOwner",
            "#lu": "leaseUntil",
        }
        values: dict[str, Any] = {
            ":worker": worker_id,
            ":until": lease_until,
            ":u": datetime.now(UTC).isoformat(),
        }
        sets = ["#lo = :worker", "#lu = :until", "#u = :u"]
        if registration_id is not None:
            names["#rid"] = "registrationId"
            values[":rid"] = registration_id
            sets.append("#rid = :rid")
        if mode == "claim":
            values[":pending"] = "pending"
            values[":running"] = "running"
            conditions = ["#s = :pending", "#lo = :none", "#lu = :zero"]
            values[":none"] = None
            values[":zero"] = 0
            sets.append("#s = :running")
        elif mode == "resume":
            conditions = ["#s = :running", "#lu < :now"]
            values[":running"] = "running"
            values[":now"] = now
        elif mode == "extend":
            conditions = ["#s = :running", "#lo = :worker", "#lu > :now"]
            values[":running"] = "running"
            values[":now"] = now
        else:
            raise ValueError(f"unknown lease mode: {mode!r}")
        try:
            self._table().update_item(
                Key={"PK": pk or self._native._ingest_job_pk(namespace, job_id), "SK": "STATUS"},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=" AND ".join(conditions),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                raise TaskGenerationConflictError(f"task {job_id!r} lease was taken or the status moved on") from exc
            raise
        return None

    def advance_task(
        self,
        job_id: str,
        namespace: str,
        *,
        status: str,
        generation: int | None = None,
        set_generation: int | None = None,
        expected_owner_job: str | None = None,
        expected_status: str | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        pk: str | None = None,
    ) -> None:
        """Advance a task only when every supplied guard still holds.

        ``generation`` guards on the row's current generation (a stale
        executor's late write fails); ``set_generation`` moves the row to a
        new generation (re-assignment). ``expected_owner_job`` +
        ``expected_status`` block a callback that is no longer the owner or
        arrives after the terminal state. All of these are the D4-validated
        conditions, expressed as one conditional ``update_item`` on the
        native row: the native ``update_ingest_job`` maps ``**extra`` to
        plain attributes, so a condition can only reach the table through
        this explicit expression.
        """
        names: dict[str, str] = {"#s": "status", "#u": "updated_at"}
        values: dict[str, Any] = {
            ":s": status,
            ":u": datetime.now(UTC).isoformat(),
        }
        sets = ["#s = :s", "#u = :u"]
        conditions: list[str] = []
        if generation is not None:
            names["#g"] = "generation"
            values[":g"] = generation
            conditions.append("#g = :g")
        if set_generation is not None:
            names.setdefault("#g", "generation")
            values[":setg"] = set_generation
            sets.append("#g = :setg")
        if expected_owner_job is not None:
            names["#oj"] = "ownerJob"
            values[":oj"] = expected_owner_job
            conditions.append("#oj = :oj")
        if expected_status is not None:
            # ``status`` already carries the ``#s`` alias; only the value alias is new.
            values[":est"] = expected_status
            conditions.append("#s = :est")
        if result is not None:
            names["#r"] = "result"
            values[":r"] = result
            sets.append("#r = :r")
        if error is not None:
            names["#e"] = "error"
            values[":e"] = error
            sets.append("#e = :e")
        if status in _TASK_TERMINAL_STATES:
            # A terminal write releases the independent lease unconditionally:
            # nothing is left for a worker to resume.
            sets.extend(["#lo = :none", "#lu = :zero"])
            values[":none"] = None
            values[":zero"] = 0
            names.setdefault("#lo", "leaseOwner")
            names.setdefault("#lu", "leaseUntil")
        expression = "SET " + ", ".join(sets)
        kwargs: dict[str, Any] = {
            "Key": {"PK": pk or self._native._ingest_job_pk(namespace, job_id), "SK": "STATUS"},
            "UpdateExpression": expression,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }
        if conditions:
            kwargs["ConditionExpression"] = " AND ".join(conditions)
        try:
            self._table().update_item(**kwargs)
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                raise TaskGenerationConflictError(
                    f"task {job_id!r} no longer matches its guards (generation/owner/status)"
                ) from exc
            raise
        return None

    def get_task(self, job_id: str, namespace: str) -> dict[str, Any] | None:
        """The native task read."""
        return self._native.get_ingest_job(job_id, namespace=namespace)

    # ------------------------------------------------------------------
    # Deployment task rows: same lease/generation guards, their own key prefix
    # (never visible to the native IngestJob reads of D2).

    @staticmethod
    def deployment_pk(namespace: str, deployment_id: str) -> str:
        """Deployment rows live beside the ingest jobs under their own prefix."""
        return f"NAMESPACE#{namespace}#DEPLOYJOB#{deployment_id}"

    def put_deployment(
        self,
        deployment_id: str,
        namespace: str,
        *,
        release_id: str,
        expected_seq: int,
        task_input: dict[str, Any],
    ) -> None:
        """Create the deployment placeholder with the same concurrency fields."""
        now = datetime.now(UTC).isoformat()
        item: dict[str, Any] = {
            "PK": self.deployment_pk(namespace, deployment_id),
            "SK": "STATUS",
            "deployment_id": deployment_id,
            "namespace": namespace,
            "release_id": release_id,
            "expectedSeq": expected_seq,
            "status": "pending",
            "error": None,
            "result": None,
            "created_at": now,
            "updated_at": now,
            "generation": 0,
            "ownerJob": deployment_id,
            "leaseOwner": None,
            "leaseUntil": 0,
            "taskInput": task_input,
        }
        self._put_task_item(item)

    def get_deployment(self, deployment_id: str, namespace: str) -> dict[str, Any] | None:
        """Strongly-consistent read of one deployment row (D2 semantics)."""
        response = self._table().get_item(
            Key={"PK": self.deployment_pk(namespace, deployment_id), "SK": "STATUS"}, ConsistentRead=True
        )
        return response.get("Item")

    # ------------------------------------------------------------------
    # Upload intents: single consume on the same table

    def put_intent(self, intent_id: str, namespace: str, payload: dict[str, Any]) -> None:
        """Persist one upload intent bound to its purpose and request fingerprint."""
        item = dict(payload)
        item["PK"] = f"INTENT#{intent_id}"
        item["SK"] = INTENT_SK
        item["namespace"] = namespace
        self._table().put_item(Item=item)

    def consume_intent(self, intent_id: str, *, purpose: str, fingerprint: str) -> dict[str, Any]:
        """Consume the intent exactly once for the matching purpose and fingerprint.

        The strong read distinguishes the caller-safe reasons; the conditional
        delete makes the consumption itself atomic, so two concurrent
        consumers cannot both proceed.
        """
        key = {"PK": f"INTENT#{intent_id}", "SK": INTENT_SK}
        record = self._table().get_item(Key=key, ConsistentRead=True).get("Item")
        if record is None:
            raise IntentError("missing", f"upload intent {intent_id!r} does not exist")
        if record.get("purpose") != purpose:
            raise IntentError("mismatched", f"upload intent {intent_id!r} is bound to another purpose")
        if record.get("requestFingerprint") != fingerprint:
            raise IntentError("mismatched", f"upload intent {intent_id!r} does not match this request")
        try:
            self._table().delete_item(
                Key=key,
                ConditionExpression="attribute_exists(PK) AND #p = :p AND #f = :f",
                ExpressionAttributeNames={"#p": "purpose", "#f": "requestFingerprint"},
                ExpressionAttributeValues={":p": purpose, ":f": fingerprint},
            )
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                raise IntentError("consumed", f"upload intent {intent_id!r} was already consumed") from exc
            raise
        return record

    # ------------------------------------------------------------------
    # S3: staging uploads vs immutable snapshots

    @staticmethod
    def staging_key(namespace: str, upload_id: str, filename: str) -> str:
        """The native staging key layout; the random upload id is server-side."""
        return f"{STAGING_PREFIX}/{namespace}/{upload_id}/{filename}"

    @staticmethod
    def snapshot_key(registration_id: str, digest: str) -> str:
        """One immutable snapshot object per registration and content digest."""
        return f"{SNAPSHOT_PREFIX}/{registration_id}/{digest}.ttl"

    def load_staged_object(self, key: str, *, expected_sha256: str) -> str:
        """Read a staged upload and verify its digest before anything persists."""
        response = self._s3.get_object(Bucket=self._bucket, Key=key)
        body = response["Body"].read()
        actual = hashlib.sha256(body).hexdigest()
        if actual != expected_sha256:
            raise StagedObjectMismatch(
                f"staged object {key!r} digest {actual} does not match the accepted {expected_sha256}"
            )
        return body.decode("utf-8")

    def put_snapshot(self, key: str, *, content: str, expected_digest: str) -> None:
        """Write the immutable snapshot once; an existing object is a hard error."""
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if digest != expected_digest:
            raise StagedObjectMismatch(f"snapshot digest {digest} does not match the recorded {expected_digest}")
        try:
            self._s3.put_object(Bucket=self._bucket, Key=key, Body=content.encode("utf-8"), IfNoneMatch="*")
        except Exception as exc:
            if _error_code(exc) in {"PreconditionFailed", "ConditionalRequestConflict"}:
                raise RegistrationConflictError(f"snapshot {key!r} already exists") from exc
            raise

    def get_intent(self, intent_id: str) -> dict[str, Any] | None:
        """The strong read of one upload intent (accept-time binding checks)."""
        return (
            self._table().get_item(Key={"PK": f"INTENT#{intent_id}", "SK": INTENT_SK}, ConsistentRead=True).get("Item")
        )

    def presign_put(self, key: str, *, expires_in: int) -> str:
        """One presigned conditional PUT: bound to the key and ``If-None-Match: *``."""
        return self._s3.generate_presigned_url(
            "put_object",
            Params={"Bucket": self._bucket, "Key": key, "IfNoneMatch": "*"},
            ExpiresIn=expires_in,
        )

    def head_object_size(self, key: str) -> int | None:
        """The object's byte length, or None when it does not exist."""
        try:
            return int(self._s3.head_object(Bucket=self._bucket, Key=key)["ContentLength"])
        except Exception as exc:
            if _error_code(exc) in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise

    def staged_object_sha256(self, key: str) -> str | None:
        """The object's content digest, or None when it does not exist."""
        try:
            body = self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except Exception as exc:
            if _error_code(exc) in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return hashlib.sha256(body).hexdigest()

    def get_snapshot(self, key: str) -> str:
        """Read back one snapshot."""
        return self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read().decode("utf-8")

    # ------------------------------------------------------------------
    # Idempotency passthrough

    @property
    def idempotency(self) -> Any:
        """The bound native IdempotencyStore (single table, single endpoint)."""
        return self._idempotency
