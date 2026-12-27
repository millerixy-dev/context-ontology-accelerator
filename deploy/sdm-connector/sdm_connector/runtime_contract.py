# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The frozen runtime contract one approved model is queried under (VS-SDM-07, EP7.1).

Discovery records, per ``(namespace, source, code)``, the published identity a
scan verified: the console resource id (``viewId``), the published code, the
logical table and the query declaration (``queryProtocol``). Those fields are
the *approved* runtime contract — the only facts a query execution may address.
This module is the one place that turns an approved snapshot into:

* the frozen :class:`ModelRuntimeContract` a plan may cite (the approved query
  path, page ceiling and page-end semantics — never re-derived from a live
  read), and
* the live api-protocol reader that polls the console **by the trusted
  ``viewId``**, so a model whose published code differs from its resource id
  (S00017H vs ``item_material_requirement``) is still audited at its own
  console resource.

A manifest entry without a trusted ``viewId``, a contract digest or an
approved query declaration is refused — the resolver never guesses an address
or falls back to the published code. Every refusal happens before any business
read and carries a stable reason in the executor's refusal taxonomy.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sdm_connector.api_client import SdmApiClient
from sdm_connector.query_executor import SdmExecutionRefused
from sdm_connector.version_manifest import VersionManifest

_PATH_CHARACTERS = "A-Za-z0-9._~/-"


@dataclass(frozen=True)
class ModelRuntimeContract:
    """The approved per-model runtime facts one execution binding freezes.

    ``view_id`` is the console resource id the metadata reads poll;
    ``code`` is the published code the business query path is addressed by.
    ``query_path``, ``max_page_size`` and ``page_end_semantics`` come from the
    discovery snapshot's recorded declaration — the plan cites them as the
    approved read surface, and the live protocol is only ever compared
    against them, never substituted for them.
    """

    namespace_id: str
    source_id: str
    view_id: str
    code: str
    table: str
    model_id: str
    published_version: str
    checksum: str
    contract_digest: str
    query_path: str
    max_page_size: int
    page_end_semantics: str


class RuntimeContractResolver:
    """Resolve one model's frozen runtime contract from the approved snapshot."""

    def __init__(
        self,
        *,
        version_manifest: VersionManifest,
        metadata_client: SdmApiClient,
        namespace_id: str,
        source_id: str,
    ) -> None:
        """Bind the discovery manifest and the metadata client for one source."""
        self._manifest = version_manifest
        self._client = metadata_client
        self._namespace_id = namespace_id
        self._source_id = source_id

    def contract(self, code: str) -> ModelRuntimeContract:
        """The frozen contract for ``code``, or a refusal that names the gap.

        Raises:
            SdmExecutionRefused: the manifest carries no entry for the
                ``(namespace, source, code)`` triple, or the entry is missing
                the trusted view id, the contract digest or an approved query
                declaration. Nothing is guessed from the live service.
        """
        entry = self._manifest.entry(self._namespace_id, self._source_id, code)
        if entry is None:
            raise SdmExecutionRefused(
                "no-discovered-contract",
                f"model {code!r} has no discovered contract in the version manifest",
            )
        for field in ("viewId", "contractDigest", "publishedVersion", "table"):
            if not str(entry.get(field, "")).strip():
                raise SdmExecutionRefused(
                    "missing-approved-identity",
                    f"model {code!r} is missing its approved {field}; rescan and re-review the binding",
                )
        approved = entry.get("queryProtocol")
        if not isinstance(approved, dict) or not isinstance(approved.get("queryPath"), str):
            raise SdmExecutionRefused(
                "missing-approved-query-path",
                f"model {code!r} is missing its approved query declaration; rescan and re-review the binding",
            )
        query_path = approved["queryPath"]
        if not _is_query_path(query_path):
            raise SdmExecutionRefused(
                "missing-approved-query-path",
                f"model {code!r} carries an approved query path that is not a usable path",
            )
        max_page_size = approved.get("maxPageSize")
        if not isinstance(max_page_size, int) or isinstance(max_page_size, bool) or not 1 <= max_page_size <= 1000:
            raise SdmExecutionRefused(
                "missing-approved-page-size",
                f"model {code!r} carries no approved page ceiling in its query declaration",
            )
        page_end = approved.get("pageEndSemantics")
        if not str(page_end or "").strip():
            raise SdmExecutionRefused(
                "missing-approved-page-end",
                f"model {code!r} carries no approved page-end semantics in its query declaration",
            )
        return ModelRuntimeContract(
            namespace_id=self._namespace_id,
            source_id=self._source_id,
            view_id=str(entry["viewId"]),
            code=str(entry["code"]),
            table=str(entry["table"]),
            model_id=str(entry.get("modelId", "")),
            published_version=str(entry["publishedVersion"]),
            checksum=str(entry.get("checksum", "")),
            contract_digest=str(entry["contractDigest"]),
            query_path=query_path,
            max_page_size=max_page_size,
            page_end_semantics=str(page_end),
        )

    def protocol_reader(self, code: str) -> Callable[[], Any]:
        """The live api-protocol reader for ``code``, polling its trusted view id.

        Console metadata paths are addressed by the resource id discovery
        recorded — never by the published code and never by a request value —
        so each model of a federated plan is audited at its own console
        resource. The reader re-resolves the contract on every call, so a
        manifest edit between requests is seen instead of frozen.
        """

        def reader() -> Any:
            return self._client.api_protocol(self.contract(code).view_id)

        return reader


def _is_query_path(query_path: str) -> bool:
    """Whether ``query_path`` is a usable request path on the approved origin."""
    import re

    if not query_path.startswith("/"):
        return False
    if "?" in query_path or "#" in query_path:
        return False
    return bool(re.fullmatch(r"/[" + _PATH_CHARACTERS + "]+", query_path)) and "//" not in query_path
