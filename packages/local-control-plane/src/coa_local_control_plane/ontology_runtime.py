# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Storage-backed processors for the local ontology request gate.

The gate builds the six native ontology bindings and the eight local-model
bindings before anything runs. This module supplies the processors that turn
those authorized requests into calls on the already-validated storage, upload,
executor, revision, release and deployment services. It is opt-in (the CLI
``--enable-ontology-runtime`` switch) so the fail-closed 503 processors remain
the default for contract-only startup tests.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from coa_common.idempotency import IdempotencyStore
from coa_mcp.local_auth.service import DENIED, SERVICE_UNAVAILABLE
from coa_model_runtime.artifacts import LocalArtifacts
from coa_model_runtime.control import LocalControl

from .domain_state import read_namespace_state
from .handlers import OperationError, OperationResult
from .local_model import (
    LocalModelContractError,
    canonicalize_deployment_create,
    canonicalize_release_create,
    canonicalize_revision_create,
    validate_pagination,
)
from .local_revisions import OPERATOR, LocalRevisionService, RevisionError
from .ontology_deploy import (
    AuthorizationDeniedError,
    DependencyUnavailableError,
    DeploymentError,
    LocalDeploymentService,
    SlotRuntime,
)
from .ontology_executor import ExecutorError, OntologyExecutor
from .ontology_graph import GraphReadError, read_class, read_ingest_status, read_overview
from .ontology_release import LocalReleaseService, ReleaseError
from .ontology_replay import IdempotentWrites, ReplayError
from .ontology_slots import SlotError, SlotRegistry
from .ontology_storage import OntologyStorage
from .ontology_uploads import (
    IdempotencyConflictError,
    UploadBindingError,
    UploadService,
)

SLOT_URLS = {"a": "http://127.0.0.1:3033", "b": "http://127.0.0.1:3034"}
SLOT_DATASET = "coa"
_LOG = logging.getLogger(__name__)


def _result(status: int, body: dict[str, Any], reason: str = "ok") -> OperationResult:
    return OperationResult(status=status, body=body, reason=reason)


def _error(status: int, reason: str, message: str) -> OperationError:
    return OperationError(status=status, reason=reason, message=message)


def _raise_for(exc: Exception) -> None:
    """Translate a service failure into the modeled gate error."""
    if isinstance(exc, UploadBindingError):
        status = 400 if exc.kind in {"bad_request", "bad_key"} else 409
        raise _error(status, exc.kind, str(exc)) from exc
    if isinstance(exc, IdempotencyConflictError):
        status = 503 if exc.kind == "unavailable" else 409
        raise _error(status, exc.kind, str(exc)) from exc
    if isinstance(exc, GraphReadError):
        status = {"not_found": 404, "ambiguous": 409, "unavailable": 503}.get(exc.kind, 503)
        raise _error(status, exc.kind, str(exc)) from exc
    if isinstance(exc, (RevisionError, ReleaseError, ReplayError)):
        kind = exc.kind
        status = {
            "not_found": 404,
            "forbidden": 403,
            "unavailable": 503,
            "service-unavailable": 503,
        }.get(kind, 409)
        raise _error(status, kind, str(exc)) from exc
    if isinstance(exc, DeploymentError):
        status = {
            "forbidden": 403,
            "not_found": 404,
            "unavailable": 503,
        }.get(exc.kind, 409)
        raise _error(status, exc.kind, str(exc)) from exc
    if isinstance(exc, (AuthorizationDeniedError,)):
        raise _error(403, "authorization-forbidden", str(exc)) from exc
    if isinstance(exc, (DependencyUnavailableError, SlotError, ExecutorError)):
        raise _error(503, "service-unavailable", str(exc)) from exc
    if isinstance(exc, LocalModelContractError):
        raise _error(400, "invalid-request", str(exc)) from exc
    _LOG.exception("local ontology operation failed: %s", type(exc).__name__)
    raise _error(503, "service-unavailable", "The local ontology operation could not be completed.") from exc


def _principal(identity: Any) -> str:
    principal_id = str(getattr(identity, "user_id", "") or "")
    if not principal_id:
        raise _error(401, "unauthenticated", "No principal is bound to this request.")
    return principal_id


def _int_param(query: Mapping[str, str], name: str, default: int) -> int:
    raw = query.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise _error(400, "invalid-request", f"{name} must be an integer.") from exc


def _bool_param(query: Mapping[str, str], name: str) -> bool:
    return str(query.get(name, "")).lower() in {"1", "true", "yes"}


def _encode_offset(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode("utf-8")).decode("ascii")


def _decode_offset(token: str | None) -> int:
    if not token:
        return 0
    try:
        return int(base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise _error(400, "invalid-request", "nextToken is malformed.") from exc


def _page(items: list[dict[str, Any]], query: Mapping[str, str]) -> dict[str, Any]:
    limit, token = validate_pagination(query)
    offset = _decode_offset(token)
    page = items[offset : offset + limit]
    body: dict[str, Any] = {"items": page}
    if offset + limit < len(items):
        body["nextToken"] = _encode_offset(offset + limit)
    return body


def build_ontology_runtime(
    *,
    control_state_dir: Path | str,
    authz: Any,
    namespaces_dao: Any,
    store: IdempotencyStore,
    background: Callable[[Callable[[], None]], Any],
    slots_script: Path | str,
    fuseki_password: str,
) -> tuple[dict[str, Callable[..., Any]], dict[str, Callable[..., Any]]]:
    """Build the six ontology and eight local-model processors.

    The returned callables accept the keyword arguments the gate passes to an
    operation processor and return :class:`OperationResult` values or raise
    :class:`OperationError`. Every service is bound once; per-request identity
    is carried by the closures, never by a shared mutable principal.
    """
    state_dir = Path(control_state_dir)
    storage = OntologyStorage()
    # Materialize the native table resource here, while the CLI has the
    # ontology endpoint installed. The gate restores the authorization endpoint
    # immediately after this builder returns; a lazy first request would
    # otherwise bind the ontology table to the wrong loopback instance.
    storage._native._get_table()
    storage._native._get_dao()
    uploads = UploadService(storage)
    revisions = LocalRevisionService(storage, state_dir)
    releases = LocalReleaseService(state_dir)
    artifacts = LocalArtifacts(state_dir)
    idem_store = store

    registry = SlotRegistry(state_dir)
    for alias, url in SLOT_URLS.items():
        registry.register_slot(alias, url, SLOT_DATASET)
    slots_runtime = SlotRuntime(slots_script)

    def open_control() -> LocalControl:
        return LocalControl(state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))

    def domain_key(namespace: str) -> str:
        control = open_control()
        try:
            record = control.resolve_namespace(namespace)
        finally:
            control.close()
        if record is None:
            raise _error(404, "namespace-not-found", "Namespace not found")
        return record.domain_key

    def authorize(namespace: str, identity: Any, action: str = "manageOntology") -> None:
        try:
            state = read_namespace_state(namespaces_dao, namespace)
            decision = authz.require_on_resource(
                identity, action, namespace, resource_type="Ontology", context=state.context
            )
        except Exception as exc:  # noqa: BLE001 - any dependency failure closes the operation
            raise DependencyUnavailableError(str(exc)) from exc
        if decision.code == SERVICE_UNAVAILABLE:
            raise DependencyUnavailableError("The authorization backend is not readable right now.")
        if not decision.allowed or decision.code == DENIED:
            raise AuthorizationDeniedError("Access denied for this operation.")

    def schedule(fn: Callable[[], None]) -> None:
        def run() -> None:
            try:
                fn()
            except Exception:  # noqa: BLE001 - background work reports through the task row
                return

        background(run)

    # ------------------------------------------------------------------
    # Six native ontology operations

    def list_ontologies(**kwargs: Any) -> OperationResult:
        query = kwargs.get("query_params") or {}
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        limit, token = validate_pagination(query)
        offset = _decode_offset(token)
        rows = list(storage._native.list_ontologies_registry(namespace))
        records: list[dict[str, Any]] = []
        for row in rows:
            if row.get("parseStatus") != "loaded":
                continue
            records.append(
                {
                    "ontologyId": str(row.get("ontology_id") or ""),
                    "uri": row.get("uri"),
                    "parseStatus": row.get("parseStatus"),
                    "registrationId": row.get("registrationId"),
                }
            )
        page = records[offset : offset + limit]
        body: dict[str, Any] = {"ontologies": page}
        if offset + limit < len(records):
            body["nextToken"] = _encode_offset(offset + limit)
        return _result(200, body)

    def issue_upload(**kwargs: Any) -> OperationResult:
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        body = kwargs.get("body") or {}
        try:
            issued = uploads.issue(namespace, principal_id=_principal(kwargs.get("identity")), body=body)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(200, issued)

    def ingest_from_s3(**kwargs: Any) -> OperationResult:
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        ontology_id = str((kwargs.get("path_params") or {}).get("ontologyId") or "")
        body = dict(kwargs.get("body") or {})
        identity = kwargs.get("identity")
        principal = _principal(identity)
        client_token = str(body.get("clientToken") or "")
        try:
            if client_token:
                accepted = uploads.accept_idempotent(
                    namespace,
                    ontology_id,
                    principal_id=principal,
                    body=body,
                    client_token=client_token,
                    store=idem_store,
                )
                replayed = bool(accepted.get("replayed"))
            else:
                accepted = uploads.accept(namespace, ontology_id, principal_id=principal, body=body)
                replayed = False
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
            raise

        def execute() -> None:
            executor = OntologyExecutor(
                storage,
                final_authz=lambda _job, ns, _oid: authorize(ns, identity, "manageOntology"),
            )
            executor.run(namespace)

        if not replayed:
            schedule(execute)
        job = {
            "jobId": accepted.get("jobId"),
            "ontologyId": ontology_id,
            "status": accepted.get("status", "pending"),
        }
        return _result(202, {"result": job}, "accepted")

    def ingest_status(**kwargs: Any) -> OperationResult:
        params = kwargs.get("path_params") or {}
        namespace = str(params.get("namespaceId") or "")
        ontology_id = str(params.get("ontologyId") or "")
        job_id = str(params.get("jobId") or "")
        try:
            status = read_ingest_status(storage, namespace, ontology_id, job_id)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(200, {"result": status})

    def overview(**kwargs: Any) -> OperationResult:
        query = kwargs.get("query_params") or {}
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        ontology_id = str(query.get("ontologyId") or "")
        if not ontology_id:
            raise _error(400, "invalid-request", "ontologyId is required.")
        try:
            body = read_overview(
                storage,
                namespace,
                ontology_id,
                limit=_int_param(query, "limit", 50),
                offset=_int_param(query, "offset", 0),
                sample=_bool_param(query, "sample"),
            )
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(200, body)

    def class_vertex(**kwargs: Any) -> OperationResult:
        query = kwargs.get("query_params") or {}
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        uri = str(query.get("uri") or "")
        if not uri:
            raise _error(400, "invalid-request", "uri is required.")
        try:
            vertex = read_class(storage, namespace, uri, registration_id=query.get("registrationId") or None)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        edges = [
            {
                "predicate": edge.get("predicate"),
                "target": (edge.get("neighbor") or {}).get("uri"),
                "kind": (edge.get("neighbor") or {}).get("kind"),
            }
            for edge in vertex.get("edges", [])
        ]
        return _result(200, {**vertex, "edges": edges})

    # ------------------------------------------------------------------
    # Local-model reads and writes

    def list_revisions(**kwargs: Any) -> OperationResult:
        query = kwargs.get("query_params") or {}
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        try:
            key = domain_key(namespace)
            root = state_dir / "ontologies" / key / "definitions"
            items: list[dict[str, Any]] = []
            if root.is_dir():
                for ontology_dir in sorted(root.iterdir()):
                    if not ontology_dir.is_dir():
                        continue
                    ontology_id = unquote(ontology_dir.name)
                    if query.get("ontologyId") and query["ontologyId"] != ontology_id:
                        continue
                    for revision_dir in sorted(ontology_dir.iterdir()):
                        if not revision_dir.is_dir() or not revision_dir.name.startswith("v"):
                            continue
                        provenance_path = revision_dir / "provenance.json"
                        provenance: dict[str, Any] = {}
                        if provenance_path.is_file():
                            provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
                        items.append(
                            {
                                "revisionId": revision_dir.name,
                                "ontologyId": ontology_id,
                                "digest": provenance.get("contentDigest"),
                                "createdAt": datetime.fromtimestamp(revision_dir.stat().st_mtime, tz=UTC).isoformat(),
                                "source": {
                                    "registrationId": provenance.get("registrationId"),
                                    "ontologyId": ontology_id,
                                },
                            }
                        )
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(200, _page(items, query))

    def create_revision(**kwargs: Any) -> OperationResult:
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        identity = kwargs.get("identity")
        body = canonicalize_revision_create(kwargs.get("body"))
        writes = IdempotentWrites(
            state_dir,
            revisions=revisions,
            releases=releases,
            store=idem_store,
            authorizer=lambda: authorize(namespace, identity, "manageOntology"),
        )
        try:
            receipt = writes.create_revision(namespace, _principal(identity), body)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(201, receipt, "created")

    def release_detail(namespace: str, release_id: str) -> dict[str, Any]:
        control = open_control()
        try:
            key = domain_key(namespace)
            if release_id not in control.releases(key):
                raise _error(404, "release-not-found", f"Release {release_id!r} was not found.")
            active = control.active(key)
            graphs = [
                {
                    "ontologyId": record.ontology_id,
                    "revision": record.revision,
                    "graphIri": record.graph_iri,
                }
                for record in control.release_graphs(key, release_id)
            ]
            update_seq = 0
            for deployment in control.deployment_history(key):
                if deployment.release == release_id:
                    update_seq = max(update_seq, deployment.update_seq)
            manifest = artifacts.read_release_manifest(key, release_id) or {}
            return {
                "releaseId": release_id,
                "manifestSha256": manifest.get("manifestSha256") or control.release_digest(key, release_id),
                "status": "active" if active is not None and active.active_release == release_id else "retained",
                "updateSeq": update_seq,
                "graphs": graphs,
            }
        finally:
            control.close()

    def list_releases(**kwargs: Any) -> OperationResult:
        query = kwargs.get("query_params") or {}
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        try:
            key = domain_key(namespace)
            control = open_control()
            try:
                active = control.active(key)
                items = [release_detail(namespace, release_id) for release_id in control.releases(key)]
            finally:
                control.close()
            body = _page(items, query)
            body["activeReleaseId"] = None if active is None else active.active_release
            body["updateSeq"] = 0 if active is None else active.update_seq
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, OperationError):
                raise
            _raise_for(exc)
        return _result(200, body)

    def get_release(**kwargs: Any) -> OperationResult:
        params = kwargs.get("path_params") or {}
        namespace = str(params.get("namespaceId") or "")
        release_id = str(params.get("releaseId") or "")
        try:
            body = release_detail(namespace, release_id)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, OperationError):
                raise
            _raise_for(exc)
        return _result(200, body)

    def create_release(**kwargs: Any) -> OperationResult:
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        identity = kwargs.get("identity")
        body = canonicalize_release_create(kwargs.get("body"))
        writes = IdempotentWrites(
            state_dir,
            revisions=revisions,
            releases=releases,
            store=idem_store,
            authorizer=lambda: authorize(namespace, identity, "manageOntology"),
        )
        try:
            receipt = writes.create_release(namespace, _principal(identity), body)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(201, receipt, "created")

    def deployment_service(namespace: str, identity: Any) -> LocalDeploymentService:
        return LocalDeploymentService(
            storage,
            state_dir,
            slots=registry,
            runtime=slots_runtime,
            deploy_password=fuseki_password,
            authorizer=lambda: authorize(namespace, identity, "manageOntology"),
            idempotency_store=idem_store,
        )

    def create_deployment(**kwargs: Any) -> OperationResult:
        namespace = str((kwargs.get("path_params") or {}).get("namespaceId") or "")
        identity = kwargs.get("identity")
        body = canonicalize_deployment_create(kwargs.get("body"))
        service = deployment_service(namespace, identity)
        try:
            receipt = service.submit(namespace, _principal(identity), body)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        deployment_id = str(receipt.get("deploymentId") or "")

        def execute() -> None:
            service.execute(namespace, deployment_id)

        schedule(execute)
        return _result(202, receipt, "accepted")

    def get_deployment(**kwargs: Any) -> OperationResult:
        params = kwargs.get("path_params") or {}
        namespace = str(params.get("namespaceId") or "")
        deployment_id = str(params.get("deploymentId") or "")
        try:
            body = deployment_service(namespace, kwargs.get("identity")).read(namespace, deployment_id)
        except Exception as exc:  # noqa: BLE001
            _raise_for(exc)
        return _result(200, body)

    ontology_processors: dict[str, Callable[..., Any]] = {
        "ListOntologies": list_ontologies,
        "GetOntologyUploadUrl": issue_upload,
        "IngestOntologyFromS3": ingest_from_s3,
        "GetIngestStatus": ingest_status,
        "GetOntologyOverview": overview,
        "GetGraphClass": class_vertex,
    }
    local_model_processors: dict[str, Callable[..., Any]] = {
        "LocalModelGetClass": class_vertex,
        "LocalModelListRevisions": list_revisions,
        "LocalModelCreateRevision": create_revision,
        "LocalModelListReleases": list_releases,
        "LocalModelCreateRelease": create_release,
        "LocalModelGetRelease": get_release,
        "LocalModelCreateDeployment": create_deployment,
        "LocalModelGetDeployment": get_deployment,
    }
    return ontology_processors, local_model_processors
