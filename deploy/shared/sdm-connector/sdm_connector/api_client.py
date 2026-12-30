# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""HTTP client for the SDM console metadata API.

Discovery reads five model endpoints — ``api-protocol``, ``detail``,
``outputs`` (exposed-only), ``inputs`` and ``relations`` — plus optional
``dag``, published metric catalog metadata, and — for the domain discovery
mode (VS-ONTOLOGY-013) — the documented business-domain and view-list reads
(``GET /v1/console/domains/{id}``, ``GET /v1/console/views?...``, the
platform's module 04/08 contracts). No query endpoint exists here by construction: the client cannot
address anything but the metadata paths below, so "zero business-row requests"
holds structurally, not by caller discipline.

Every failure carries the stage it came from (``api-protocol`` / ``detail`` /
``outputs`` / ``inputs`` / ``relations`` / ``dag``) so a failed scan reports
*which* contract read broke, per the spec's "接口异常" scenario.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from sdm_connector.envelope import EnvelopeRefusal, normalize_document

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


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    """Keep credentials on the original SDM endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def read_sdm_json(endpoint: str, path: str, stage: str, *, headers: dict[str, str], timeout: float) -> object:
    """Read an SDM path on the configured HTTP origin without following redirects."""
    base = urllib.parse.urlsplit(endpoint)
    target = urllib.parse.urlsplit(path)
    if (
        base.scheme not in ("http", "https")
        or not base.hostname
        or base.username is not None
        or base.query
        or base.fragment
        or target.scheme
        or target.netloc
        or target.fragment
        or not re.fullmatch(r"/[A-Za-z0-9._~/-]+", target.path)
        or "//" in target.path
        or {".", ".."} & set(target.path.split("/"))
        or any(ord(character) < 32 or character == " " for character in path)
    ):
        raise SdmContractError(stage, "endpoint or request path is outside the allowed SDM URL format")

    request = urllib.request.Request(
        endpoint + path,
        headers={"Accept": "application/json", **headers},
        method="GET",
    )
    try:
        with urllib.request.build_opener(_RejectRedirect()).open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SdmApiError(stage, exc.code, "SDM rejected the request") from None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        raise SdmApiError(stage, 0, "SDM transport or response decoding failed") from None


METRIC_QUERY_PATHS = frozenset(
    f"/v1/metrics/query:{kind}{suffix}" for kind in ("aggregate", "derived") for suffix in ("", ":sql")
)


def post_sdm_json(
    endpoint: str,
    path: str,
    stage: str,
    *,
    headers: dict[str, str],
    timeout: float,
    body: Mapping[str, object],
) -> object:
    """POST a JSON body to an SDM path on the configured origin without redirects.

    The same URL guards as :func:`read_sdm_json` apply; a redirect is refused
    so the credential never leaves the configured origin, and failures raise
    the same :class:`SdmApiError` taxonomy with the caller's stage.
    """
    base = urllib.parse.urlsplit(endpoint)
    target = urllib.parse.urlsplit(path)
    if (
        base.scheme not in ("http", "https")
        or not base.hostname
        or base.username is not None
        or base.query
        or base.fragment
        or target.scheme
        or target.netloc
        or target.fragment
        or (path not in METRIC_QUERY_PATHS and not re.fullmatch(r"/[A-Za-z0-9._~/-]+", target.path))
        or "//" in target.path
        or {".", ".."} & set(target.path.split("/"))
        or any(ord(character) < 32 or character == " " for character in path)
    ):
        raise SdmContractError(stage, "endpoint or request path is outside the allowed SDM URL format")

    request = urllib.request.Request(
        endpoint + path,
        data=json.dumps(dict(body), ensure_ascii=False).encode("utf-8"),
        headers={"Accept": "application/json", "Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_RejectRedirect()).open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SdmApiError(stage, exc.code, "SDM rejected the request") from None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        raise SdmApiError(stage, 0, "SDM transport or response decoding failed") from None


class SdmApiClient:
    """Issue authenticated GETs against one SDM deployment's metadata API."""

    def __init__(
        self,
        endpoint: str,
        *,
        bearer: str | Callable[[], str],
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        published_model_codes: Mapping[str, str] | None = None,
    ) -> None:
        """Bind the connector's endpoint URL and the metadata credential header.

        The bearer value is resolved by the caller from the *metadata*
        credential ref; this client never receives or resolves a query
        credential.
        """
        self._endpoint = endpoint.rstrip("/")
        self._bearer = bearer
        self._timeout = timeout
        self._published_codes = dict(published_model_codes or {})

    def request(self, path: str, stage: str) -> object:
        """GET ``{endpoint}{path}`` and parse the JSON body.

        The parsed document passes through the envelope adapter, which turns
        the live service's metadata shape into the canonical contract shape
        (canonical documents pass through untouched).

        Raises:
            SdmApiError: any HTTP or transport failure, naming ``stage``.
            SdmContractError: an envelope the adapter cannot map, naming ``stage``.
        """
        if self._published_codes:
            prefix = "/v1/console/views/"
            if not path.startswith(prefix):
                raise SdmContractError(stage, "service identity may only read published model metadata")
            view_id, _, suffix = path[len(prefix) :].partition("/")
            if view_id not in self._published_codes:
                raise SdmContractError(stage, "model not in trusted published mapping")
            path = "/v1/views/" + self._published_codes[view_id] + ("/" + suffix if suffix != "detail" else "")
        payload = read_sdm_json(
            self._endpoint,
            path,
            stage,
            headers={"Authorization": self._bearer() if callable(self._bearer) else self._bearer},
            timeout=self._timeout,
        )
        if self._published_codes and stage == "detail" and isinstance(payload, dict):
            payload = {"item": {"asset": payload.get("item")}}
        try:
            return normalize_document(stage, payload)
        except EnvelopeRefusal as error:
            raise SdmContractError(stage, f"SDM metadata envelope refused: {error}") from None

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

    def metric_references(self, view_ids: list[str]) -> dict[str, list[dict[str, str]]]:
        """Read one catalog per scan. Keep only ready references for bound view IDs."""
        refs: dict[str, list[dict[str, str]]] = {view: [] for view in view_ids}
        seen: set[tuple[str, str]] = set()
        total = None
        offset = 0
        while total is None or offset < total:
            payload = self.request(
                "/v1/console/metrics?metric_category=definition_derived&serving_status=ready"
                f"&include_disabled=false&page={offset // 200 + 1}&page_size=200",
                "metrics",
            )
            if not isinstance(payload, dict) or type(payload.get("total")) is not int:
                raise SdmContractError("metrics", "missing catalog total")
            if total is None:
                total = payload["total"]
            items = payload.get("items")
            if payload["total"] != total or not isinstance(items, list) or len(items) != min(200, total - offset):
                raise SdmContractError("metrics", "incomplete or changing metric catalog")
            for row in items:
                if not isinstance(row, dict):
                    raise SdmContractError("metrics", "missing catalog view identity")
                view = row.get("view_id")
                if not isinstance(view, str) or view not in refs or row.get("serving_status") != "ready":
                    continue
                kind = row.get("metric_category")
                if kind not in ("derived", "definition"):
                    raise SdmContractError("metrics", "unknown metric category")
                # The union catalog maps published -> ready and may omit lifecycle_status.
                if "lifecycle_status" in row and row["lifecycle_status"] != "published":
                    continue
                code = row.get("code")
                if not isinstance(code, str) or not code.strip() or (view, code) in seen:
                    raise SdmContractError("metrics", "missing or duplicate metric code")
                seen.add((view, code))
                ref = {"code": code, "metric_category": kind}
                for key in ("name", "parent_metric_code"):
                    if isinstance(row.get(key), str) and row[key]:
                        ref[key] = row[key]
                refs[view].append(ref)
            offset += len(items)
        for entries in refs.values():
            entries.sort(key=lambda entry: entry["code"])
        return refs

    def metric_detail(self, category: str, code: str) -> dict[str, object]:
        """Resolve an approved reference by category without exposing the raw definition."""
        if category not in ("definition", "derived", "caliber") or not re.fullmatch(r"[A-Za-z0-9_-]+", code):
            raise SdmContractError("metrics", "invalid metric identity")
        prefix = "derived/" if category == "derived" else ""
        result = self.request(f"/v1/console/metrics/{prefix}{code}", "metrics")
        item = result.get("item") if isinstance(result, dict) else None
        if not isinstance(item, dict) or item.get("code") != code or item.get("metric_category", category) != category:
            raise SdmContractError("metrics", "metric detail does not match the requested reference")
        return {
            key: item[key]
            for key in (
                "code",
                "name",
                "view_id",
                "view_name",
                "serving_status",
                "lifecycle_status",
                "parent_metric_code",
                "base_metric_code",
                "description",
                "unit",
            )
            if key in item
        }

    def domain_detail(self, domain_code: str) -> dict[str, Any]:
        """The documented business-domain record for ``domain_code``, identity-confirmed.

        ``GET /v1/console/domains/{id}`` (platform module 04) answers ``200``
        with the ``item`` envelope for an existing domain the credential may
        see and ``404`` when it does not — the same status an unauthorized
        domain carries, so both refuse as "not accessible". The record's
        identity must echo the requested code; any other status or shape is a
        contract/transport failure under the ``domain-validate`` stage.
        """
        payload = self.request(f"/v1/console/domains/{domain_code}", "domain-validate")
        item = payload.get("item") if isinstance(payload, dict) else None
        if not isinstance(item, dict):
            raise SdmContractError("domain-validate", "domain response carries no item envelope")
        if str(item.get("id", "")) != domain_code and str(item.get("domain_code", "")) != domain_code:
            raise SdmContractError(
                "domain-validate",
                f"domain record identity {item.get('id')!r} does not match the requested domain {domain_code!r}",
            )
        return item

    def published_views_page(self, domain_code: str, page: int, page_size: int) -> dict[str, Any]:
        """One page of the domain's published model summaries (platform module 08).

        ``GET /v1/console/views?domain_code=...&lifecycle_status=published``
        answers the ``{items, total, page, page_size, total_pages}`` envelope;
        the caller owns completeness checks. The response passes through the
        envelope adapter untouched under the ``domain-views`` stage.
        """
        payload = self.request(
            f"/v1/console/views?domain_code={domain_code}&lifecycle_status=published&page={page}&page_size={page_size}",
            "domain-views",
        )
        if not isinstance(payload, dict):
            raise SdmContractError("domain-views", f"domain {domain_code}: view list response is not a JSON object")
        return payload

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
