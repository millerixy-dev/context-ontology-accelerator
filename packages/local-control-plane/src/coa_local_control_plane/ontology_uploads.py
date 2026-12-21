# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Upload binding for the local ontology import path (task 3.2).

The presigned conditional PUT itself is the 1.8-validated SeaweedFS pattern
(``If-None-Match: *`` signed into the URL, one winner per key). This module
adds what the local adapter must supply on top of it: the server-side random
key, the intent row that binds upload principal, namespace UUID, ontology id,
format, size limit and expiry, and the accept-time re-checks that make a
stolen or forged submission change nothing that is already registered.

The issuer never trusts the client with the random part of the key
(``ontology-uploads/{namespace}/{uploadId}/{filename}`` — the ``uploadId`` is
generated here), and the accept path re-reads the intent with a consistent
read, so every 3.2 assertion — different principal, wrong namespace, forged
key, oversized object, early cleanup, revoked submitter — fails closed before
a task row is created.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from .ontology_governance import GovernanceError, validate_ontology_id
from .ontology_storage import STAGING_PREFIX, OntologyStorage

UPLOAD_URL_TTL_S = 600
UPLOAD_MAX_BYTES = 20 * 1024 * 1024
INTENT_PURPOSE = "ontology-upload"

# One canonical format name per allowed Content-Type; the submit request's
# ``format`` field must name the same one the intent recorded.
ALLOWED_CONTENT_TYPES: dict[str, str] = {
    "text/turtle": "turtle",
    "application/n-quads": "nquads",
    "application/rdf+xml": "rdfxml",
}


class UploadBindingError(Exception):
    """A caller-safe rejection reason for issue or accept."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which caller-safe reason applies."""
        super().__init__(message)
        self.kind = kind  # "bad_request" | "bad_key" | "mismatched" | "expired" | "missing_object" | "too_large"


class IdempotencyConflictError(Exception):
    """A caller-safe idempotency outcome: replay recovered, in-flight or changed."""

    def __init__(self, kind: str, message: str) -> None:
        """Record which outcome applies ("in_flight" | "mismatched" | "unavailable")."""
        super().__init__(message)
        self.kind = kind


def request_fingerprint(namespace: str, ontology_id: str, body: dict[str, Any]) -> str:
    """The canonical fingerprint of one import request (order-insensitive).

    Covers the normalized path segments and the de-tokened submit body, so a
    replay with changed parameters never matches an existing intent.
    """
    canonical = json.dumps(
        {"namespace": namespace, "ontologyId": ontology_id, "body": body},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class UploadService:
    """Issues bound upload URLs and accepts imports against the intent row."""

    def __init__(self, storage: OntologyStorage, *, now: Any | None = None) -> None:
        """Bind the storage and an injectable clock (tests fix time)."""
        self._storage = storage
        self._now = now or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------------
    # Issue: server-side key, bound intent, presigned conditional PUT

    def issue(self, namespace: str, *, principal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Persist the upload intent and return the presigned target."""
        filename = (body.get("filename") or "").strip()
        content_type = (body.get("contentType") or "").strip().lower()
        ontology_id = (body.get("ontologyId") or "").strip()
        title = (body.get("title") or "").strip()
        if not filename or not ontology_id:
            raise UploadBindingError("bad_request", "filename and ontologyId are required.")
        if "/" in filename or "\\" in filename or filename in {".", ".."} or "\x00" in filename:
            raise UploadBindingError("bad_request", "filename must be a plain file name.")
        if len(filename) > 255:
            raise UploadBindingError("bad_request", "filename is too long.")
        fmt = ALLOWED_CONTENT_TYPES.get(content_type)
        if fmt is None:
            allowed = ", ".join(sorted(ALLOWED_CONTENT_TYPES))
            raise UploadBindingError("bad_request", f"contentType must be one of: {allowed}.")
        try:
            validate_ontology_id(ontology_id)
        except GovernanceError as error:
            raise UploadBindingError("bad_request", str(error)) from error

        now = self._now()
        expires_at = now + timedelta(seconds=UPLOAD_URL_TTL_S)
        upload_id = uuid.uuid4().hex
        key = OntologyStorage.staging_key(namespace, upload_id, filename)
        payload: dict[str, Any] = {
            "purpose": INTENT_PURPOSE,
            "requestFingerprint": request_fingerprint(namespace, ontology_id, {"format": fmt, "title": title}),
            "namespace": namespace,
            "ontologyId": ontology_id,
            "s3Key": key,
            "contentType": content_type,
            "format": fmt,
            "title": title,
            "maxBytes": UPLOAD_MAX_BYTES,
            "principalId": principal_id,
            "expiresAt": expires_at.isoformat(),
        }
        self._storage.put_intent(upload_id, namespace, payload)
        return {
            "uploadUrl": self._storage.presign_put(key, expires_in=UPLOAD_URL_TTL_S),
            "s3Key": key,
            "uploadId": upload_id,
            "ontologyId": ontology_id,
            "format": fmt,
            "expiresAt": expires_at.isoformat(),
        }

    # ------------------------------------------------------------------
    # Accept: re-read the intent, verify every binding, then create the task

    def accept(
        self,
        namespace: str,
        ontology_id: str,
        *,
        principal_id: str,
        body: dict[str, Any],
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Accept one import submission only when every intent binding holds.

        Returns ``{"jobId", "status"}`` for a new pending task. ``job_id`` is
        the pre-committed intended result id (idempotent accept); a fresh
        accept generates one. Every 3.2 rejection path — forged key, wrong
        namespace, different principal, changed parameters, expired intent,
        cleaned-up or oversized object — raises before any task row is
        written, so registered content cannot change through a rejected
        submission.
        """
        s3_key = (body.get("s3Key") or "").strip()
        fmt = (body.get("format") or "").strip()
        title = (body.get("title") or "").strip()
        if not s3_key:
            raise UploadBindingError("bad_request", "s3Key is required.")
        try:
            validate_ontology_id(ontology_id)
        except GovernanceError as error:
            raise UploadBindingError("bad_request", str(error)) from error
        parts = s3_key.split("/")
        if len(parts) != 4 or parts[0] != STAGING_PREFIX or not all(parts[1:]):
            raise UploadBindingError("bad_key", "s3Key does not follow the staging key layout.")
        key_namespace, upload_id, _filename = parts[1], parts[2], parts[3]
        if key_namespace != namespace:
            raise UploadBindingError("bad_key", "s3Key belongs to another namespace.")

        record = self._storage.get_intent(upload_id)
        if record is None:
            raise UploadBindingError("bad_key", "No upload intent exists for this key.")
        if record.get("purpose") != INTENT_PURPOSE:
            raise UploadBindingError("mismatched", "The intent is bound to another purpose.")
        if record.get("namespace") != namespace or record.get("ontologyId") != ontology_id:
            raise UploadBindingError("mismatched", "The intent is bound to another namespace or ontology.")
        if record.get("s3Key") != s3_key:
            raise UploadBindingError("mismatched", "The intent is bound to a different object key.")
        if record.get("principalId") != principal_id:
            raise UploadBindingError("mismatched", "The intent is bound to another principal.")
        if record.get("format") != fmt:
            raise UploadBindingError("mismatched", "The intent is bound to another format.")
        fingerprint = request_fingerprint(namespace, ontology_id, {"format": fmt, "title": title})
        if record.get("requestFingerprint") != fingerprint:
            raise UploadBindingError("mismatched", "The submission does not match the issued upload request.")
        expires_at = record.get("expiresAt")
        if not isinstance(expires_at, str):
            raise UploadBindingError("mismatched", "The intent carries no expiry.")
        try:
            expiry = datetime.fromisoformat(expires_at)
        except ValueError as error:
            raise UploadBindingError("mismatched", "The intent expiry is malformed.") from error
        if self._now() > expiry:
            raise UploadBindingError("expired", "The upload intent has expired.")

        try:
            # ExtendDB 回读的数值是 Decimal；统一转 int 再比对。
            max_bytes = int(record.get("maxBytes"))  # type: ignore[arg-type]
        except (TypeError, ValueError) as error:
            raise UploadBindingError("mismatched", "The intent carries no size limit.") from error
        if max_bytes <= 0:
            raise UploadBindingError("mismatched", "The intent carries no size limit.")
        size = self._storage.head_object_size(s3_key)
        if size is None:
            raise UploadBindingError("missing_object", "The staged object is gone (cleaned up or never uploaded).")
        if size > max_bytes:
            raise UploadBindingError("too_large", f"The staged object is {size} bytes, over the {max_bytes} limit.")
        staged_sha256 = self._storage.staged_object_sha256(s3_key)
        if staged_sha256 is None:
            raise UploadBindingError("missing_object", "The staged object disappeared while reading it.")

        job_id = job_id or uuid.uuid4().hex
        self._storage.put_task(
            job_id,
            namespace,
            ontology_id,
            generation=0,
            owner_job=job_id,
            task_input={
                "s3Key": s3_key,
                "format": fmt,
                "title": title,
                "maxBytes": max_bytes,
                "sizeBytes": size,
                "stagedSha256": staged_sha256,
            },
        )
        return {"jobId": job_id, "status": "pending"}

    # ------------------------------------------------------------------
    # Idempotent accept: conditional claim, single consume, receipt recovery

    def accept_idempotent(
        self,
        namespace: str,
        ontology_id: str,
        *,
        principal_id: str,
        body: dict[str, Any],
        client_token: str,
        store: Any,
        now: Any | None = None,
    ) -> dict[str, Any]:
        """Accept with a client token: conditional claim, replay, take-over.

        Without a token the plain :meth:`accept` runs (two valid uploads
        racing the same ontology id then yield two tasks; the later one ends
        ``failed`` with a registration conflict at execution time). With a
        token the D3-validated native store guards the window: concurrent
        same-token calls get 409 while the first is in flight, a same-parameter
        replay gets the original 202 receipt (jobId included), changed
        parameters get 409, and a take-over after ``IN_PROGRESS_TIMEOUT_SECONDS``
        resumes the pre-committed job id instead of re-executing.
        """
        import time as _time

        from coa_common.idempotency import (
            IN_PROGRESS_TIMEOUT_SECONDS,
            STATUS_COMPLETED,
        )
        from coa_common.idempotency import (
            record_key as idem_record_key,
        )
        from coa_common.idempotency import (
            request_fingerprint as idem_request_fingerprint,
        )

        clock = now or (lambda: int(_time.time()))
        operation = "IngestOntologyFromS3"
        token_free = {k: v for k, v in body.items() if k != "clientToken"}
        fingerprint = idem_request_fingerprint(token_free, {"namespaceId": namespace, "ontologyId": ontology_id})
        key = idem_record_key(operation=operation, principal=principal_id, scope=namespace, token=client_token)
        current = int(clock())

        if store.claim(key, operation=operation, fingerprint=fingerprint, now=current):
            job_id = uuid.uuid4().hex
            # D4: persist the intended result id before the side effects run,
            # so a crash between accept and complete can recover the receipt.
            if not store.set_intended_result(key, created_at=current, value={"jobId": job_id}):
                raise IdempotencyConflictError("in_flight", "The idempotency record changed hands.")
            try:
                result = self.accept(namespace, ontology_id, principal_id=principal_id, body=token_free, job_id=job_id)
                store.complete(
                    key,
                    created_at=current,
                    response={"statusCode": 202, "headers": {}, "body": json.dumps(result)},
                )
                return result
            except Exception:
                store.release(key, created_at=current)
                raise

        existing = store.get(key)
        if existing is None:
            # Claim lost a race against a take-over; the next caller wins. A
            # 409 keeps every caller's timeline correct.
            raise IdempotencyConflictError("in_flight", "The idempotency record is being re-claimed.")
        if existing.get("operation") != operation or existing.get("fingerprint") != fingerprint:
            raise IdempotencyConflictError("mismatched", "A different request already used this client token.")
        if existing.get("status") == STATUS_COMPLETED:
            # Receipt recovery: the original 202 with the original jobId.
            try:
                receipt = json.loads(existing.get("body") or "{}")
            except json.JSONDecodeError as error:
                raise IdempotencyConflictError(
                    "unavailable", "The cached receipt could not be read; confirm via the task query."
                ) from error
            return {"jobId": receipt.get("jobId"), "status": "pending", "replayed": True}

        created_at = int(existing.get("created_at") or 0)  # ExtendDB reads Decimal
        if current - created_at < IN_PROGRESS_TIMEOUT_SECONDS:
            raise IdempotencyConflictError("in_flight", "The original request is still being accepted.")

        # Take-over: guarded on created_at, so only one contender wins. The
        # pre-committed job id resumes when it was already persisted.
        if not store.take_over(
            key, operation=operation, fingerprint=fingerprint, old_created_at=created_at, now=current
        ):
            raise IdempotencyConflictError("in_flight", "Another request took over the record.")
        intended = existing.get("intendedResult") or {}
        resumed_job: str | None = intended.get("jobId") if isinstance(intended, dict) else None
        task_exists = bool(resumed_job) and self._storage.get_task(str(resumed_job), namespace) is not None
        if task_exists:
            # The original accept ran; rebuild the receipt without re-executing.
            receipt = {"jobId": resumed_job, "status": "pending"}
            store.complete(
                key,
                created_at=current,
                response={"statusCode": 202, "headers": {}, "body": json.dumps(receipt)},
            )
            return receipt
        try:
            result = self.accept(namespace, ontology_id, principal_id=principal_id, body=token_free, job_id=resumed_job)
            store.complete(
                key,
                created_at=current,
                response={"statusCode": 202, "headers": {}, "body": json.dumps(result)},
            )
            return result
        except UploadBindingError:
            # The original consumed the intent but its task row is gone (or
            # the intent was never consumed): this attempt must not ghost a
            # task from a half-run. Release for an explicit retry.
            store.release(key, created_at=current)
            raise
        except Exception:
            store.release(key, created_at=current)
            raise
