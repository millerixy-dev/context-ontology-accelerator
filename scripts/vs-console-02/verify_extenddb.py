# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Real ExtendDB verification for the provisioning engine's storage assumptions.

Runs against the live loopback endpoint through the exact production call path
(boto3 resource client ``transact_write_items`` with plain-value items, the
same ``DynamoDBDAO.transact_write`` invocation the engine uses):

- T1: one transaction writes one item into each of Roles, ResourceRoleMappings
  and Namespaces; all three are strongly read back.
- T2: the same three-table transaction with an injected conditional failure;
  every table stays untouched (no partial commit).
- T3: two threads race the three-item name reservation for the same namespace
  name; exactly one wins, the loser leaves no orphan rows.
- T4: two threads race the same intent (same request key); one wins, the
  other sees the conditional failure, and exactly one intent row exists.

Every case records one evidence line; the isolated verification keys are
removed at the end. This is task 4.2's first step: the cross-table commit and
rollback evidence the design requires BEFORE the full activation transaction
is trusted on ExtendDB.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PREFIX = "VSCONSOLE02-VERIFY"
TABLES = {
    "roles": os.environ.get("COA_AUTH_ROLES_TABLE", "coa-poc-roles"),
    "rrm": os.environ.get("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings"),
    "namespaces": os.environ.get("COA_CONSOLE02_NAMESPACES_TABLE", "coa-console-02-namespaces"),
}


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Evidence:
    """JSONL evidence writer with one line per case."""

    def __init__(self, path: Path) -> None:
        self._handle = path.open("w", encoding="utf-8")

    def record(self, case: str, expected: str, actual: str, ok: bool, **extra: object) -> None:
        self._handle.write(
            json.dumps({"case": case, "expected": expected, "actual": actual, "ok": ok, **extra}, ensure_ascii=False)
            + "\n"
        )
        self._handle.flush()
        marker = "PASS" if ok else "FAIL"
        log(f"{marker} {case}: {actual}")

    def close(self) -> None:
        self._handle.close()


def make_dao(table: str) -> Any:
    """One DynamoDBDAO bound through the production endpoint-install path."""
    from coa_common.dao import DynamoDBDAO

    return DynamoDBDAO(table, region=os.environ.get("COA_AUTH_REGION", "us-east-1"))


def strong_get(daos: dict[str, Any], table: str, pk: str, sk: str) -> dict | None:
    """Strongly consistent read of one item via the production DAO."""
    return daos[table].get({"PK": pk, "SK": sk}, consistent_read=True)


def three_table_items(
    namespaces_table: str, roles_table: str, mappings_table: str, marker: str, *, failing: bool
) -> list[dict]:
    """One transaction writing one item per table through the production shape.

    ``failing`` injects a condition that does not hold on the Roles item so the
    whole transaction must cancel. Plain Python values mirror the engine's
    ``DynamoDBDAO.transact_write`` items exactly.
    """
    return [
        {
            "Put": {
                "TableName": roles_table,
                "Item": {
                    "PK": f"{PREFIX}#ROLES",
                    "SK": f"ITEM#{marker}",
                    "name": f"verify-{marker}",
                    "cedarPolicy": "permit(principal, action, resource);",
                },
                "ConditionExpression": "attribute_not_exists(PK) AND attribute_not_exists(#n)",
                "ExpressionAttributeNames": {"#n": "name"},
            }
        },
        {
            "Put": {
                "TableName": mappings_table,
                "Item": {
                    "PK": f"{PREFIX}#RRM",
                    "SK": f"ITEM#{marker}",
                    "role": "namespace-owner",
                    "grantedBy": "verify",
                },
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
        {
            "Put": {
                "TableName": namespaces_table,
                "Item": {
                    "PK": f"NS_NAME#{PREFIX.lower()}-{marker}",
                    "SK": "RESERVATION",
                    "requestKey": f"VERIFY#{marker}",
                    "status": "PENDING"
                    if not failing
                    else "CONFIRMED",  # failing: precondition that will not hold later
                    "uuid": f"{marker}-uuid",
                },
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
        {
            "ConditionCheck": {
                "TableName": roles_table,
                "Key": {"PK": f"{PREFIX}#GATE", "SK": f"ROLE#{marker}"},
                "ConditionExpression": "attribute_not_exists(PK)" if failing else "attribute_exists(PK)",
            }
        },
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", default=str(REPO_ROOT / "scripts/vs-console-02/acceptance/out/extenddb-verification.jsonl")
    )
    args = parser.parse_args()

    # Production call path: the controlled endpoint environment installs first,
    # then the DAOs are built (same order the local API entry enforces).
    from coa_mcp.local_auth.endpoint import from_process_env, install

    install(from_process_env())

    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    evidence = Evidence(output)
    roles_table = TABLES["roles"]
    mappings_table = TABLES["rrm"]
    namespaces_table = TABLES["namespaces"]
    daos = {name: make_dao(table) for name, table in TABLES.items()}
    by_table = {table: daos[name] for name, table in TABLES.items()}
    client_api = daos["namespaces"]  # one endpoint, one transact path

    run = f"verify-{int(time.time())}"

    # T1: three-table commit, strong read-back on all three.
    marker = f"{run}-t1"
    # Both markers get a GATE item; the failing variant demands its absence.
    daos["roles"].put({"PK": f"{PREFIX}#GATE", "SK": f"ROLE#{run}-t1", "name": "gate"})
    daos["roles"].put({"PK": f"{PREFIX}#GATE", "SK": f"ROLE#{run}-t2", "name": "gate"})
    try:
        client_api.transact_write(
            three_table_items(namespaces_table, roles_table, mappings_table, marker, failing=False)
        )
        committed = (
            strong_get(by_table, roles_table, f"{PREFIX}#ROLES", f"ITEM#{marker}") is not None
            and strong_get(by_table, mappings_table, f"{PREFIX}#RRM", f"ITEM#{marker}") is not None
            and strong_get(by_table, namespaces_table, f"NS_NAME#{PREFIX.lower()}-{marker}", "RESERVATION") is not None
        )
        evidence.record(
            "T1-three-table-commit",
            "one item per table committed and strongly read back",
            "all three tables carry the committed items" if committed else "at least one table missed the item",
            committed,
        )
    except Exception as exc:  # noqa: BLE001  # evidence line records the failure type
        evidence.record("T1-three-table-commit", "commit succeeds", f"{type(exc).__name__}: {exc}", False)

    # T2: same shape with an injected failing condition; nothing may land.
    marker = f"{run}-t2"
    try:
        client_api.transact_write(
            three_table_items(namespaces_table, roles_table, mappings_table, marker, failing=True)
        )
        evidence.record("T2-three-table-cancel", "transaction raises", "transaction unexpectedly succeeded", False)
    except Exception as exc:
        code = type(exc).__name__
        response = getattr(exc, "response", None)
        error_info = response.get("Error") if isinstance(response, dict) else None
        detail = error_info.get("Code", code) if isinstance(error_info, dict) else code
        cancelled = ("Cancel" in detail or code == "TransactionCanceledException" or "Conditional" in detail) and all(
            strong_get(by_table, table, pk, sk) is None
            for table, pk, sk in (
                (roles_table, f"{PREFIX}#ROLES", f"ITEM#{marker}"),
                (mappings_table, f"{PREFIX}#RRM", f"ITEM#{marker}"),
                (namespaces_table, f"NS_NAME#{PREFIX.lower()}-{marker}", "RESERVATION"),
            )
        )
        evidence.record(
            "T2-three-table-cancel",
            "transaction cancelled and zero items in all three tables",
            f"code={detail}; roles/rrm/namespaces all absent"
            if cancelled
            else f"code={detail}; partial writes detected",
            cancelled,
        )

    # T3: concurrent same-name reservation — exactly one winner, no orphans.
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def race_reservation(worker: int) -> None:
        barrier.wait()
        try:
            client_api.transact_write(
                [
                    {
                        "Put": {
                            "TableName": namespaces_table,
                            "Item": {
                                "PK": f"NS_NAME#{PREFIX.lower()}-race",
                                "SK": "RESERVATION",
                                "requestKey": f"VERIFY#worker-{worker}",
                                "uuid": f"race-uuid-{worker}",
                                "status": "PENDING",
                            },
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": namespaces_table,
                            "Item": {
                                "PK": f"NS#race-uuid-{worker}",
                                "SK": "METADATA",
                                "namespaceId": f"race-uuid-{worker}",
                                "status": "RESERVED",
                            },
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                ]
            )
            outcomes.append(f"worker-{worker}:won")
        except Exception as exc:
            outcomes.append(f"worker-{worker}:{type(exc).__name__}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(race_reservation, range(2)))
    winners = [line for line in outcomes if line.endswith(":won")]
    reservation = strong_get(by_table, namespaces_table, f"NS_NAME#{PREFIX.lower()}-race", "RESERVATION")
    placeholders = [
        uuid
        for uuid in (f"race-uuid-{i}" for i in range(2))
        if strong_get(by_table, namespaces_table, f"NS#{uuid}", "METADATA") is not None
    ]
    one_winner = len(winners) == 1 and reservation is not None and len(placeholders) == 1
    evidence.record(
        "T3-concurrent-same-name",
        "exactly one winner; one reservation row; loser leaves no placeholder",
        f"outcomes={outcomes}; reservation uuid={reservation.get('uuid') if reservation else None}; "
        f"placeholders={placeholders}",
        one_winner,
    )

    # T4: concurrent same intent — one winner, exactly one intent row.
    intent_key = f"CREATE#{PREFIX}-t4"
    outcomes.clear()
    barrier = threading.Barrier(2)

    def race_intent(worker: int) -> None:
        barrier.wait()
        try:
            client_api.transact_write(
                [
                    {
                        "Put": {
                            "TableName": namespaces_table,
                            "Item": {
                                "PK": intent_key,
                                "SK": "INTENT",
                                "worker": worker,
                                "status": "PENDING",
                            },
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    }
                ]
            )
            outcomes.append(f"worker-{worker}:won")
        except Exception as exc:
            outcomes.append(f"worker-{worker}:{type(exc).__name__}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(race_intent, range(2)))
    intent_row = strong_get(by_table, namespaces_table, intent_key, "INTENT")
    one_intent = len([line for line in outcomes if line.endswith(":won")]) == 1 and intent_row is not None
    evidence.record(
        "T4-concurrent-same-intent",
        "exactly one winner; one intent row",
        f"outcomes={outcomes}; intent worker={intent_row.get('worker') if intent_row else None}",
        one_intent,
    )

    # T5/T6: the engine's real activation transaction against the real tables —
    # full commit, then an injected owner-grant failure that must cancel the
    # whole transaction and still recover on retry (task 4.2's ExtendDB gate).
    from coa_local_control_plane.management import MANAGEMENT_OPERATOR, ManagementServices
    from coa_local_control_plane.provisioning import (
        CreateIntent,
        activation_transaction,
        classify_activation_failure,
        read_intent,
        read_template_snapshot,
        register_domain_key,
        reserve,
    )
    from coa_model_runtime.control import LocalControl

    state_dir = Path(__file__).resolve().parent / "acceptance" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    control_path = state_dir / "control.sqlite3"
    probe = LocalControl(control_path, admin_operators=frozenset({MANAGEMENT_OPERATOR}))
    probe.close()

    engine_deps = ManagementServices(
        authz=None,
        namespaces_dao=daos["namespaces"],
        roles_dao=daos["roles"],
        mappings_dao=daos["rrm"],
        control_factory=lambda: LocalControl(control_path, admin_operators=frozenset({MANAGEMENT_OPERATOR})),
        trust_config_path=None,
        namespaces_table=namespaces_table,
        roles_table=roles_table,
        mappings_table=mappings_table,
    )
    import uuid as uuid_module

    stamp = int(time.time())
    verify_name = f"verify-ns-{stamp}"
    verify_uuid = str(uuid_module.uuid4())
    intent = CreateIntent.build(
        operator_id="verify-operator",
        client_token=f"verify-{stamp}",
        name=verify_name,
        owner_id="verify-owner",
        language="en",
        display_name="Verification",
        description="engine verification",
        content={"name": verify_name, "owner": "verify@example.com"},
    )
    metadata_item = {
        "PK": f"NS#{verify_uuid}",
        "SK": "METADATA",
        "namespaceId": verify_uuid,
        "name": verify_name,
        "displayName": "Verification",
        "description": "engine verification",
        "owner": "verify@example.com",
        "status": "ACTIVE",
        "language": "en",
        "sourceCount": 0,
        "createdAt": "2026-12-20T00:00:00Z",
        "updatedAt": "2026-12-20T00:00:00Z",
    }
    response_body = {"namespace": {"name": verify_name}}

    # T6 first: inject a pre-existing owner grant so the activation must cancel.
    from coa_common import sanitize_principal_key

    grant_pk = f"Namespace::{verify_uuid}#User::{sanitize_principal_key('verify-owner')}"
    daos["rrm"].put({"PK": grant_pk, "SK": "ROLE#namespace-owner", "role": "namespace-owner", "grantedBy": "inject"})
    reserve(engine_deps, intent, verify_uuid, "2026-12-20T00:00:00Z")
    register_domain_key(engine_deps, verify_uuid, verify_name)
    snapshot = read_template_snapshot(engine_deps)
    activation_failed = False
    try:
        daos["namespaces"].transact_write(
            activation_transaction(
                engine_deps,
                intent,
                verify_uuid,
                snapshot,
                metadata_item,
                response_body,
                created_at="2026-12-20T00:00:00Z",
                now="2026-12-20T00:00:00Z",
                deadline=999,
            )
        )
    except Exception as exc:
        classify_activation_failure(engine_deps, intent, exc)
        activation_failed = True
    pending = read_intent(daos["namespaces"], intent.request_key)
    metadata_row = strong_get(by_table, namespaces_table, f"NS#{verify_uuid}", "METADATA")
    metadata_status = metadata_row.get("status") if metadata_row is not None else None
    still_recoverable = (
        activation_failed
        and pending is not None
        and pending.status == "PENDING"
        and metadata_status == "RESERVED"
        and strong_get(by_table, mappings_table, grant_pk, "ROLE#namespace-owner") is not None
    )
    evidence.record(
        "T6-owner-failure-cancels",
        "activation cancels wholly; intent PENDING; metadata RESERVED; injected grant untouched",
        f"activation_failed={activation_failed}; intent={pending.status if pending else None}; "
        f"metadata={metadata_status}",
        still_recoverable,
    )

    # T5: clear the injection and let the same request complete exactly once.
    daos["rrm"].delete({"PK": grant_pk, "SK": "ROLE#namespace-owner"})
    daos["namespaces"].transact_write(
        activation_transaction(
            engine_deps,
            intent,
            verify_uuid,
            snapshot,
            metadata_item,
            response_body,
            created_at="2026-12-20T00:00:00Z",
            now="2026-12-20T00:00:00Z",
            deadline=999,
        )
    )
    completed = read_intent(daos["namespaces"], intent.request_key)
    copies = sum(
        1
        for role_id in ("namespace-owner", "namespace-maintainer", "data-steward", "data-analyst")
        if strong_get(by_table, roles_table, f"NS#{verify_uuid}", f"ROLE#{role_id}") is not None
    )
    grant = strong_get(by_table, mappings_table, grant_pk, "ROLE#namespace-owner")
    activated_metadata = strong_get(by_table, namespaces_table, f"NS#{verify_uuid}", "METADATA")
    confirmed_name = strong_get(by_table, namespaces_table, f"NS_NAME#{verify_name}", "RESERVATION")
    fully_committed = (
        completed is not None
        and completed.status == "COMPLETED"
        and completed.saved_response == response_body
        and copies == 4
        and grant is not None
        and grant.get("grantedBy") == "verify-operator"
        and activated_metadata is not None
        and activated_metadata.get("status") == "ACTIVE"
        and confirmed_name is not None
        and confirmed_name.get("status") == "CONFIRMED"
        and engine_deps.control_factory().resolve_namespace(verify_uuid) is not None
    )
    evidence.record(
        "T5-engine-activation-commits",
        "ACTIVE metadata + 4 copies + grant(grantedBy=operator) + CONFIRMED name + COMPLETED intent + SQLite record",
        f"completed={completed is not None and completed.status == 'COMPLETED'}; "
        f"copies={copies}; grant={'yes' if grant else 'no'}",
        fully_committed,
    )

    # Cleanup: remove every isolated verification key this run created.
    removed = 0
    for key in (
        {"PK": f"NS_NAME#{PREFIX.lower()}-{run}-t1", "SK": "RESERVATION"},
        {"PK": f"NS_NAME#{PREFIX.lower()}-race", "SK": "RESERVATION"},
        {"PK": "NS#race-uuid-0", "SK": "METADATA"},
        {"PK": "NS#race-uuid-1", "SK": "METADATA"},
        {"PK": intent_key, "SK": "INTENT"},
        {"PK": f"NS_NAME#{verify_name}", "SK": "RESERVATION"},
        {"PK": f"NS#{verify_uuid}", "SK": "METADATA"},
        {"PK": f"CREATE#{intent.request_key}", "SK": "INTENT"},
    ):
        if strong_get(by_table, namespaces_table, key["PK"], key["SK"]) is not None:
            daos["namespaces"].delete(key)
            removed += 1
    for _table, pk, sk in (
        (roles_table, f"{PREFIX}#ROLES", f"ITEM#{run}-t1"),
        (roles_table, f"{PREFIX}#GATE", f"ROLE#{run}-t1"),
        (roles_table, f"{PREFIX}#GATE", f"ROLE#{run}-t2"),
        (roles_table, f"NS#{verify_uuid}", "ROLE#namespace-owner"),
        (roles_table, f"NS#{verify_uuid}", "ROLE#namespace-maintainer"),
        (roles_table, f"NS#{verify_uuid}", "ROLE#data-steward"),
        (roles_table, f"NS#{verify_uuid}", "ROLE#data-analyst"),
    ):
        daos["roles"].delete({"PK": pk, "SK": sk})
        removed += 1
    daos["rrm"].delete({"PK": grant_pk, "SK": "ROLE#namespace-owner"})
    removed += 1
    control = engine_deps.control_factory()
    try:
        control._db.execute("DELETE FROM namespace_state WHERE domain_key = ?", (verify_name,))
        control._db.execute("DELETE FROM ontologies WHERE domain_key = ?", (verify_name,))
        control._db.execute("DELETE FROM namespaces WHERE uuid = ?", (verify_uuid,))
        control._db.commit()
    finally:
        control.close()
    log(f"cleaned {removed} verification rows")

    evidence.close()
    print(f"evidence written to {output}")


if __name__ == "__main__":
    main()
