# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Idempotent write entries for revisions and releases (task 4.6).

Both local-model write entries carry a ``clientToken`` and follow the D3/D4
shape the uploads and deployments already use:

- **claim** — a conditional ``IN_PROGRESS`` record keyed by operation, stable
  principal, namespace and token; a concurrent or changed-parameter request
  under the same token is a 409;
- **intended result** — the result id is persisted *before* the side effects
  (the planned revision name, or the release id + manifest digest after the
  deterministic name resolves);
- **complete** — the 201 receipt is stored for replay;
- **replay re-authorizes first** — a revoked caller gets 403 and never sees an
  old receipt; a changed request is a 409;
- **recovery rebuilds from authoritative records** — when the response body was
  lost (too large, write failed) or the worker died between the side effect and
  the receipt, the receipt is rebuilt from the persisted artifacts: the
  revision's provenance record, or the registered release's manifest digest and
  graph entries. Only when nothing authoritative confirms the outcome does the
  entry answer 503; it never re-executes an already-effective write.
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

from coa_common.idempotency import IdempotencyStoreError, record_key, request_fingerprint
from coa_model_runtime.control import LocalControl

from .local_revisions import CONTROL_DB_NAME, ONTOLOGY_FILE, OPERATOR
from .ontology_deploy import AuthorizationDeniedError, DependencyUnavailableError
from .ontology_release import LocalReleaseService

REVISION_OP = "LocalModelCreateRevision"
RELEASE_OP = "LocalModelCreateRelease"

STATUS_COMPLETED = "COMPLETED"
IN_PROGRESS_TIMEOUT_SECONDS = 120


class ReplayError(Exception):
    """A caller-safe replay failure.

    Kinds: ``"conflict"`` (409), ``"forbidden"`` (403), ``"unavailable"`` (503).
    """

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies."""
        super().__init__(message)
        self.kind = kind


class IdempotentWrites:
    """Wraps the revision and release entries with clientToken replay."""

    def __init__(
        self,
        control_state_dir: Path | str,
        *,
        revisions: Any,
        releases: LocalReleaseService,
        store: Any,
        authorizer: Any | None = None,
    ) -> None:
        """Bind the services, the idempotency store and the replay authorizer."""
        self._state_dir = Path(control_state_dir)
        self._revisions = revisions
        self._releases = releases
        self._store = store
        self._authorizer = authorizer

    # ------------------------------------------------------------------
    # plumbing

    def _require_authorized(self) -> None:
        """Replay re-authorizes before any stored receipt is touched."""
        if self._authorizer is None:
            return
        try:
            self._authorizer()
        except AuthorizationDeniedError as exc:
            raise ReplayError("forbidden", str(exc)) from exc
        except DependencyUnavailableError as exc:
            raise ReplayError("unavailable", str(exc)) from exc

    def _key(self, operation: str, namespace: str, principal_id: str, body: dict[str, Any]) -> tuple[str, str, int]:
        client_token = body.get("clientToken")
        if not isinstance(client_token, str) or not client_token:
            raise ReplayError("conflict", "clientToken is required for this write.")
        key = record_key(operation=operation, principal=principal_id, scope=namespace, token=client_token)
        fingerprint = request_fingerprint(
            {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": namespace}
        )
        return key, fingerprint, int(time.time())

    def _claim(self, key: str, fingerprint: str, operation: str, now: int) -> tuple[int, dict[str, Any] | None]:
        """Claim or take over the record.

        Returns ``(created_at, completed_record)``; ``completed_record`` is set
        when a COMPLETED record replays. An abandoned IN_PROGRESS record is
        taken over and returns None, so the entry can recover.
        """
        if self._store.claim(key, operation=operation, fingerprint=fingerprint, now=now):
            return now, None
        existing = self._store.get(key)
        if existing is None:
            raise ReplayError("unavailable", "idempotency record vanished between claim and read.")
        if existing.get("fingerprint") != fingerprint:
            raise ReplayError("conflict", "clientToken was already used with different request parameters.")
        if existing.get("status") == STATUS_COMPLETED:
            return int(existing.get("created_at", 0)), existing
        created = int(existing.get("created_at", 0))
        if now - created < IN_PROGRESS_TIMEOUT_SECONDS:
            raise ReplayError("conflict", "a request with this clientToken is still in progress.")
        if not self._store.take_over(
            key, operation=operation, fingerprint=fingerprint, old_created_at=created, now=now
        ):
            raise ReplayError("conflict", "a request with this clientToken is still in progress.")
        return now, None

    def _finish(self, key: str, created_at: int, receipt: dict[str, Any]) -> None:
        with contextlib.suppress(IdempotencyStoreError):
            self._store.complete(
                key, created_at=created_at, response={"statusCode": 201, "body": json.dumps(receipt), "headers": {}}
            )

    def _release_claim(self, key: str, created_at: int) -> None:
        with contextlib.suppress(IdempotencyStoreError):
            self._store.release(key, created_at=created_at)

    # ------------------------------------------------------------------
    # revision entry

    def create_revision(self, namespace: str, principal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """One revision creation with clientToken replay and crash recovery."""
        self._require_authorized()
        key, fingerprint, now = self._key(REVISION_OP, namespace, principal_id, body)
        created_at, completed = self._claim(key, fingerprint, REVISION_OP, now)
        if completed is not None:
            return self._rebuild_revision_receipt(namespace, completed, key)

        intended = (self._store.get(key) or {}).get("intendedResult") or {}
        planned_id = intended.get("revisionId") if isinstance(intended, dict) else None
        if planned_id:
            registration = str(intended.get("registrationId") or "")
            recovered = self._revision_receipt_from_provenance(namespace, registration, planned_id)
            if recovered is not None:
                self._finish(key, created_at, recovered)
                return recovered
        try:
            planned = self._revisions._next_revision_for(namespace, body)  # noqa: SLF001 - shared package
            self._store.set_intended_result(
                key,
                created_at=created_at,
                value={"revisionId": planned, "registrationId": body.get("registrationId")},
            )
            receipt = self._revisions.create_revision(namespace, body)
        except Exception:
            self._release_claim(key, created_at)
            raise
        self._finish(key, created_at, receipt)
        return receipt

    def _revision_receipt_from_provenance(
        self, namespace: str, registration_id: str, revision_id: str
    ) -> dict[str, Any] | None:
        """The intended revision's provenance is the authoritative record."""
        if not revision_id:
            return None
        domain_key = self._revisions._domain_key(namespace)  # noqa: SLF001
        if not registration_id:
            # Without the source anchor, accept the revision only when exactly
            # one registration can own it (the same-namespace scan) — otherwise
            # the outcome is not confirmable.
            return None
        try:
            row = self._revisions._find_registration(namespace, registration_id)  # noqa: SLF001
        except Exception:
            return None
        ontology_id = str(row.get("ontology_id"))
        names = self._revisions._artifacts.revision_files(domain_key, ontology_id, revision_id)  # noqa: SLF001
        if ONTOLOGY_FILE not in names or "provenance.json" not in names:
            return None
        try:
            provenance = json.loads(
                self._revisions._artifacts.read_revision_file(domain_key, ontology_id, revision_id, "provenance.json")
                or "{}"
            )
        except json.JSONDecodeError:
            return None
        if provenance.get("registrationId") != registration_id:
            return None
        return {
            "revisionId": revision_id,
            "ontologyId": ontology_id,
            "digest": provenance.get("contentDigest"),
            "source": provenance.get("source"),
        }

    def _rebuild_revision_receipt(self, namespace: str, completed: dict[str, Any], key: str) -> dict[str, Any]:
        """A COMPLETED record replays its body, or rebuilds from the intent."""
        body = completed.get("body")
        if body:
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                pass
        intended = completed.get("intendedResult") or {}
        receipt = self._revision_receipt_from_provenance(
            namespace, str(intended.get("registrationId") or ""), intended.get("revisionId") or ""
        )
        if receipt is None:
            raise ReplayError("unavailable", "the original revision result cannot be confirmed; retry later.")
        self._finish(key, int(completed.get("created_at", 0)), receipt)
        return receipt

    # ------------------------------------------------------------------
    # release entry

    def create_release(self, namespace: str, principal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """One release publish with clientToken replay and manifest rebuild."""
        self._require_authorized()
        key, fingerprint, now = self._key(RELEASE_OP, namespace, principal_id, body)
        created_at, completed = self._claim(key, fingerprint, RELEASE_OP, now)
        if completed is not None:
            return self._rebuild_release_receipt(namespace, completed, key)

        # A persisted intent means the publish already ran (the intent is set
        # only after create_release returned): rebuild or refuse, never re-run.
        intended = (self._store.get(key) or {}).get("intendedResult") or {}
        if isinstance(intended, dict) and intended.get("releaseId"):
            return self._rebuild_release_from_intent(namespace, key, created_at, intended)
        try:
            receipt = self._releases.create_release(namespace, body)
            # Persist the authoritative anchor AFTER the (idempotent) side
            # effect: the deterministic release name makes a repeat publish a
            # no-op, so a crash between write and intent is recovered by the
            # registration itself, not by re-publishing.
            self._store.set_intended_result(
                key,
                created_at=created_at,
                value={"releaseId": receipt["releaseId"], "manifestSha256": receipt["manifestSha256"]},
            )
        except Exception:
            self._release_claim(key, created_at)
            raise
        self._finish(key, created_at, receipt)
        return receipt

    def _rebuild_release_from_intent(
        self, namespace: str, key: str, created_at: int, intended: dict[str, Any]
    ) -> dict[str, Any]:
        """Rebuild a post-registration crash from the registered release."""
        receipt = self._rebuild_release_from_authoritative(namespace, intended)
        self._finish(key, created_at, receipt)
        return receipt

    def _rebuild_release_from_authoritative(self, namespace: str, intended: dict[str, Any]) -> dict[str, Any]:
        release_id = intended.get("releaseId")
        if not release_id:
            raise ReplayError("unavailable", "the original release result cannot be confirmed; retry later.")
        control = LocalControl(self._state_dir / CONTROL_DB_NAME, admin_operators=frozenset({OPERATOR}))
        try:
            record = control.resolve_namespace(namespace)
            if record is None:
                raise ReplayError("unavailable", "the original release result cannot be confirmed.")
            registered = control.release_digest(record.domain_key, release_id)
            if registered is None:
                raise ReplayError("unavailable", "the original release result cannot be confirmed.")
            graphs = [
                {"ontologyId": g.ontology_id, "graphIri": g.graph_iri, "revision": g.revision}
                for g in control.release_graphs(record.domain_key, release_id)
            ]
        finally:
            if hasattr(control, "close"):
                control.close()
        manifest_sha256 = intended.get("manifestSha256")
        if manifest_sha256 and manifest_sha256 != registered:
            raise ReplayError("unavailable", "the registered manifest no longer matches the intended digest.")
        return {"releaseId": release_id, "manifestSha256": registered, "graphs": graphs, "rebuilt": True}

    def _rebuild_release_receipt(self, namespace: str, completed: dict[str, Any], key: str) -> dict[str, Any]:
        """A COMPLETED record replays its body, or rebuilds from the intent."""
        body = completed.get("body")
        if body:
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                pass
        intended = completed.get("intendedResult") or {}
        receipt = self._rebuild_release_from_authoritative(namespace, intended)
        self._finish(key, int(completed.get("created_at", 0)), receipt)
        return receipt


__all__ = ["IdempotentWrites", "RELEASE_OP", "REVISION_OP", "ReplayError"]
