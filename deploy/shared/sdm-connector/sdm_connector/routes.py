# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Sources route group specialized for the SDM dedicated entry (VS-SDM-01, EP1).

``SourceRoutes`` loads the native sources handler for every sources template
through one private seam — ``_load_handler`` — so this subclass changes nothing
about routing, preflight, credential-alias or projection behavior; it only
swaps in the ``BindingGuard``-wrapped handler. That seam is private and
unsupported API: its signature and call order are pinned by tests, and a
native-side refactor that moves the handler binding away from ``__init__``
fails loudly here instead of silently bypassing the guard.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_ENGINE_LOCAL_DIR = Path(__file__).resolve().parents[3] / "macos" / "vs-onto-engine-local"
if str(_ENGINE_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_LOCAL_DIR))

from api_entry import SourceRoutes  # noqa: E402 — deploy-local sibling module

from sdm_connector.guard import BindingGuard  # noqa: E402
from sdm_connector.registry import ConnectorRegistry  # noqa: E402


class SdmSourceRoutes(SourceRoutes):
    """Every sources template dispatches through the trusted-binding guard."""

    def __init__(
        self, registry: ConnectorRegistry, spec_dir: Path | None = None, *, scan_table: str | None = None
    ) -> None:
        """Wrap every sources handler with the guard; refuse any unwrapped seam."""
        self._registry = registry
        self._scan_table = scan_table
        super().__init__(spec_dir) if spec_dir is not None else super().__init__()
        unwrapped = sorted(
            template
            for template, (_methods, handler) in self._handlers.items()
            if not isinstance(handler, BindingGuard)
        )
        if unwrapped:
            raise SystemExit(f"sdm source routes not guard-wrapped: {unwrapped}")

    def _load_handler(self):
        # Native sources Lambda, imported unmodified and lazy like the base
        # class; the guard in front of it is the whole point of this subclass.
        from coa_sources.api import sources_handler

        native = sources_handler.handler
        if self._scan_table is not None:
            from coa_common.dao import DynamoDBDAO

            native = sources_handler.handler_with_scan_dao(
                DynamoDBDAO(self._scan_table, region=os.environ["AWS_REGION"])
            )
        return BindingGuard(self._registry, native)
