# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Inducible source projection for vs-local-inducible-source-projection (EP-7).

The native console's Induce Ontology dialog reads
``GET /namespaces/{namespaceId}/sources`` and offers only sources whose
``status`` is ``APPROVED`` or ``COMPLETED``. The self-hosted scan pipeline
leaves a fully table-reviewed source at ``PENDING_REVIEW`` (design.md
Decision 4 of vs-jdbc-source-local), so such a source never appears in the
dialog even though ``data_catalog_endpoint.py`` already serves its approved
tables to the engine. This module projects those sources as ``APPROVED`` in
the LIST response only:

* read-only — the sources-table row, scan jobs, audits and review records are
  never written; the detail route keeps the native ``PENDING_REVIEW``;
* eligibility is re-evaluated on every read, with no cross-request cache;
* the table-approval predicate is ``data_catalog_endpoint.approved_databases``
  — the same one the engine's catalog fetch uses — so "inducible in the
  dialog" and "deliverable to induction" cannot drift apart. Column review is
  NOT required: the catalog serves a table's approved columns only, so a
  table approved with pending columns stays inducible;
* any storage failure fails closed: the native response passes through
  untouched rather than projecting an unverified source.

Bound only when ``INDUCIBLE_PROJECTION`` is enabled (and ``SOURCES_ROUTES``
already is, since ``SourceRoutes`` owns the response seam). The response is
re-serialized only when at least one ``items[].status`` actually changed;
otherwise the native bytes pass through by identity.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.parse
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("inducible_projection")

# The only template the projection applies to: the list route of the native
# sources route group. Detail/create/rescan/delete templates never project.
LIST_TEMPLATE = "/namespaces/{namespaceId}/sources"

_PENDING_REVIEW = "PENDING_REVIEW"
_APPROVED = "APPROVED"
_DATABASE = "DATABASE"

# The response post-processor seam SourceRoutes composes: one call per
# response, returning the (possibly rewritten) body bytes.
ResponsePostProcessor = Callable[[str, str, int, dict[str, str], bytes], bytes]


class InducibleSourceProjection:
    """Project fully table-reviewed PENDING_REVIEW sources as APPROVED."""

    def __init__(
        self,
        sources: Any,
        namespaces: Any,
        domain_id: str,
        read_assets: Callable[[str, str, str], list],
        approved_databases: Callable[[list], list[dict]],
        project_id_for: Callable[[Any, str], str | None],
    ) -> None:
        """Bind the storage handles and the native reader/predicates."""
        self._sources = sources
        self._namespaces = namespaces
        self._domain_id = domain_id
        self._read_assets = read_assets
        self._approved_databases = approved_databases
        self._project_id_for = project_id_for

    @classmethod
    def from_env(cls) -> InducibleSourceProjection | None:
        """Build the projection when ``INDUCIBLE_PROJECTION`` is on, else ``None``.

        Storage configuration follows ``data_catalog_endpoint``: the same
        table names, domain id and DynamoDB endpoint variables, so enabling
        the projection requires no environment beyond the running assembly.
        """
        if os.getenv("INDUCIBLE_PROJECTION", "").lower() not in {"1", "true", "yes"}:
            return None
        missing = [var for var in ("SOURCES_TABLE", "NAMESPACES_TABLE", "SMUS_DOMAIN_ID") if not os.getenv(var)]
        if missing:
            raise SystemExit(f"inducible_projection: INDUCIBLE_PROJECTION requires environment: {', '.join(missing)}")
        import boto3
        from coa_common.metadata_store.reader import read_assets_for_datasource
        from data_catalog_endpoint import AWS_REGION, DDB_ENDPOINT, DDB_KEY, DDB_SECRET

        resource = boto3.resource(
            "dynamodb",
            region_name=os.getenv("AWS_REGION", AWS_REGION),
            endpoint_url=os.getenv("AWS_ENDPOINT_URL_DYNAMODB", DDB_ENDPOINT),
            aws_access_key_id=DDB_KEY,
            aws_secret_access_key=DDB_SECRET,
        )
        return cls(
            resource.Table(os.environ["SOURCES_TABLE"]),
            resource.Table(os.environ["NAMESPACES_TABLE"]),
            os.environ["SMUS_DOMAIN_ID"],
            read_assets_for_datasource,
            _lazy_approved_databases,
            _lazy_project_id_for,
        )

    def project_response(
        self,
        method: str,
        template: str,
        raw_params: dict[str, str],
        status: int,
        resp_body: bytes,
    ) -> bytes:
        """Rewrite ``items[].status`` on the list route's 2xx response, else pass through.

        The response is re-serialized only when at least one source actually
        qualified: field sets, key order, pagination tokens and error bodies
        stay byte-identical on every other path.
        """
        if method != "GET" or template != LIST_TEMPLATE or not 200 <= status < 300 or not resp_body:
            return resp_body
        try:
            payload = json.loads(resp_body)
        except (TypeError, ValueError):
            return resp_body
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            return resp_body
        namespace_id = urllib.parse.unquote(raw_params.get("namespaceId", ""))
        changed = False
        for item in payload["items"]:
            if not isinstance(item, dict):
                continue
            if item.get("status") != _PENDING_REVIEW or item.get("sourceType") != _DATABASE:
                continue
            source_id = str(item.get("sourceId", "") or "")
            if not source_id:
                continue
            if self._qualifies(source_id, namespace_id):
                item["status"] = _APPROVED
                changed = True
        if not changed:
            return resp_body
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _qualifies(self, source_id: str, namespace_id: str) -> bool:
        """Re-check eligibility on this read: prescreen the row, verify the assets.

        Prescreen: the sources row's counters must agree (``tablesApproved``
        both above zero and equal to ``tablesDiscovered``) before any asset
        read. Verify: the native asset reader's tables must be non-empty and
        every table approved per the catalog endpoint's own predicate. Any
        storage failure, missing row or missing project fails closed.
        """
        try:
            row = self._sources.get_item(Key={"PK": f"NS#{namespace_id}", "SK": f"SRC#{source_id}"}).get("Item")
        except Exception as exc:  # noqa: BLE001 — fail closed on any storage failure
            logger.error("projection_source_row_failed source_id=%s error=%s", source_id, exc)
            return False
        if not row:
            return False
        try:
            approved = int(row.get("tablesApproved") or 0)
            discovered = int(row.get("tablesDiscovered") or 0)
        except (TypeError, ValueError):
            logger.error("projection_counter_unparsable source_id=%s", source_id)
            return False
        if approved <= 0 or approved != discovered:
            # A source with some approvals whose counters disagree is the one
            # drift shape that can silently suppress a projection; a never-
            # reviewed source (0 approved) is the normal pre-review state and
            # stays quiet.
            if approved > 0:
                logger.warning(
                    "projection_prescreen_skip source_id=%s tablesApproved=%s tablesDiscovered=%s",
                    source_id,
                    approved,
                    discovered,
                )
            return False
        try:
            project_id = self._project_id_for(self._namespaces, namespace_id)
            if not project_id:
                return False
            tables = self._read_assets(self._domain_id, project_id, source_id)
        except Exception as exc:  # noqa: BLE001 — fail closed on any storage failure
            logger.error("projection_asset_read_failed source_id=%s error=%s", source_id, exc)
            return False
        if not tables:
            return False
        approved_count = sum(len(db["tables"]) for db in self._approved_databases(tables))
        return approved_count == len(tables)


def _lazy_approved_databases(tables: list) -> list[dict]:
    """Import the catalog predicate on use so the disabled entry never loads it."""
    from data_catalog_endpoint import approved_databases

    return approved_databases(tables)


def _lazy_project_id_for(namespaces: Any, namespace_id: str) -> str | None:
    from data_catalog_endpoint import project_id_for

    return project_id_for(namespaces, namespace_id)
