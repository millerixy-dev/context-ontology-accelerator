# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""G01 acceptance driver: interleaved concurrent two-user two-domain access.

Runs against the live ``coa-local-http-mcp`` process with real Keycloak logins
and produces per-request evidence:

1. two independent sessions (one client per user) fire the four cells
   alice×retail, alice×logistics, david×retail, david×logistics concurrently;
2. one keep-alive connection rotates the Bearer between Alice and David
   sequentially, proving per-request identity on one connection;
3. every response's correlation id is matched to exactly one audit record
   (principal alias, target namespace, decision, role-read counters);
4. successful results carry only their own domain's Order properties, and the
   Fuseki container log grows by exactly one POST per successful read whose
   graph list contains only that domain's graphs — denied requests never
   appear in the Fuseki log at all.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from login_user import login_as  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
AUDIT = OUT / "audit.jsonl"
MCP = "http://127.0.0.1:8901/mcp"
FUSEKI_CONTAINER = "vs-auth01-g5-fuseki-online"
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
TEST_PASSWORD = __import__("os").environ["COA_VSAUTH02_TEST_PASSWORD"]


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def audit_lines() -> int:
    return len(AUDIT.read_text(encoding="utf-8").splitlines())


def fuseki_request_blocks() -> tuple[int, list[str]]:
    """Return (block count, per-request blocks) from the Fuseki container log.

    Each block joins the ``POST .../coa/query`` line with the following
    ``Query =`` line (which carries the targeted graph IRIs) and the ``200 OK``
    line, so one block is the evidence of exactly one graph read and its scope.
    """
    output = subprocess.run(["docker", "logs", FUSEKI_CONTAINER], capture_output=True, text=True, check=False)
    lines = (output.stdout + output.stderr).splitlines()
    blocks: list[str] = []
    current: list[str] = []
    for line in lines:
        if "POST http://127.0.0.1:13033/coa/query" in line:
            if current:
                blocks.append(" ".join(current))
            current = [line]
        elif current:
            current.append(line)
            if " 200 OK" in line or " 4" in line.split("INFO")[1][:6]:
                blocks.append(" ".join(current))
                current = []
    if current:
        blocks.append(" ".join(current))
    return len(blocks), blocks


def extract_order_properties(payload: dict[str, Any]) -> list[str]:
    """Sorted Order property names visible in one describe_schema payload."""
    return sorted(
        prop.get("uri", "").rsplit("#", 1)[-1]
        for cls in payload.get("classes", [])
        if str(cls.get("uri", "")).endswith("#Order")
        for prop in cls.get("properties", [])
    )


async def concurrent_four_cells(tokens: dict[str, str]) -> list[dict[str, Any]]:
    """Fire the four cells concurrently from two independent user sessions."""

    async def one(user: str, namespace: str, client: httpx.AsyncClient, request_id: int) -> dict[str, Any]:
        response = await client.post(
            MCP,
            headers={"Authorization": f"Bearer {tokens[user]}", "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace}},
            },
        )
        correlation = response.headers.get("x-coa-correlation-id", "")
        if response.status_code != 200:
            return {
                "cell": f"{user}->{namespace[:8]}",
                "http_status": response.status_code,
                "code": response.json().get("code"),
                "correlation_id": correlation,
            }
        result = response.json().get("result", {})
        payload = result.get("structuredContent", {}).get("result", {})
        return {
            "cell": f"{user}->{namespace[:8]}",
            "http_status": response.status_code,
            "is_error": result.get("isError"),
            "code": payload.get("code"),
            "state": payload.get("state"),
            "order_properties": extract_order_properties(payload) if not result.get("isError") else [],
            "ontology_version": payload.get("ontologyVersion"),
            "correlation_id": correlation,
        }

    async with httpx.AsyncClient(timeout=15) as alice_client, httpx.AsyncClient(timeout=15) as david_client:
        cells = await asyncio.gather(
            one("alice", RETAIL, alice_client, 101),
            one("alice", LOGISTICS, alice_client, 102),
            one("david", RETAIL, david_client, 103),
            one("david", LOGISTICS, david_client, 104),
        )
    return list(cells)


def rotated_connection(tokens: dict[str, str]) -> list[dict[str, Any]]:
    """Rotate the Bearer between users on one keep-alive connection."""
    sequence = [
        ("alice", RETAIL, 201),
        ("alice", LOGISTICS, 202),
        ("david", RETAIL, 203),
        ("david", LOGISTICS, 204),
    ]
    results: list[dict[str, Any]] = []
    with httpx.Client(timeout=15) as client:
        for user, namespace, request_id in sequence:
            response = client.post(
                MCP,
                headers={"Authorization": f"Bearer {tokens[user]}", "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace}},
                },
            )
            correlation = response.headers.get("x-coa-correlation-id", "")
            if response.status_code != 200:
                results.append(
                    {
                        "cell": f"{user}->{namespace[:8]}",
                        "http_status": response.status_code,
                        "code": response.json().get("code"),
                        "correlation_id": correlation,
                    }
                )
                continue
            result = response.json().get("result", {})
            payload = result.get("structuredContent", {}).get("result", {})
            results.append(
                {
                    "cell": f"{user}->{namespace[:8]}",
                    "http_status": response.status_code,
                    "is_error": result.get("isError"),
                    "code": payload.get("code"),
                    "state": payload.get("state"),
                    "order_properties": extract_order_properties(payload) if not result.get("isError") else [],
                    "ontology_version": payload.get("ontologyVersion"),
                    "correlation_id": correlation,
                }
            )
    return results


def audit_records_for(correlation_ids: list[str], offset: int) -> dict[str, dict[str, Any]]:
    """Map each correlation id to exactly one audit record from the new lines."""
    new_lines = AUDIT.read_text(encoding="utf-8").splitlines()[offset:]
    records: dict[str, dict[str, Any]] = {}
    duplicates: list[str] = []
    for line in new_lines:
        record = json.loads(line)
        cid = record["correlation_id"]
        if cid in records:
            duplicates.append(cid)
        records[cid] = record
    assert not duplicates, f"audit correlation ids are not unique: {duplicates}"
    missing = [cid for cid in correlation_ids if cid and cid not in records]
    assert not missing, f"responses without audit records: {missing}"
    return records


def main() -> None:
    log("logging in alice and david (real Keycloak form login)")
    tokens = {
        "alice": login_as("alice", TEST_PASSWORD).access_token,
        "david": login_as("david", TEST_PASSWORD).access_token,
    }
    audit_offset = audit_lines()
    fuseki_before, _ = fuseki_request_blocks()

    log("phase 1: concurrent four cells from two independent sessions")
    concurrent = asyncio.run(concurrent_four_cells(tokens))

    log("phase 2: one keep-alive connection rotating the Bearer between users")
    rotated = rotated_connection(tokens)

    all_results = concurrent + rotated
    correlation_ids = [item["correlation_id"] for item in all_results]
    audit_map = audit_records_for(correlation_ids, audit_offset)

    fuseki_after, fuseki_lines = fuseki_request_blocks()
    fuseki_new = fuseki_lines[fuseki_before:]

    evidence: list[dict[str, Any]] = []
    successes = 0
    for item in all_results:
        record = audit_map.get(item["correlation_id"], {})
        expected_domain = RETAIL if RETAIL[:8] in item["cell"] else LOGISTICS
        entry = {
            **item,
            "audit": {
                "principal_alias": record.get("principal_alias"),
                "namespace_id": record.get("namespace_id"),
                "decision_code": record.get("decision_code"),
                "code": record.get("code"),
                "base_reads": record.get("base_reads"),
                "probe_calls": record.get("probe_calls"),
                "reject_layer": record.get("reject_layer"),
            },
        }
        if item.get("state") == "OK":
            successes += 1
            # The successful read must hit exactly the requested domain.
            assert record.get("principal_alias") == item["cell"].split("->")[0], entry
            assert record.get("namespace_id") == expected_domain, entry
            assert record.get("base_reads", 0) >= 1 and record.get("probe_calls") == 1, entry
            if expected_domain == RETAIL:
                assert set(item["order_properties"]) == {"amount", "hasLine", "orderId"}, entry
            else:
                assert set(item["order_properties"]) == {"hasConsignment", "route", "shipmentId"}, entry
        else:
            # A Cedar denial may still have performed the role reads it needed
            # for judging, but must not touch the discovery probe, the
            # deployment or any graph (fuseki POST count is asserted below).
            assert item.get("code") == "NAMESPACE_UNAVAILABLE", entry
            assert record.get("probe_calls", 0) == 0, entry
            assert record.get("reject_layer") == "cedar-denied", entry
        evidence.append(entry)

    # Fuseki evidence: exactly one POST per successful read, each scoped to its
    # own domain's graphs; denials never touch Fuseki.
    assert len(fuseki_new) == successes, f"expected {successes} Fuseki POSTs, saw {len(fuseki_new)}"
    for entry in evidence:
        if entry.get("state") != "OK":
            continue
        domain_fragment = "retail" if RETAIL[:8] in entry["cell"] else "logistics"
        matching = [line for line in fuseki_new if domain_fragment in line]
        assert matching, f"no Fuseki POST scoped to {domain_fragment} for {entry['cell']}"

    summary = {
        "g": "G01",
        "cells_concurrent": len(concurrent),
        "cells_rotated": len(rotated),
        "successes": successes,
        "denials": len(all_results) - successes,
        "fuseki_posts": len(fuseki_new),
        "correlation_ids_unique": len(set(correlation_ids)) == len(correlation_ids),
        "evidence": evidence,
        "fuseki_graph_scopes": [
            line.split("VALUES ?g")[1][:120] if "VALUES ?g" in line else line[:120] for line in fuseki_new
        ],
    }
    evidence_path = OUT / "g01-evidence.jsonl"
    evidence_path.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence) + "\n", encoding="utf-8"
    )
    (OUT / "g01-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(
        f"G01 PASS: {successes} successful reads, {len(all_results) - successes} denials, "
        f"{len(fuseki_new)} Fuseki POSTs, all correlations matched 1:1"
    )
    log(f"evidence: {evidence_path}")


if __name__ == "__main__":
    main()
