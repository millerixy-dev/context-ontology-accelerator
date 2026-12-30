"""Read-only acceptance of an explicit scan, active TTL deployment and MCP baseline."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import quote

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def get_doc(http: httpx.Client, url: str) -> dict:
    """Fetch an acceptance record without printing response contents."""
    response = http.get(url)
    if response.status_code != 200:
        raise SystemExit(f"Acceptance API returned HTTP {response.status_code}")
    return response.json()


async def verify_mcp(args: argparse.Namespace, baseline: dict, headers: dict) -> None:
    """Compare discovery and ordered result rows against the supplied baseline."""
    async with (
        httpx.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(args.mcp_url, http_client=http) as (reader, writer, _),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        common = {"namespaceId": args.namespace}
        schema = await session.call_tool("describe_schema", {**common, "includeProperties": True})
        active_schema = tool_result(schema, "MCP discovery")
        if not active_schema.get("classes") or active_schema.get("ontologyVersion") != baseline["ontologyVersion"]:
            raise SystemExit("MCP discovery did not return the expected active ontology")
        for index, case in enumerate(baseline["queries"], 1):
            response = await session.call_tool(
                "query",
                {
                    **common,
                    "query": case["question"],
                    "mode": "standard",
                    "tierOverride": 2,
                    "strategy": "nl_to_sql",
                    "execute": True,
                },
            )
            result = tool_result(response, f"Tier 2 case {index}")
            if result.get("tier") != 2 or result.get("partial") or result.get("resultRows") != case["rows"]:
                raise SystemExit(f"Tier 2 case {index} differs from the independent SDM baseline")
        print(f"MCP discovery and {len(baseline['queries'])} Tier 2 baseline comparisons passed")


def tool_result(response, label: str) -> dict:
    """Extract a successful COA MCP result or stop with a safe message."""
    if response.isError or not isinstance(response.structuredContent, dict):
        raise SystemExit(f"{label} failed")
    body = response.structuredContent
    result = body.get("result", body)
    return result.get("result", result)


def main() -> None:
    """Verify the selected scan job and serving release before querying."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--mcp-url", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--scan-job", required=True)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text())
    if not baseline.get("ontologyVersion") or not baseline.get("queries"):
        parser.error("the baseline requires ontologyVersion and at least one SDM query")
    headers = {"Authorization": f"Bearer {os.environ['COA_ACCEPTANCE_TOKEN']}"}
    base = f"{args.api_url.rstrip('/')}/namespaces/{quote(args.namespace, safe='')}"
    with httpx.Client(headers=headers, trust_env=False) as http:
        source = quote(args.source, safe="")
        job = quote(args.scan_job, safe="")
        scan = get_doc(http, f"{base}/sources/{source}/scan/{job}")
        if scan["status"] != "COMPLETED" or scan.get("tablesFailed", 0) or not scan.get("tablesDiscovered"):
            raise SystemExit("The specified SDM scan is incomplete or discovered no tables")
        deployment = quote(args.deployment, safe="")
        release = get_doc(http, f"{base}/ontology/deployments/{deployment}")
        versions = get_doc(http, f"{base}/ontology/versions")
        serving = versions.get("servingDeployment") or {}
        if (
            release["status"] != "DEPLOYED"
            or release.get("partial")
            or serving.get("deploymentId") != args.deployment
            or versions.get("activeVersion") != release["version"]
        ):
            raise SystemExit("The specified deployment is not the serving version")
    print("Specified SDM scan completed and TTL deployment is active")
    asyncio.run(verify_mcp(args, baseline, headers))


if __name__ == "__main__":
    main()
