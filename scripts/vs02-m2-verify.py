# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""In-process MCP verification for VS02 M2 against a disposable environment.

The report is produced by ``scripts/vs02-disposable-env.py up``. This script
never prints its credentials. It wires the real MCP ``query`` tool to the real
Cypher strategy stack over that environment, checks the S2 answers and a few
terminal refusals, and tears nothing down.
"""

from __future__ import annotations

import asyncio
import json
import os
from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from coa_mcp import server
from coa_model_runtime import GraphRegistry, TestRunContext
from coa_serve.exceptions import ServeError
from coa_serve.orchestrator import Orchestrator
from coa_serve.tier2.cypher.authorization import (
    TEST_SUBJECT,
    TestAuthorization,
    TrustedQueryAuthorizationProvider,
    test_grant,
)
from coa_serve.tier2.cypher.local_executor import LocalCommunityExecutor
from coa_serve.tier2.cypher.model_reader import ModelReader
from coa_serve.tier2.cypher.strategy import CypherStrategy
from coa_serve.tier2.cypher.termination import CypherTerminationError
from coa_serve.tier2.strategy import StrategyContext, StructuredQueryTier
from coa_serve.trace import TraceCollector
from neo4j import GraphDatabase

_FULL_FIELDS = frozenset({"order_id", "order_status", "amount_cents"})
_STATUS_FIELDS = frozenset({"order_id", "order_status"})
_ORDER_KEYS = frozenset({"O001", "O003", "O005", "O999"})
_COLUMN_TYPES = {"order_id": str, "order_status": str, "amount_cents": int}


def _read_report(path: Path) -> dict:
    """Load the 0600 environment report; never echo its contents."""
    return json.loads(path.read_text(encoding="utf-8"))


def _set_credentials(report: dict) -> None:
    os.environ["COA_VS01_GRAPH_PASSWORD"] = report["passwords"]["neo4j"]
    os.environ["COA_VS01_READER_USER"] = report["reader_user"]
    os.environ["COA_VS01_READER_PASSWORD"] = report["passwords"]["reader"]


def _registry(report: dict, *, enabled: bool = True, generation: str | None = None) -> GraphRegistry:
    from coa_model_runtime import GraphTarget

    return GraphRegistry(
        targets=(
            GraphTarget(
                domain=report["domain"],
                graph_source=report["graph_source"],
                database="neo4j",
                generation=generation or report["generation"],
                uri=report["bolt"],
                username=report["neo4j_user"],
                password_env="COA_VS01_GRAPH_PASSWORD",
                timeout=10,
                enabled=enabled,
            ),
        )
    )


def _reader(report: dict, **overrides: Any) -> ModelReader:
    return ModelReader(
        state_dir=Path(report["state_dir"]),
        query_sources={report["domain"]: report["graph_source"]},
        registry=_registry(report, **overrides),
    )


def _run_context(report: dict) -> TestRunContext:
    return TestRunContext(
        run_id=report["token"],
        container=report["containers"]["neo4j"],
        volume=report["volumes"]["neo4j"],
        database="neo4j",
        generation=report["generation"],
    )


def _build_tier(
    report: dict,
    driver: object,
    *,
    readable_fields: frozenset[str] = _FULL_FIELDS,
    reader: ModelReader | None = None,
    authorization: TrustedQueryAuthorizationProvider | None = None,
) -> StructuredQueryTier:
    if authorization is None:
        auth = TestAuthorization(
            test_grant(
                domain=report["domain"],
                graph_source=report["graph_source"],
                readable_fields=readable_fields,
                order_keys=_ORDER_KEYS,
            )
        )
        authorization = auth.provider()
    strategy = CypherStrategy(
        model_reader=reader or _reader(report),
        authorization=authorization,
        executor=LocalCommunityExecutor(
            driver=driver,
            control_db=Path(report["state_dir"]) / "control.sqlite3",
            report_digest=report["verification_report"],
            context=_run_context(report),
        ),
        subject=lambda profile: TEST_SUBJECT,
        column_types=_COLUMN_TYPES,
    )
    return StructuredQueryTier(strategies=[strategy])


class _InProcessCM:
    """A Context Manager stand-in that runs one real Tier 2 strategy in-process."""

    def __init__(self, tier: StructuredQueryTier, report: dict):
        self._tier = tier
        self._report = report

    async def invoke(self, payload: dict, token: str, **kwargs: object) -> dict:
        raw_options = payload.get("options")
        options: dict = raw_options if isinstance(raw_options, dict) else {}
        request_id = payload.get("requestId", "")
        context = StrategyContext(
            profile={"userId": TEST_SUBJECT},
            options=options,
            trace=TraceCollector(),
        )
        try:
            result = await self._tier.resolve(
                payload["query"],
                payload["namespace"],
                context,
                option=options.get("strategy", "nl_to_sql_first"),
            )
        except CypherTerminationError as error:
            # The real orchestrator maps this to a ServeError before the MCP
            # boundary; the in-process transport must do the same.
            return Orchestrator._cypher_termination_to_serve_error(error).to_dict(str(request_id))  # noqa: SLF001
        except ServeError as error:
            return error.to_dict(str(request_id))
        except Exception:  # noqa: BLE001 - the tool contract maps any unknown failure to INTERNAL_ERROR
            return {
                "error": "InternalError",
                "message": "The request could not be completed.",
                "statusCode": 500,
                "requestId": request_id,
            }
        if result is None:
            return {
                "error": "NoResultError",
                "message": "No result for the requested tier (tierOverride=2)",
                "statusCode": 404,
                "requestId": request_id,
            }
        return {
            "result": {
                "resultRows": result.rows,
                "columns": result.columns,
                "rowCount": result.row_count,
                "truncated": result.truncated,
                "strategy": result.strategy_name,
            },
            "requestId": request_id,
            "sessionId": None,
        }


def _tool_payload(result: object) -> dict:
    structured = getattr(result, "structuredContent", None)
    if not isinstance(structured, dict):
        return {}
    payload = structured.get("result")
    return payload if isinstance(payload, dict) else {}


async def _call(query: str, namespace: str, *, allow_clarification: bool = False) -> dict:
    result = await server.mcp.call_tool(
        "query",
        {
            "query": query,
            "namespaceId": namespace,
            "strategy": "nl_to_cypher",
            "tierOverride": 2,
            "allowClarification": allow_clarification,
        },
    )
    return {
        "isError": bool(getattr(result, "isError", False)),
        "payload": _tool_payload(result),
    }


def _rows(response: dict) -> list[dict]:
    result = response["payload"].get("result")
    return result.get("resultRows", []) if isinstance(result, dict) else []


async def verify(report: dict) -> dict:
    os.environ["COA_LPG_CYPHER_ENABLED"] = "1"
    os.environ["COA_LPG_CYPHER_TARGET_VERSION"] = "0.4.0"
    _set_credentials(report)

    driver = GraphDatabase.driver(report["bolt"], auth=("neo4j", report["passwords"]["neo4j"]), connection_timeout=10)
    tier = _build_tier(report, driver)
    cm = _InProcessCM(tier, report)

    server.config.auth_enabled = False
    server._get_lambda_client = lambda: object()  # noqa: SLF001 - test assembly only
    server._get_cm_client = lambda: cm  # noqa: SLF001 - in-process transport only

    async def resolved(*args: object, **kwargs: object) -> tuple[object, dict]:
        identity = server.CallerIdentity(TEST_SUBJECT, None, [report["domain"]], [], {})
        return identity, {"userId": TEST_SUBJECT, "namespace": report["domain"]}

    server._resolve_caller_and_profile = resolved  # type: ignore[assignment]  # noqa: SLF001

    async def must_not_embed(*args: object, **kwargs: object) -> None:
        raise AssertionError("a pinned Cypher request must not use the shared embedding")

    server._embed_query = must_not_embed  # type: ignore[assignment]  # noqa: SLF001

    checks: dict[str, bool] = {}
    details: dict[str, object] = {}

    tools = await server.mcp.list_tools()
    names = {getattr(tool, "name", "") for tool in tools}
    checks["tools_list"] = "query" in names
    details["tools_list"] = sorted(names)

    namespace = report["namespace_id"]
    cases = {
        "o001": ("订单 O001 的金额和支付状态是什么？", namespace),
        "o003": ("订单 O003 的金额和支付状态是什么？", namespace),
        "o005": ("订单 O005 的支付状态是什么？", namespace),
        "o999": ("订单 O999 的金额是什么？", namespace),
    }
    responses = {name: await _call(query, ns) for name, (query, ns) in cases.items()}
    for name, response in responses.items():
        details[name] = response

    o001 = _rows(responses["o001"])
    o003 = _rows(responses["o003"])
    o005 = _rows(responses["o005"])
    o999 = _rows(responses["o999"])
    checks["o001"] = bool(o001) and o001[0].get("amount_cents") == 10000 and o001[0].get("order_status") == "PAID"
    checks["o003"] = bool(o003) and o003[0].get("amount_cents") == 30000 and o003[0].get("order_status") == "CANCELLED"
    checks["o005"] = bool(o005) and o005[0].get("order_status") == "PENDING" and "amount_cents" not in o005[0]
    checks["o999"] = (
        not responses["o999"]["isError"] and responses["o999"]["payload"].get("state") == "EMPTY" and not o999
    )

    # 8.2: revoke amount reading and replay the same question.
    denied_tier = _build_tier(report, driver, readable_fields=_STATUS_FIELDS)
    cm._tier = denied_tier  # noqa: SLF001 - test assembly only
    denied = await _call("订单 O001 的金额和支付状态是什么？", namespace)
    details["amount_denied"] = denied
    checks["amount_denied"] = (
        denied["isError"] and denied["payload"].get("code") == "QUERY_ACCESS_DENIED" and not _rows(denied)
    )

    # Cross-domain and a generation mismatch terminate; neither falls back.
    cm._tier = tier  # noqa: SLF001
    cross = await _call("订单 O001 的金额和支付状态是什么？", "00000000-0000-0000-0000-000000000000")
    details["cross_domain"] = cross
    checks["cross_domain"] = cross["isError"] and cross["payload"].get("code") in {
        "SERVICE_UNAVAILABLE",
        "NAMESPACE_UNAVAILABLE",
    }

    mismatch_tier = _build_tier(report, driver, reader=_reader(report, generation="other-generation"))
    cm._tier = mismatch_tier  # noqa: SLF001
    mismatch = await _call("订单 O001 的金额和支付状态是什么？", namespace)
    details["generation_mismatch"] = mismatch
    checks["generation_mismatch"] = mismatch["isError"] and mismatch["payload"].get("code") in {
        "SERVICE_UNAVAILABLE",
        "STRATEGY_UNAVAILABLE",
    }

    disabled_tier = _build_tier(report, driver, reader=_reader(report, enabled=False))
    cm._tier = disabled_tier  # noqa: SLF001
    disabled = await _call("订单 O001 的金额和支付状态是什么？", namespace)
    details["source_disabled"] = disabled
    checks["source_disabled"] = disabled["isError"] and disabled["payload"].get("code") in {
        "SERVICE_UNAVAILABLE",
        "STRATEGY_UNAVAILABLE",
    }

    driver.close()
    return {
        "token": report["token"],
        "generation": report["generation"],
        "checks": checks,
        "all_passed": all(checks.values()),
        "details": details,
        "not_run": [
            "independent read-only account activation",
            "real deployed environment M2",
            "missing graph scenario (no disposable fixture)",
        ],
    }


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, help="report written by vs02-disposable-env.py up")
    args = parser.parse_args()
    summary = asyncio.run(verify(_read_report(Path(args.report))))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
