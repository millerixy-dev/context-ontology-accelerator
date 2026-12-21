# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N03 server-driven round: the owner grant fails inside the REAL activation.

The full production stack runs in-process against the live ExtendDB endpoint,
the real slice SQLite state directory and the real Cedar authorization: the
``namespaces_dao.transact_write`` call is wrapped so the activation
transaction's owner-grant conditional put (ResourceRoleMappings) fails its
condition. Everything else — the reservation transaction, the SQLite
registration, the template snapshot — is untouched production behavior.

Evidence: the whole activation cancels (no partial commit), the reservation
and registration survive strongly read back, and after the fault is removed
the SAME request recovers into exactly one ACTIVE namespace with exactly one
owner grant and four role copies.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("COA_AUTH_ENDPOINT", "http://127.0.0.1:18080")
os.environ.setdefault("COA_AUTH_ENDPOINT_PORT", "18080")
os.environ.setdefault("COA_AUTH_REGION", "us-east-1")
os.environ.setdefault("COA_AUTH_ROLES_TABLE", "coa-poc-roles")
os.environ.setdefault("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("COA_AUTH_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
os.environ.setdefault("COA_AUTH_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
os.environ.setdefault("RRM_TABLE_NAME", os.environ.get("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings"))
os.environ.setdefault("ROLES_TABLE_NAME", os.environ.get("COA_AUTH_ROLES_TABLE", "coa-poc-roles"))

from live_common import Evidence  # noqa: E402

ACCEPTANCE = Path(__file__).resolve().parent
STATE = ACCEPTANCE / "state"
OUT = ACCEPTANCE / "out"
MAPPINGS_TABLE = os.environ["COA_AUTH_RRM_TABLE"]
ROLES_TABLE = os.environ["COA_AUTH_ROLES_TABLE"]
NAMESPACES_TABLE = "coa-console-02-namespaces"
UUID = uuid.uuid4().hex[:8]


def build_services() -> Any:
    from coa_common.aws_config import sync_boto_config
    from coa_common.dao import DynamoDBDAO
    from coa_local_control_plane.management import MANAGEMENT_OPERATOR, ManagementHandlers, ManagementServices
    from coa_local_control_plane.namespace_ops import create_namespace, get_namespace
    from coa_mcp.local_auth.endpoint import from_process_env, install
    from coa_mcp.local_auth.runtime import build_service
    from coa_model_runtime.control import LocalControl

    # Install the controlled ExtendDB endpoint environment first (same as cli).
    install(from_process_env())

    region = os.environ["AWS_REGION"]
    config = sync_boto_config()
    grants_dao = DynamoDBDAO(MAPPINGS_TABLE, region=region, config=config)
    roles_dao = DynamoDBDAO(ROLES_TABLE, region=region, config=config)
    namespaces_dao = DynamoDBDAO(NAMESPACES_TABLE, region=region, config=config)
    control_path = STATE / "control.sqlite3"
    return ManagementServices(
        authz=build_service(),
        namespaces_dao=namespaces_dao,
        roles_dao=roles_dao,
        mappings_dao=grants_dao,
        control_factory=lambda: LocalControl(control_path, admin_operators=frozenset({MANAGEMENT_OPERATOR})),
        trust_config_path=OUT / "trust.json",
        namespaces_table=NAMESPACES_TABLE,
        roles_table=ROLES_TABLE,
        mappings_table=MAPPINGS_TABLE,
        handlers=ManagementHandlers(create_namespace=create_namespace, get_namespace=get_namespace),
    )


def resolve_identity(deps: Any, alias: str) -> Any:
    from coa_mcp.local_auth.identity import InMemoryIdentityProvider, load_config

    config = load_config(deps.trust_config_path)
    return InMemoryIdentityProvider(config, alias).resolve()


def strong(dao: Any, pk: str, sk: str) -> dict | None:
    return dao.get({"PK": pk, "SK": sk}, consistent_read=True)


def owner_grant(deps: Any, ns_uuid: str) -> dict | None:
    """Strongly read the owner binding via the exact key the engine writes."""
    return deps.mappings_dao.get(
        {"PK": f"Namespace::{ns_uuid}#User::frank", "SK": "ROLE#namespace-owner"}, consistent_read=True
    )


def role_copies(deps: Any, ns_uuid: str) -> int:
    count = 0
    for role in ("namespace-owner", "data-steward", "data-analyst", "namespace-maintainer"):
        if strong(deps.roles_dao, f"NS#{ns_uuid}", f"ROLE#{role}") is not None:
            count += 1
    return count


def install_owner_fault(deps: Any) -> None:
    """Wrap transact_write so the activation's owner conditional put fails."""
    original = deps.namespaces_dao.transact_write

    def patched(items: list[dict[str, Any]]) -> Any:
        mutated = False
        new_items: list[dict[str, Any]] = []
        for item in items:
            put = item.get("Put")
            if (
                not mutated
                and put
                and put.get("TableName") == MAPPINGS_TABLE
                and put["Item"].get("SK") == "ROLE#namespace-owner"
            ):
                faulted = json.loads(json.dumps(item))
                faulted["Put"]["ConditionExpression"] = "#pk = :injected_missing"
                faulted["Put"]["ExpressionAttributeNames"] = {"#pk": "PK"}
                faulted["Put"]["ExpressionAttributeValues"] = {":injected_missing": "INJECTED-NEVER-TRUE"}
                new_items.append(faulted)
                mutated = True
            else:
                new_items.append(item)
        return original(new_items)

    deps.namespaces_dao.transact_write = patched  # type: ignore[method-assign]


def remove_owner_fault(deps: Any) -> None:
    """Restore the real transaction path (a fresh DAO avoids wrapper layers)."""
    from coa_common.aws_config import sync_boto_config
    from coa_common.dao import DynamoDBDAO

    region = os.environ["AWS_REGION"]
    deps.namespaces_dao = DynamoDBDAO(NAMESPACES_TABLE, region=region, config=sync_boto_config())


def main() -> None:
    from coa_local_control_plane.handlers import OperationError
    from coa_local_control_plane.namespace_ops import create_namespace

    evidence = Evidence(OUT / "n03-evidence.jsonl")
    deps = build_services()
    body = {
        "name": f"n03-inject-{UUID}",
        "displayName": "N03 owner-fault injection",
        "description": "activation owner condition injected to fail",
        "owner": "frank@example.com",
        "clientToken": f"n03-{UUID}",
    }

    # 1) First attempt: activation fails at the injected owner condition.
    install_owner_fault(deps)
    raised: OperationError | None = None
    try:
        create_namespace(deps=deps, identity=resolve_identity(deps, "admin"), restrictions=None, body=body)
    except OperationError as error:
        raised = error
    got = None if raised is None else {"status": raised.status, "reason": raised.reason, "stage": raised.stage}
    evidence.record(
        "n03.activation-owner-condition-failed",
        "409 request-in-progress after the owner conditional put fails",
        json.dumps(got, ensure_ascii=False),
        raised is not None and raised.status == 409 and raised.reason == "request-in-progress",
    )

    # 2) Strong reads: reservation and registration survived, nothing activated.
    reservation = strong(deps.namespaces_dao, f"NS_NAME#{body['name']}", "RESERVATION")
    ns_uuid = str(reservation.get("uuid", "")) if reservation else ""
    intent = strong(deps.namespaces_dao, str(reservation.get("requestKey", "")), "INTENT") if reservation else None
    metadata = strong(deps.namespaces_dao, f"NS#{ns_uuid}", "METADATA") if ns_uuid else None
    grant = owner_grant(deps, ns_uuid) if ns_uuid else None
    copies = role_copies(deps, ns_uuid) if ns_uuid else 0
    registration = None
    if ns_uuid:
        control = deps.control_factory()
        try:
            registration = control.resolve_namespace(ns_uuid)
        finally:
            control.close()
    evidence.record(
        "n03.no-partial-activation",
        "intent PENDING, metadata still RESERVED, no grant, no role copies, SQLite mapping present",
        json.dumps(
            {
                "reservation": bool(reservation),
                "intent_status": str(intent.get("status")) if intent else None,
                "metadata_status": str(metadata.get("status")) if metadata else None,
                "owner_grant": bool(grant),
                "role_copies": copies,
                "sqlite_mapping": getattr(registration, "domain_key", None) == body["name"],
            },
            ensure_ascii=False,
        ),
        bool(reservation)
        and intent is not None
        and str(intent.get("status")) == "PENDING"
        and metadata is not None
        and str(metadata.get("status")) == "RESERVED"
        and grant is None
        and copies == 0
        and getattr(registration, "domain_key", None) == body["name"],
    )

    # 3) Fault removed: the SAME request recovers into the SAME namespace.
    remove_owner_fault(deps)
    result = create_namespace(deps=deps, identity=resolve_identity(deps, "admin"), restrictions=None, body=body)
    recovered = result.body["namespace"]
    grant = owner_grant(deps, ns_uuid) if ns_uuid else None
    copies = role_copies(deps, ns_uuid) if ns_uuid else 0
    metadata = strong(deps.namespaces_dao, f"NS#{ns_uuid}", "METADATA") if ns_uuid else None
    evidence.record(
        "n03.recovery-same-request",
        "201 with the reserved UUID; exactly one owner grant and four role copies",
        json.dumps(
            {
                "status": result.status,
                "uuid_match": recovered["namespaceId"] == ns_uuid,
                "metadata_status": str(metadata.get("status")) if metadata else None,
                "owner_grant": bool(grant),
                "granted_by": grant.get("grantedBy") if grant else None,
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        result.status == 201
        and recovered["namespaceId"] == ns_uuid
        and metadata is not None
        and str(metadata.get("status")) == "ACTIVE"
        and grant is not None
        and str(grant.get("grantedBy")) == "admin"
        and copies == 4,
    )

    # 4) The intent is COMPLETED and replays identically (idempotent tail).
    replay = create_namespace(deps=deps, identity=resolve_identity(deps, "admin"), restrictions=None, body=body)
    evidence.record(
        "n03.completed-replay",
        "second identical request replays the saved 201",
        f"status={replay.status} replay_header={replay.headers.get('X-Idempotent-Replay')}",
        replay.status == 201 and replay.body == result.body,
    )

    evidence.close()
    print("N03 server-driven round complete")


if __name__ == "__main__":
    main()
