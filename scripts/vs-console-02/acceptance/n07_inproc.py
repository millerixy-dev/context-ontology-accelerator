# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""N07 injection round: a template edited BETWEEN validation and activation.

The production stack runs in-process against the live endpoint like N03. The
``namespaces_dao.transact_write`` wrapper mutates one template row right
before the activation transaction executes, so the transaction's own
template ConditionCheck (content must equal the validated snapshot) cancels
the WHOLE application. Evidence: nothing activates, the pending reservation
survives, and after the template is restored the same request completes with
the reserved UUID, one grant and four copies.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_common import Evidence  # noqa: E402
from n03_live import (  # noqa: E402
    OUT,
    ROLES_TABLE,
    build_services,
    resolve_identity,
    role_copies,
    strong,
)


def main() -> None:
    from coa_local_control_plane.handlers import OperationError
    from coa_local_control_plane.namespace_ops import create_namespace

    deps = build_services()
    evidence = Evidence(OUT / "n07-evidence.jsonl")
    suffix = uuid.uuid4().hex[:8]
    body = {
        "name": f"n07-template-change-{suffix}",
        "displayName": "N07 template edited after validation",
        "description": "template ConditionCheck injected to fail",
        "owner": "frank@example.com",
        "clientToken": f"n07-change-{suffix}",
    }

    namespaces_dao = deps.namespaces_dao
    original_transact = namespaces_dao.transact_write

    from coa_common.aws_config import sync_boto_config
    from coa_common.dao import DynamoDBDAO

    roles_dao = DynamoDBDAO(ROLES_TABLE, region="us-east-1", config=sync_boto_config())
    template_original = strong(roles_dao, "NAMESPACE_TEMPLATE", "ROLE#data-analyst")
    assert template_original is not None

    def patched(items: list[dict[str, Any]]) -> Any:
        # The activation transaction is recognizable by its template
        # ConditionChecks; a reservation transaction (3 items) passes through.
        is_activation = any("ConditionCheck" in item for item in items)
        if is_activation:
            # Mutate one template AFTER the snapshot was validated: the
            # transaction's own ConditionCheck (cedarPolicy/name/scope) must
            # cancel everything.
            mutated = dict(template_original)
            mutated["cedarPolicy"] = f"{template_original['cedarPolicy']}\n// edited after validation"
            roles_dao.put(mutated)
        return original_transact(items)

    namespaces_dao.transact_write = patched  # type: ignore[method-assign]

    # 1) The create fails: the transaction cancels on the template check.
    raised: OperationError | None = None
    try:
        create_namespace(deps=deps, identity=resolve_identity(deps, "admin"), restrictions=None, body=body)
    except OperationError as error:
        raised = error
    got = None if raised is None else {"status": raised.status, "reason": raised.reason}
    evidence.record(
        "n07.template-change-cancels-activation",
        "409 request-in-progress; the transaction cancelled on its own template check",
        json.dumps(got, ensure_ascii=False),
        raised is not None and raised.status == 409 and raised.reason == "request-in-progress",
    )

    # 2) Nothing activated; the pending reservation survived.
    reservation = strong(deps.namespaces_dao, f"NS_NAME#{body['name']}", "RESERVATION")
    ns_uuid = str(reservation.get("uuid", "")) if reservation else ""
    metadata = strong(deps.namespaces_dao, f"NS#{ns_uuid}", "METADATA") if ns_uuid else None
    grant = (
        deps.mappings_dao.get(
            {"PK": f"Namespace::{ns_uuid}#User::frank", "SK": "ROLE#namespace-owner"}, consistent_read=True
        )
        if ns_uuid
        else None
    )
    copies = role_copies(deps, ns_uuid) if ns_uuid else 0
    evidence.record(
        "n07.template-change-no-activation",
        "metadata still RESERVED, no grant, no role copies",
        json.dumps(
            {
                "metadata_status": str(metadata.get("status")) if metadata else None,
                "owner_grant": bool(grant),
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        metadata is not None and str(metadata.get("status")) == "RESERVED" and grant is None and copies == 0,
    )

    # 3) Restore the template and replay the same request.
    namespaces_dao.transact_write = original_transact  # type: ignore[method-assign]
    roles_dao.put(template_original)

    result = create_namespace(deps=deps, identity=resolve_identity(deps, "admin"), restrictions=None, body=body)
    recovered_uuid = result.body["namespace"]["namespaceId"]
    grant = (
        deps.mappings_dao.get(
            {"PK": f"Namespace::{ns_uuid}#User::frank", "SK": "ROLE#namespace-owner"}, consistent_read=True
        )
        if ns_uuid
        else None
    )
    copies = role_copies(deps, ns_uuid) if ns_uuid else 0
    metadata = strong(deps.namespaces_dao, f"NS#{ns_uuid}", "METADATA") if ns_uuid else None
    evidence.record(
        "n07.template-change-recovery",
        "201 with the reserved UUID after restoration; one grant, four copies",
        json.dumps(
            {
                "status": result.status,
                "uuid_match": recovered_uuid == ns_uuid,
                "metadata_status": str(metadata.get("status")) if metadata else None,
                "owner_grant": bool(grant),
                "role_copies": copies,
            },
            ensure_ascii=False,
        ),
        result.status == 201
        and recovered_uuid == ns_uuid
        and metadata is not None
        and str(metadata.get("status")) == "ACTIVE"
        and bool(grant)
        and copies == 4,
    )

    # 4) The template row is byte-identical to its pre-drill state.
    restored = strong(roles_dao, "NAMESPACE_TEMPLATE", "ROLE#data-analyst")
    assert restored is not None
    evidence.record(
        "n07.template-restored",
        "the mutated template policy is back to its original value",
        f"cedarPolicy_tail={str(restored.get('cedarPolicy', ''))[-40:]!r}",
        str(restored.get("cedarPolicy")) == str(template_original.get("cedarPolicy")),
    )

    evidence.close()
    print("N07 injection round complete")


if __name__ == "__main__":
    main()
