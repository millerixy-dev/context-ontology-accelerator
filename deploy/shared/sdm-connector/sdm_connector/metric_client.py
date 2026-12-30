# SPDX-License-Identifier: Apache-2.0
"""Read-only SDM metric protocol for trusted callers, independent of SQL Serve."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from .api_client import DEFAULT_TIMEOUT_SECONDS, SdmContractError, post_sdm_json
from .query_credentials import API_KEY_AUTH_MODE, BEARER_AUTH_MODE, QueryCredentialProvider

_STAGE = "metric-query"
_COMMON = {"dimensions", "filters", "time", "limit", "splits", "conditions", "filter_tree", "analysis_drill"}


class SdmMetricClient:
    """Authorize each complete operation, including compile-only requests."""

    def __init__(
        self,
        endpoint: str,
        *,
        credential_provider: QueryCredentialProvider,
        authorize: Callable[[str, dict[str, Any]], bool],
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Bind a trusted origin, query credential source and request policy."""
        self._endpoint = endpoint.rstrip("/")
        self._credentials = credential_provider
        self._authorize = authorize
        self._timeout = timeout

    def request(
        self, category: str, code: str, *, options: dict[str, Any] | None = None, sql_only: bool = False
    ) -> dict[str, Any]:
        """Submit one metric. Calibers use their own published code."""
        if category not in ("definition", "caliber", "derived") or not isinstance(code, str) or not code.strip():
            raise SdmContractError(_STAGE, "invalid metric identity")
        derived = category == "derived"
        path = "/v1/metrics/query:derived" if derived else "/v1/metrics/query:aggregate"
        if sql_only:
            path += ":sql"
        body = copy.deepcopy(options) if options is not None else {}
        allowed = _COMMON if derived else _COMMON | {"aggregation", "calibers"}
        if not isinstance(body, dict) or body.keys() - allowed:
            raise SdmContractError(_STAGE, "unsupported metric options")
        time = body.get("time", {})
        if not isinstance(time, dict) or ("grain" in time and time["grain"] not in ("day", "month", "quarter", "year")):
            raise SdmContractError(_STAGE, "unsupported time specification")
        if "limit" in body and (type(body["limit"]) is not int or body["limit"] <= 0):
            raise SdmContractError(_STAGE, "invalid metric limit")
        if derived:
            body["metric"] = code
        else:
            body["metrics"] = [code]
        if self._authorize(path, copy.deepcopy(body)) is not True:
            raise SdmContractError(_STAGE, "metric operation not approved")
        header = {BEARER_AUTH_MODE: "Authorization", API_KEY_AUTH_MODE: "X-API-Key"}.get(self._credentials.kind)
        if header is None or not (credential := self._credentials.resolve()).strip():
            raise SdmContractError(_STAGE, "missing query credential")
        result = post_sdm_json(
            self._endpoint, path, _STAGE, headers={header: credential}, timeout=self._timeout, body=body
        )
        if self._authorize(path, copy.deepcopy(body)) is not True:
            raise SdmContractError(_STAGE, "metric operation revoked before delivery")
        if not isinstance(result, dict) or "error" in result:
            raise SdmContractError(_STAGE, "invalid metric response")
        if sql_only:
            sql = result.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                raise SdmContractError(_STAGE, "missing compiled SQL")
            return {"sql": sql}
        columns, rows, count = result.get("columns"), result.get("rows"), result.get("row_count")
        if (
            not isinstance(columns, list)
            or not columns
            or not all(isinstance(c, str) and c for c in columns)
            or not isinstance(rows, list)
            or type(count) is not int
            or count != len(rows)
            or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)
            or ("limit" in body and count > body["limit"])
        ):
            raise SdmContractError(_STAGE, "inconsistent metric result")
        return {"columns": columns, "rows": rows, "row_count": count}
