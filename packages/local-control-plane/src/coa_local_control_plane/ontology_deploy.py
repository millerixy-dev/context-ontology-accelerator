# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local deployment: submit → bounded execution → conditional switch (task 4.5).

The submission path re-checks authorization, the release's registration and
the caller-visible ``expectedSeq`` **synchronously** — a refusal (403/409/503)
never creates a task or touches a slot. An accepted deployment becomes a
persistent task row (same lease/generation guards as ingest tasks, under the
``#DEPLOYJOB#`` prefix so the native IngestJob reads never see it) and runs in
a bounded execution:

1. the authorization, the release and the recorded ``expectedSeq`` are
   re-checked **before the first write**;
2. a candidate slot is claimed from the persistent registry (4.4) — no free
   slot fails the task, never a write;
3. the slot runtime puts the slot into the deploy (write) config;
4. the manifest digest is compared with the registered release digest, then
   :class:`ReleaseDeployer` loads and verifies every graph (default graph
   empty, exact graph set, per-graph isomorphism) and the adapter is sealed;
5. authorization and ``expectedSeq`` are re-checked one last time, then
   ``set_active`` runs the native conditional switch **with the original
   sequence** — a race loss fails the task; it never retries with a new
   sequence or moves the old pointer;
6. on success the slot becomes ``serving`` in the registry, the old serving
   slot is retained, and the slot is sealed back to the read-only config.

Recovery re-uses the lease: an expired task is resumed; if the pointer already
moved to this release at the recorded sequence the task converges to
``completed`` without switching again (the D4 recovery shape).
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from coa_model_runtime.artifacts import LocalArtifacts, ManifestIncompleteError, ManifestTamperedError
from coa_model_runtime.control import ControlConflictError, LocalControl, UnknownReleaseError
from coa_model_runtime.jena import SlotEndpoint, build_jena_adapter
from coa_ontology.local.deploy import ReleaseDeployer

from .local_revisions import CONTROL_DB_NAME, OPERATOR
from .ontology_slots import SlotError, SlotRegistry

DEPLOY_OP = "LocalModelCreateDeployment"
TERMINAL_STATES = frozenset({"completed", "failed"})
DEFAULT_LEASE_SECONDS = 600


class AuthorizationDeniedError(Exception):
    """The current authorization no longer allows this deployment (403)."""


class DependencyUnavailableError(Exception):
    """A required dependency (policy, store, slot) is unreadable (503)."""


class DeploymentError(Exception):
    """A caller-safe deployment failure.

    Kinds: ``"not_found"`` (404), ``"forbidden"`` (403), ``"unavailable"``
    (503), ``"conflict"`` (409 — seq mismatch, retired release, token or
    concurrency conflict).
    """

    def __init__(self, kind: str, message: str) -> None:
        """Record which reason applies (see the class docstring for the kinds)."""
        super().__init__(message)
        self.kind = kind


class SlotRuntime:
    """Puts a slot into the deploy config and seals it back to read-only.

    Shells out to the operator script (``scripts/vs-onto01-slots.sh``); the
    dataset volume is untouched by both transitions, so a failed deployment
    never corrupts the serving slot. Tests inject a recording fake instead.
    """

    def __init__(self, script_path: Path | str, *, ping_timeout_seconds: float = 90.0) -> None:
        """Bind the operator script and the post-switch health-check timeout."""
        self._script = Path(script_path)
        self._ping_timeout = ping_timeout_seconds

    def deploy_mode(self, alias: str) -> None:
        """Switch one slot to the write config and wait for its health check."""
        self._switch(alias, "deploy")

    def seal_mode(self, alias: str) -> None:
        """Switch one slot back to the read-only config and wait for health."""
        self._switch(alias, "seal")

    def _switch(self, alias: str, command: str) -> None:
        result = subprocess.run([str(self._script), command, alias], capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise DependencyUnavailableError(f"slot {alias!r} config switch failed: {result.stderr.strip()}")
        self._wait_healthy(alias)

    def _wait_healthy(self, alias: str) -> None:
        base_url = {"a": "http://127.0.0.1:3033", "b": "http://127.0.0.1:3034"}.get(alias)
        if base_url is None:  # pragma: no cover - aliases come from the registry
            raise DependencyUnavailableError(f"unknown slot alias {alias!r}")
        deadline = time.monotonic() + self._ping_timeout
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{base_url}/$/ping", timeout=3, trust_env=False).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1.0)
        raise DependencyUnavailableError(f"slot {alias!r} did not become healthy after the config switch")


class LocalDeploymentService:
    """Submits and executes local deployments with a conditional final switch."""

    def __init__(
        self,
        storage: Any,
        control_state_dir: Path | str,
        *,
        slots: SlotRegistry,
        runtime: Any,
        deploy_username: str = "coa-deploy",
        deploy_password: str = "",
        operator: str = OPERATOR,
        authorizer: Callable[[], None] | None = None,
        control_factory: Any | None = None,
        idempotency_store: Any | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        """Bind storage, registry, slot runtime and the re-check hooks.

        ``authorizer`` is called synchronously at submission and again right
        before the switch; it raises :class:`AuthorizationDeniedError` (403)
        or :class:`DependencyUnavailableError` (503). Tests inject fakes.
        """
        self._storage = storage
        self._control_state = Path(control_state_dir)
        self._artifacts = LocalArtifacts(self._control_state)
        self._slots = slots
        self._runtime = runtime
        self._deploy_username = deploy_username
        self._deploy_password = deploy_password
        self._operator = operator
        self._authorizer = authorizer
        self._control_factory = control_factory
        self._store = idempotency_store
        self._lease_seconds = lease_seconds

    # ------------------------------------------------------------------
    # plumbing

    def _open_control(self) -> Any:
        if self._control_factory is not None:
            return self._control_factory()
        return LocalControl(self._control_state / CONTROL_DB_NAME, admin_operators=frozenset({self._operator}))

    def _domain_key(self, namespace_uuid: str) -> str:
        control = self._open_control()
        try:
            record = control.resolve_namespace(namespace_uuid)
        finally:
            if hasattr(control, "close"):
                control.close()
        if record is None:
            raise DeploymentError("not_found", f"Namespace {namespace_uuid!r} is not registered.")
        return record.domain_key

    def _require_authorized(self) -> None:
        if self._authorizer is None:
            return
        try:
            self._authorizer()
        except AuthorizationDeniedError as exc:
            raise DeploymentError("forbidden", str(exc)) from exc
        except DependencyUnavailableError as exc:
            raise DeploymentError("unavailable", str(exc)) from exc

    def _verify_release(self, control: Any, domain_key: str, release_id: str) -> None:
        """The release must be registered in this domain and not retired."""
        try:
            control.release_graphs(domain_key, release_id)
        except UnknownReleaseError as exc:
            raise DeploymentError("not_found", str(exc)) from exc
        if control.is_retired(domain_key, release_id):
            raise DeploymentError("conflict", f"Release {release_id!r} of {domain_key!r} is retired.")

    # ------------------------------------------------------------------
    # submission

    def submit(self, namespace_uuid: str, principal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Accept one deployment request; synchronous refusals create nothing.

        Returns the 202 receipt ``{deploymentId, releaseId, status}``. Replays
        with the same ``clientToken`` return the stored receipt; changed
        parameters are a 409.
        """
        release_id = body.get("releaseId")
        expected_seq = body.get("expectedSeq")
        client_token = body.get("clientToken")
        if not isinstance(release_id, str) or not release_id:
            raise DeploymentError("conflict", "releaseId is required.")
        if isinstance(expected_seq, bool) or not isinstance(expected_seq, int) or expected_seq < 0:
            raise DeploymentError("conflict", "expectedSeq must be a non-negative integer.")
        if not isinstance(client_token, str) or not client_token:
            raise DeploymentError("conflict", "clientToken is required.")
        self._require_authorized()

        key: str | None = None
        fingerprint: str | None = None
        if self._store is not None:
            from coa_common.idempotency import record_key, request_fingerprint

            key = record_key(operation=DEPLOY_OP, principal=principal_id, scope=namespace_uuid, token=client_token)
            fingerprint = request_fingerprint(
                {k: v for k, v in body.items() if k != "clientToken"}, {"namespaceId": namespace_uuid}
            )
            # A replay must reach the stored receipt before any current-state
            # check: the pointer may legitimately have moved since the lost
            # acceptance, and the replay restores the original receipt
            # instead of surfacing a stale-seq conflict.
            existing = self._store.get(key)
            if existing is not None:
                if existing.get("fingerprint") != fingerprint:
                    raise DeploymentError("conflict", "clientToken was already used with different parameters.")
                if existing.get("status") == "COMPLETED":
                    return json.loads(existing.get("body") or "{}")
                raise DeploymentError("conflict", "a request with this clientToken is still in progress.")

        domain_key = self._domain_key(namespace_uuid)
        control = self._open_control()
        try:
            self._verify_release(control, domain_key, release_id)
            pointer = control.active(domain_key)
            current_seq = 0 if pointer is None else pointer.update_seq
            if current_seq != expected_seq:
                raise DeploymentError(
                    "conflict",
                    f"expectedSeq {expected_seq} does not match the current updateSeq {current_seq}.",
                )
        finally:
            if hasattr(control, "close"):
                control.close()

        if self._store is None or key is None or fingerprint is None:
            return self._accept(namespace_uuid, release_id, expected_seq, principal_id)

        # Idempotent acceptance: claim → intended result → row → receipt.
        import time as _time

        now = int(_time.time())
        if not self._store.claim(key, operation=DEPLOY_OP, fingerprint=fingerprint, now=now):
            existing = self._store.get(key)
            if existing is None:  # pragma: no cover - claim/get race retried by the caller
                raise DeploymentError("unavailable", "idempotency record vanished between claim and read.")
            if existing.get("fingerprint") != fingerprint:
                raise DeploymentError("conflict", "clientToken was already used with different parameters.")
            if existing.get("status") == "COMPLETED":
                return json.loads(existing.get("body") or "{}")
            raise DeploymentError("conflict", "a request with this clientToken is still in progress.")
        import uuid as _uuid

        deployment_id = str(_uuid.uuid4())
        if not self._store.set_intended_result(key, created_at=now, value={"deploymentId": deployment_id}):
            raise DeploymentError("unavailable", "idempotency record was taken over before the result was planned.")
        receipt = self._accept(namespace_uuid, release_id, expected_seq, principal_id, deployment_id)
        self._store.complete(
            key,
            created_at=now,
            response={"statusCode": 202, "body": json.dumps(receipt), "headers": {}},
        )
        return receipt

    def _accept(
        self,
        namespace_uuid: str,
        release_id: str,
        expected_seq: int,
        principal_id: str,
        deployment_id: str | None = None,
    ) -> dict[str, Any]:
        import uuid as _uuid

        deployment_id = deployment_id or str(_uuid.uuid4())
        self._storage.put_deployment(
            deployment_id,
            namespace_uuid,
            release_id=release_id,
            expected_seq=expected_seq,
            task_input={"principalId": principal_id},
        )
        return {"deploymentId": deployment_id, "releaseId": release_id, "status": "pending"}

    # ------------------------------------------------------------------
    # execution

    def execute(self, namespace_uuid: str, deployment_id: str) -> dict[str, Any]:
        """Run one accepted deployment to a terminal state exactly once."""
        row = self._storage.get_deployment(deployment_id, namespace_uuid)
        if row is None:
            raise DeploymentError("not_found", f"Deployment {deployment_id!r} does not exist in this namespace.")
        release_id = str(row.get("release_id"))
        expected_seq = int(row.get("expectedSeq"))
        domain_key = self._domain_key(namespace_uuid)

        if row.get("status") in TERMINAL_STATES:
            return self._projection(row)

        import time as _time

        now = int(_time.time())
        try:
            self._storage.claim_lease(
                deployment_id,
                namespace_uuid,
                worker_id=f"deploy-{deployment_id[:8]}",
                lease_until=now + self._lease_seconds,
                mode="claim",
                pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
            )
        except Exception as exc:
            raise DeploymentError("conflict", f"Deployment {deployment_id!r} is already being executed.") from exc

        self._storage.advance_task(
            deployment_id,
            namespace_uuid,
            status="running",
            pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
        )

        def fail(reason: str) -> dict[str, Any]:
            self._storage.advance_task(
                deployment_id,
                namespace_uuid,
                status="failed",
                error=reason,
                expected_owner_job=deployment_id,
                expected_status="running",
                pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
            )
            return {"deploymentId": deployment_id, "releaseId": release_id, "status": "failed", "error": reason}

        # 1. Re-checks before the first write.
        try:
            self._require_authorized()
        except DeploymentError as exc:
            return fail(f"authorization-{exc.kind}: {exc}")

        control = self._open_control()
        try:
            try:
                self._verify_release(control, domain_key, release_id)
            except DeploymentError as exc:
                return fail(f"release-{exc.kind}: {exc}")
            pointer = control.active(domain_key)
            current_seq = 0 if pointer is None else pointer.update_seq
            if current_seq != expected_seq:
                # 不以新序号自动重试：序号已移动即失败，旧指针保持。
                return fail(f"stale-seq: expected {expected_seq}, current is {current_seq}")
            registered_digest = control.release_digest(domain_key, release_id)

            # 2. Slot claim (before any write anywhere).
            try:
                slot = self._slots.allocate(domain_key, holder=deployment_id)
            except SlotError as exc:
                return fail(f"slot-{exc.kind}: {exc}")

            # 3. Slot into the deploy (write) config, then empty it: the
            # candidate must hold ONLY this release, so leftover graphs from a
            # retained/failed run are removed before the first PUT.
            try:
                self._runtime.deploy_mode(slot.alias)
            except Exception as exc:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"slot-unavailable: {exc}")
            try:
                self._clear_candidate(slot.instance_url)
            except Exception as exc:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"slot-unavailable: clearing the candidate failed: {exc}")

            # 4. Manifest digest vs registered release digest, then load+verify.
            manifest_digest = self._artifacts.manifest_sha256(domain_key, release_id)
            if registered_digest is None or manifest_digest is None or registered_digest != manifest_digest:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail("manifest-mismatch: the registered release digest does not match the manifest")
            candidate = build_jena_adapter(
                SlotEndpoint(
                    base_url=slot.instance_url,
                    username=self._deploy_username,
                    password=self._deploy_password,
                ),
                domain_key,
            )
            deployer = ReleaseDeployer(control, self._artifacts)
            try:
                deployer.load_release(domain_key, release_id, candidate)
                report = deployer.verify_candidate(domain_key, release_id, candidate)
            except (ManifestIncompleteError, ManifestTamperedError) as exc:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"manifest-{type(exc).__name__}: {exc}")
            except Exception as exc:  # 连接丢失等传输故障：任务失败，槽转 dirty
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"load-failed: {type(exc).__name__}: {exc}")
            if not report.passed:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail("verification-failed: " + "; ".join(report.failures))
            candidate.seal()  # 客户端封存：核验与切换之间不再有写入

            # 5. Final re-checks, then the conditional switch with the ORIGINAL seq.
            try:
                self._require_authorized()
            except DeploymentError as exc:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"authorization-{exc.kind}: {exc}")
            pointer = control.active(domain_key)
            current_seq = 0 if pointer is None else pointer.update_seq
            if current_seq != expected_seq:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"stale-seq: expected {expected_seq}, current is {current_seq}")
            read_endpoint = f"{slot.instance_url}/coa/query"
            try:
                new_seq = control.set_active(
                    domain_key,
                    release_id,
                    expected_seq=expected_seq,
                    operator=self._operator,
                    dataset=slot.dataset,
                    read_endpoint=read_endpoint,
                )
            except ControlConflictError as exc:
                self._slots.mark_failed(slot.instance_url, slot.dataset)
                return fail(f"conflict: {exc}")

            # 6. Serving bookkeeping; server-side seal of the read surface.
            self._slots.mark_serving(slot.instance_url, slot.dataset, domain_key)
            seal_note = ""
            try:
                self._runtime.seal_mode(slot.alias)
            except Exception as exc:  # switch already succeeded; record, don't roll back
                seal_note = f"seal-pending: {exc}"

            result = {
                "releaseId": release_id,
                "updateSeq": new_seq,
                "dataset": slot.dataset,
                "readEndpoint": read_endpoint,
                "slotAlias": slot.alias,
                "slotInstance": slot.instance_url,
            }
            if seal_note:
                result["sealNote"] = seal_note
            self._storage.advance_task(
                deployment_id,
                namespace_uuid,
                status="completed",
                result=result,
                expected_owner_job=deployment_id,
                expected_status="running",
                pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
            )
            return {"deploymentId": deployment_id, "releaseId": release_id, "status": "completed", **result}
        finally:
            if hasattr(control, "close"):
                control.close()

    def _clear_candidate(self, instance_url: str) -> None:
        """Delete every named graph and the default graph from the candidate.

        The deploy identity is the only writer; GSP deletes need ``?graph=`` for
        named graphs and ``?default`` for the default graph (a bare DELETE
        returns 405 on this Fuseki version).
        """
        endpoint = SlotEndpoint(base_url=instance_url, username=self._deploy_username, password=self._deploy_password)
        with httpx.Client(auth=(endpoint.username, endpoint.password), timeout=30, trust_env=False) as client:
            response = client.post(
                endpoint.url("query"),
                data={"query": "SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"},
            )
            response.raise_for_status()
            for binding in response.json().get("results", {}).get("bindings", []):
                client.delete(endpoint.url("data"), params={"graph": binding["g"]["value"]}).raise_for_status()
            client.delete(endpoint.url("data"), params={"default": ""}).raise_for_status()

    def resume_expired(self, namespace_uuid: str, deployment_id: str) -> dict[str, Any]:
        """Take over an expired deployment and converge without re-switching.

        If the pointer already moved to this release at the recorded sequence
        (the switch committed but the worker died before the terminal write),
        the task is completed from the recorded intent; otherwise the
        execution re-runs on top of the still-valid checks.
        """
        row = self._storage.get_deployment(deployment_id, namespace_uuid)
        if row is None:
            raise DeploymentError("not_found", f"Deployment {deployment_id!r} does not exist in this namespace.")
        release_id = str(row.get("release_id"))
        expected_seq = int(row.get("expectedSeq"))
        domain_key = self._domain_key(namespace_uuid)
        if row.get("status") in TERMINAL_STATES:
            return self._projection(row)

        import time as _time

        now = int(_time.time())
        try:
            self._storage.claim_lease(
                deployment_id,
                namespace_uuid,
                worker_id=f"deploy-{deployment_id[:8]}",
                lease_until=now + self._lease_seconds,
                mode="resume",
                now=now,
                pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
            )
        except Exception as exc:
            raise DeploymentError("conflict", f"Deployment {deployment_id!r} lease is still held.") from exc

        pointer = self._open_control().active(domain_key)
        if pointer is not None and pointer.active_release == release_id and pointer.update_seq == expected_seq + 1:
            self._storage.advance_task(
                deployment_id,
                namespace_uuid,
                status="completed",
                result={"releaseId": release_id, "updateSeq": pointer.update_seq, "recovered": True},
                expected_owner_job=deployment_id,
                expected_status="running",
                pk=self._storage.deployment_pk(namespace_uuid, deployment_id),
            )
            return {"deploymentId": deployment_id, "releaseId": release_id, "status": "completed", "recovered": True}
        return self.execute(namespace_uuid, deployment_id)

    def read(self, namespace_uuid: str, deployment_id: str) -> dict[str, Any]:
        """The deployment's status, verbatim from the row (D2 semantics)."""
        try:
            row = self._storage.get_deployment(deployment_id, namespace_uuid)
        except Exception as exc:
            raise DeploymentError("unavailable", f"Deployment store unavailable: {exc}") from exc
        if row is None:
            raise DeploymentError("not_found", f"Deployment {deployment_id!r} does not exist in this namespace.")
        return self._projection(row)

    @staticmethod
    def _jsonable(value: Any) -> Any:
        """DynamoDB maps read back numbers as Decimal; JSON cannot encode them."""
        from decimal import Decimal

        if isinstance(value, dict):
            return {key: LocalDeploymentService._jsonable(item) for key, item in value.items()}
        if isinstance(value, list):
            return [LocalDeploymentService._jsonable(item) for item in value]
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        return value

    @staticmethod
    def _projection(row: dict[str, Any]) -> dict[str, Any]:
        projection: dict[str, Any] = {
            "deploymentId": row.get("deployment_id"),
            "releaseId": row.get("release_id"),
            "status": row.get("status"),
        }
        if row.get("error"):
            projection["error"] = LocalDeploymentService._jsonable(row.get("error"))
        if row.get("result"):
            projection["result"] = LocalDeploymentService._jsonable(row.get("result"))
        return projection


__all__ = [
    "DEPLOY_OP",
    "AuthorizationDeniedError",
    "DependencyUnavailableError",
    "DeploymentError",
    "LocalDeploymentService",
    "SlotRuntime",
]
