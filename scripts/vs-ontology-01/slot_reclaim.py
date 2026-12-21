"""Reclaim non-serving Fuseki candidate slots for local acceptance.

The slot registry only hands a deployment a ``free`` slot. After every
successful switch the previous serving slot becomes ``retained`` (in-flight
readers may still reference it), and a failed candidate becomes ``dirty``
(uncertain content). Both return to the pool only through this explicit
operator action, which is safe for the local acceptance because the active
read surface is the ``serving`` slot and this script never touches one.

Writes are paused by construction: the acceptance drives deployments one at a
time, and ``occupied`` slots (in-flight claims) are refused here as well.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from coa_local_control_plane.ontology_slots import (
    STATUS_FREE,
    STATUS_OCCUPIED,
    STATUS_SERVING,
    SlotRegistry,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--control-state-dir",
        default=str(Path.home() / ".config/coa/regression/onto01"),
        help="the control state directory that owns slot-registry.sqlite3",
    )
    parser.add_argument(
        "--domain",
        default=None,
        help="only reclaim slots last used by this domain key",
    )
    args = parser.parse_args()

    registry = SlotRegistry(Path(args.control_state_dir))
    reclaimed: list[str] = []
    skipped: dict[str, str] = {}
    for slot in registry.slots():
        if slot.status == STATUS_SERVING:
            skipped[slot.alias] = "serving (active read surface)"
            continue
        if slot.status == STATUS_OCCUPIED:
            skipped[slot.alias] = "occupied (in-flight deployment)"
            continue
        if slot.status == STATUS_FREE:
            skipped[slot.alias] = "already free"
            continue
        if args.domain and slot.domain_key and slot.domain_key != args.domain:
            skipped[slot.alias] = f"belongs to {slot.domain_key!r}"
            continue
        registry.reclaim(
            slot.instance_url,
            slot.dataset,
            operator="vs-ontology-01-acceptance",
            confirm_drained=True,
        )
        reclaimed.append(slot.alias)
    print(json.dumps({"reclaimed": reclaimed, "skipped": skipped}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
