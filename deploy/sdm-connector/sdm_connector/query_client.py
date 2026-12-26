# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Paged rowset reader for the SDM model query API (VS-SDM-04).

The reader speaks exactly one endpoint per execution — the ``queryPath`` the
published api-protocol document declares for the approved model — and carries
one credential: the subject-scoped query bearer the assembly injected with the
request context. No metadata path is reachable from here and no metadata
credential is resolvable here, so "the query credential is only ever sent to
the registered SDM service" holds structurally, not by caller discipline.

Response shape (the real SDM interface is still being integrated; the shape
follows the published protocol's ``page-returned-rows`` page-end semantics and
is locked by the loopback fixture server in the unit tests):

    {"version": "v3", "checksum": "sha256:…", "batch": "<snapshot basis>",
     "page": 2, "pageSize": 500, "rows": [{…}, …]}

Shape violations raise :class:`SdmQueryError`; transport and HTTP failures
raise :class:`~sdm_connector.api_client.SdmApiError`. Both share the
``SdmContractError`` taxonomy so a failed execution names its stage.
"""

from __future__ import annotations

import urllib.parse

from sdm_connector.api_client import DEFAULT_TIMEOUT_SECONDS, SdmContractError, read_sdm_json


class SdmQueryError(SdmContractError):
    """A query page violated the published page protocol.

    ``stage`` names the check that refused (``query-shape``, ``query-page``),
    so a failed execution reports the specific contract break. Row values and
    credential values never appear in ``detail``.
    """

    def __init__(self, stage: str, detail: str) -> None:
        """Carry the refusing stage and a caller-safe detail line."""
        super().__init__(stage, detail)


class SdmQueryClient:
    """Read one authorized page per call from the approved model's query path."""

    def __init__(
        self,
        endpoint: str,
        *,
        bearer: str = "",
        api_key: str = "",
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Bind the connector's endpoint URL and the query credential header.

        The bearer value is resolved by the assembly from the *query*
        credential ref for the authenticated subject; this client never
        resolves or holds a metadata credential.
        """
        self._endpoint = endpoint.rstrip("/")
        if bool(bearer) == bool(api_key):
            raise SdmQueryError("query-auth", "configure exactly one query credential")
        self._headers = {"Authorization": bearer} if bearer else {"X-API-Key": api_key}
        self._timeout = timeout

    def read_page(
        self,
        query_path: str,
        *,
        page: int,
        page_size: int,
        sort: str,
        batch: str,
    ) -> dict[str, object]:
        """GET one row page and return the parsed protocol envelope.

        Raises:
            SdmApiError: any HTTP or transport failure.
            SdmQueryError: the body is not the published page envelope.
        """
        params = urllib.parse.urlencode({"page": page, "page_size": page_size, "sort": sort, "batch": batch})
        if "?" in query_path or "#" in query_path:
            raise SdmQueryError("query-path", "the approved query endpoint must be a path")
        payload = read_sdm_json(
            self._endpoint, f"{query_path}?{params}", "query", headers=self._headers, timeout=self._timeout
        )
        if not isinstance(payload, dict):
            raise SdmQueryError("query-shape", "query response is not a JSON object")
        for key in ("version", "rows"):
            if key not in payload:
                raise SdmQueryError("query-shape", f"query response is missing '{key}'")
        rows = payload["rows"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SdmQueryError("query-shape", "query response rows must be a list of objects")
        return payload
