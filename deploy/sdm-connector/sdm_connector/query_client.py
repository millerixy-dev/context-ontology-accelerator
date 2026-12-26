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

import json
import urllib.error
import urllib.parse
import urllib.request

from sdm_connector.api_client import DEFAULT_TIMEOUT_SECONDS, SdmApiError, SdmContractError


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

    def __init__(self, endpoint: str, *, bearer: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        """Bind the connector's endpoint URL and the query credential header.

        The bearer value is resolved by the assembly from the *query*
        credential ref for the authenticated subject; this client never
        resolves or holds a metadata credential.
        """
        self._endpoint = endpoint.rstrip("/")
        self._bearer = bearer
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
        url = f"{self._endpoint}{query_path}?{params}"
        request = urllib.request.Request(
            url,
            headers={"Authorization": self._bearer, "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise SdmApiError("query", exc.code, _safe_body(exc)) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            raise SdmApiError("query", 0, str(exc)) from exc
        if not isinstance(payload, dict):
            raise SdmQueryError("query-shape", "query response is not a JSON object")
        for key in ("version", "rows"):
            if key not in payload:
                raise SdmQueryError("query-shape", f"query response is missing '{key}'")
        rows = payload["rows"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SdmQueryError("query-shape", "query response rows must be a list of objects")
        return payload


def _safe_body(exc: urllib.error.HTTPError) -> str:
    """The error body's first line, capped — never logged or stored in full."""
    try:
        text = exc.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — the body is diagnostic only
        return ""
    return text.strip().splitlines()[0][:200] if text.strip() else ""
