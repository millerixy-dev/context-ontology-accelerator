# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""HTTP client for the SDM console metadata API.

Discovery speaks to exactly five endpoints — ``api-protocol``, ``detail``,
``outputs`` (exposed-only), ``inputs`` and ``relations`` — plus the optional
``dag``. No query endpoint exists here by construction: the client cannot
address anything but the metadata paths below, so "zero business-row requests"
holds structurally, not by caller discipline.

Every failure carries the stage it came from (``api-protocol`` / ``detail`` /
``outputs`` / ``inputs`` / ``relations`` / ``dag``) so a failed scan reports
*which* contract read broke, per the spec's "接口异常" scenario.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

DEFAULT_TIMEOUT_SECONDS = 30.0

METADATA_STAGES = ("api-protocol", "detail", "outputs", "inputs", "relations", "dag")


class SdmContractError(RuntimeError):
    """The published contract is unusable for this model.

    ``stage`` names the metadata API stage (or the cross-document check) that
    refused, so the scan job's client-safe error reports the specific failure
    phase per the spec's "接口异常" scenario. Both contract verdicts and
    transport/HTTP failures share this base: the scan path reports one failure
    taxonomy.
    """

    def __init__(self, stage: str, detail: str) -> None:
        """Carry the refusing stage and a steward-facing detail line."""
        super().__init__(f"SDM contract check failed at stage '{stage}': {detail}")
        self.stage = stage
        self.detail = detail


class SdmApiError(SdmContractError):
    """One metadata API read failed at the HTTP or transport layer."""

    def __init__(self, stage: str, status: int, detail: str) -> None:
        """Carry the failing stage, the HTTP status and a client-safe detail."""
        super().__init__(stage, f"HTTP {status}: {detail}")
        self.status = status


class SdmApiClient:
    """Issue authenticated GETs against one SDM deployment's metadata API."""

    def __init__(self, endpoint: str, *, bearer: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        """Bind the connector's endpoint URL and the metadata credential header.

        The bearer value is resolved by the caller from the *metadata*
        credential ref; this client never receives or resolves a query
        credential.
        """
        self._endpoint = endpoint.rstrip("/")
        self._bearer = bearer
        self._timeout = timeout

    def request(self, path: str, stage: str) -> object:
        """GET ``{endpoint}{path}`` and parse the JSON body.

        Raises:
            SdmApiError: any HTTP or transport failure, naming ``stage``.
        """
        url = f"{self._endpoint}{path}"
        request = urllib.request.Request(
            url,
            headers={"Authorization": self._bearer, "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise SdmApiError(stage, exc.code, _safe_body(exc)) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            raise SdmApiError(stage, 0, str(exc)) from exc

    def api_protocol(self, view_id: str) -> object:
        """The published API protocol document for ``view_id``."""
        return self.request(f"/v1/console/views/{view_id}/api-protocol", "api-protocol")

    def detail(self, view_id: str) -> object:
        """The published model detail for ``view_id``."""
        return self.request(f"/v1/console/views/{view_id}/detail", "detail")

    def outputs(self, view_id: str) -> object:
        """The exposed public fields for ``view_id`` (``exposed_only=true``)."""
        return self.request(f"/v1/console/views/{view_id}/outputs?exposed_only=true", "outputs")

    def inputs(self, view_id: str) -> object:
        """The view's input parameters for ``view_id``."""
        return self.request(f"/v1/console/views/{view_id}/inputs", "inputs")

    def relations(self, view_id: str) -> object:
        """The hub/outbound/inbound relation document for ``view_id``."""
        return self.request(f"/v1/console/views/{view_id}/relations", "relations")

    def dag(self, view_id: str) -> object | None:
        """The optional lineage DAG, or ``None`` when it is unavailable.

        The DAG is lineage evidence, never a discovery input: any failure
        (absent route, HTTP error, transport error) reads as "no DAG" and the
        same published contract still discovers identically.
        """
        try:
            return self.request(f"/v1/console/views/{view_id}/dag", "dag")
        except SdmApiError:
            return None


def _safe_body(exc: urllib.error.HTTPError) -> str:
    """The error body's first line, capped — never logged or stored in full."""
    try:
        text = exc.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — the body is diagnostic only
        return ""
    return text.strip().splitlines()[0][:200] if text.strip() else ""
