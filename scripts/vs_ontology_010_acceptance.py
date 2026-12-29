# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Mac-only S00017G acceptance. Start the real servers first. No business values are printed."""

from __future__ import annotations

import asyncio
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from coa_serve.clients.base import ConverseResult
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

NS = "11111111-1111-4111-8111-111111111111"
QUERIES = {
    "按主键列出前五条明细": "SELECT id, item_key FROM sdm_gz.item_impl_detail ORDER BY id, item_key LIMIT 5",
    "事项总数计数": "SELECT COUNT(*) AS n FROM sdm_gz.item_impl_detail",
    "按办理类型分组统计": (
        "SELECT handle_type, COUNT(*) AS n FROM sdm_gz.item_impl_detail "
        "GROUP BY handle_type ORDER BY handle_type LIMIT 20"
    ),
}


class AcceptanceWriter:
    """Only the model calls are deterministic. The writer must receive the real TTL context."""

    async def embed(self, text: str) -> list[float]:
        """Single-model retrieval needs no semantic ranking."""
        return [1.0]

    async def converse(self, prompt: str, **kwargs: Any) -> ConverseResult:
        """Reject any question or schema outside the three acceptance cases."""
        if not all(x in prompt for x in ("sdm_gz.item_impl_detail", "XMLSchema#", "handle_type", "item_key")) or (
            "item_material_requirement" in prompt
        ):
            raise ValueError("unexpected TTL projection")
        question = kwargs["guard_content"]
        sql = QUERIES[question]
        print("TTL context verified", question, flush=True)
        return ConverseResult(text=sql)


def baseline() -> list[list[dict[str, Any]]]:
    """Independent, complete authorized view read, followed by local aggregation."""
    path = Path.home() / ".config/coa/regression/sdm/credentials.env"
    config = {
        k: v.strip().strip('"')
        for k, _, v in (line.partition("=") for line in path.read_text().splitlines())
        if k in {"SDM_ENDPOINT", "SDM_QUERY_BEARER"}
    }
    response = httpx.post(
        config["SDM_ENDPOINT"].rstrip("/") + "/v1/console/views/S00017G/execute",
        headers={"Authorization": config["SDM_QUERY_BEARER"]},
        json={"params": {}, "limit": 200},
        timeout=60,
        trust_env=False,
    )
    if response.status_code != 200:
        raise RuntimeError(f"baseline unavailable ({response.status_code})")
    doc = response.json()
    fields = [c["name"] if isinstance(c, dict) else c for c in doc["columns"]]
    rows = [dict(zip(fields, row, strict=True)) for row in doc["rows"]]
    if not 0 < len(rows) == doc["row_count"] < 200:
        raise ValueError("baseline empty or potentially truncated")
    keys = sorted((row["id"], row["item_key"]) for row in rows)
    groups = Counter(row["handle_type"] for row in rows)
    if len(groups) > 20:
        raise ValueError("group limit exceeded")
    return [
        [{"id": i, "item_key": k} for i, k in keys[:5]],
        [{"count_all": len(rows)}],
        [{"handle_type": k, "count_all": n} for k, n in groups.items()],
    ]


async def verify(token: str, discover: bool, query: bool) -> None:
    """Compare delivered values, never just MCP success or non-empty envelopes."""
    expected = baseline() if query else []
    headers = {"Authorization": "Bearer " + token}
    async with (
        httpx.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as (r, w, _),
        ClientSession(r, w) as session,
    ):
        await session.initialize()
        for idx, name in enumerate(["describe_schema", *QUERIES]):
            args: dict[str, Any] = {"namespaceId": NS}
            if idx:
                args.update(query=name, mode="standard", tierOverride=2, strategy="nl_to_sql", execute=True)
            else:
                args.update(includeProperties=True, maxResults=100)
            res = await session.call_tool("query" if idx else name, args)
            data = res.structuredContent or {}
            body = data.get("result", data)
            result = body.get("result", body)
            if not (query if idx else discover):
                if not res.isError or body.get("code") != "NAMESPACE_UNAVAILABLE":
                    raise ValueError("expected a controlled denial")
                print(name, "denied")
            elif res.isError:
                raise ValueError(f"{name} failed: {body.get('code')}")
            elif not idx:
                counts = sorted(len(c["properties"]) for c in result["classes"])
                if result["ontologyVersion"] != "item_impl_detail-v4" or counts != [40, 59]:
                    raise ValueError("unexpected schema")
                print(name, result["ontologyVersion"], counts)
            else:
                rows = result["resultRows"]
                want = expected[idx - 1]
                if idx == 3:
                    rows = sorted(rows, key=str_group)
                    want = sorted(want, key=str_group)
                if result.get("tier") != 2 or result.get("partial") or rows != want:
                    raise ValueError(f"{name} differs from baseline, keys={list(rows[0]) if rows else []}")
                print(name, "matched", len(rows))


def str_group(row: dict[str, Any]) -> str:
    """Sort nullable group keys for comparison."""
    return json.dumps(row["handle_type"])


if __name__ == "__main__":
    asyncio.run(verify(os.environ["COA_ACCEPTANCE_TOKEN"], True, True))
