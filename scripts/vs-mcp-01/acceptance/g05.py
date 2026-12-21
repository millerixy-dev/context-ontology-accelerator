# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G05 acceptance driver: controlled stdio and HTTP entries agree.

Same subject, same domain, same local deployment state directory, same tool
parameters — once through the controlled stdio entry
(``coa-authorized-stdio``, trusted-principal startup identity) and once
through the live ``coa-local-http-mcp`` process (real Keycloak login). With
both entries' preconditions satisfied, the access decision, the visible
classes and their properties, and the deployment version must be identical.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from login_user import login_as  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
ENV = json.loads((OUT / "env.json").read_text(encoding="utf-8"))
STATE_DIR = str(ENV["state_dir"])
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]
MCP = "http://127.0.0.1:8901/mcp"


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def stdio_env() -> dict[str, str]:
    return {
        **os.environ,
        "COA_AUTH_ENDPOINT": ENV["extenddb_endpoint"],
        "COA_AUTH_ENDPOINT_PORT": "18080",
        "COA_AUTH_REGION": "us-east-1",
        "COA_AUTH_ACCESS_KEY_ID": ENV["aws_access_key_id"],
        "COA_AUTH_SECRET_ACCESS_KEY": ENV["aws_secret_access_key"],
        "COA_AUTH_TRUST_CONFIG": str(ENV["trust_config"]),
        "COA_VS01_READER_USER": ENV["reader_user"],
        "COA_VS01_READER_PASSWORD": "g5-reader-acceptance",
    }


def canonical(payload: dict[str, Any]) -> dict[str, Any]:
    """The deployment-visible facts both entries must agree on."""
    classes = sorted(
        (str(cls.get("uri")), tuple(sorted(str(p.get("uri")) for p in cls.get("properties", []))))
        for cls in payload.get("classes", [])
    )
    return {
        "state": payload.get("state"),
        "ontology_version": payload.get("ontologyVersion"),
        "classes": classes,
    }


async def stdio_call(subject: str, namespace_id: str) -> dict[str, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command="uv",
        args=[
            "run",
            "coa-authorized-stdio",
            "--state",
            STATE_DIR,
            "--namespace-id",
            namespace_id,
            "--trust-config",
            str(ENV["trust_config"]),
            "--subject",
            subject,
        ],
        env=stdio_env(),
        cwd=str(REPO_ROOT),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        result = await session.call_tool("describe_schema", {"namespaceId": namespace_id})
        assert not result.isError, f"stdio call failed: {[c.text for c in result.content][:1]}"
        if result.structuredContent is not None:
            payload = result.structuredContent
        else:
            payload = json.loads(result.content[0].text)
        return payload if "classes" in payload else payload.get("result", payload)


def http_call(token: str, namespace_id: str) -> dict[str, Any]:
    import httpx

    response = httpx.post(
        MCP,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 501,
            "method": "tools/call",
            "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace_id}},
        },
        timeout=15,
    )
    assert response.status_code == 200, response.text[:200]
    result = response.json()["result"]
    assert not result.get("isError"), result
    payload = result["structuredContent"]["result"]
    assert payload.get("state") == "OK", payload
    return payload


async def main_async() -> list[dict[str, Any]]:
    log("logging in alice and david for the HTTP legs")
    tokens = {
        "alice": login_as("alice", TEST_PASSWORD).access_token,
        "david": login_as("david", TEST_PASSWORD).access_token,
    }
    combos = (("alice", RETAIL, "retail"), ("david", LOGISTICS, "logistics"))
    evidence: list[dict[str, Any]] = []
    for subject, namespace, label in combos:
        log(f"combo {subject}->{label}: stdio leg (trusted-principal startup identity)")
        stdio_payload = await stdio_call(subject, namespace)
        log(f"combo {subject}->{label}: HTTP leg (real Keycloak token)")
        http_payload = http_call(tokens[subject], namespace)
        stdio_canon, http_canon = canonical(stdio_payload), canonical(http_payload)
        assert stdio_canon["state"] == http_canon["state"] == "OK", (stdio_canon, http_canon)
        assert stdio_canon["ontology_version"] == http_canon["ontology_version"], (stdio_canon, http_canon)
        assert stdio_canon["classes"] == http_canon["classes"], (
            f"class visibility differs:\nstdio={json.dumps(stdio_canon['classes'], indent=1)[:400]}"
            f"\nhttp={json.dumps(http_canon['classes'], indent=1)[:400]}"
        )
        order = sorted(
            p.rsplit("#", 1)[-1] for uri, props in stdio_canon["classes"] if uri.endswith("#Order") for p in props
        )
        entry = {
            "case": f"{subject}->{label}",
            "stdio": stdio_canon,
            "http": http_canon,
            "agrees": True,
            "order_properties": order,
        }
        expected = {"amount", "hasLine", "orderId"} if label == "retail" else {"hasConsignment", "route", "shipmentId"}
        assert set(order) == expected, entry
        evidence.append(entry)
        log(
            f"combo {subject}->{label}: decisions, classes, properties and version identical "
            f"(version={http_canon['ontology_version']})"
        )
    return evidence


def main() -> None:
    evidence = asyncio.run(main_async())
    summary = {
        "g": "G05",
        "combos": len(evidence),
        "all_agree": all(item["agrees"] for item in evidence),
        "evidence": evidence,
    }
    (OUT / "g05-evidence.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence) + "\n", encoding="utf-8"
    )
    (OUT / "g05-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"G05 PASS: {len(evidence)} subject-domain combos, stdio and HTTP entries agree exactly")
    log(f"evidence: {OUT / 'g05-evidence.jsonl'}")


if __name__ == "__main__":
    main()
