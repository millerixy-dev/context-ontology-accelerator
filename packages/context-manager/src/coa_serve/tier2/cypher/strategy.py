# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The explicit ``nl_to_cypher`` Tier 2 strategy.

This is the only place groups 2–5 are composed into one query. The strategy
runs solely when a caller pins ``nl_to_cypher`` with ``tierOverride=2``; the
runner never puts it in a fallback chain or the parallel ``best`` contest.

Every failure is a typed termination, not a miss. The terminal error carries a
controlled reason and the stage that actually ran, so a refusal before
``execute`` never records an execution step it did not perform.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from coa_common.constants import StructuredBackend

from ...step_ids import StepId
from ..strategy import (
    EMPTY_RESULT_CONFIDENCE_FLOOR,
    StrategyContext,
    StrategyOption,
    StrategyResult,
    capped_max_rows,
)
from . import capability
from .authorization import PermissionRequest, QueryAccessDeniedError, TrustedQueryAuthorizationProvider
from .compiler import compile_order_query
from .executor import ExecutionRefusedError, ExecutionTicket, ReadOnlyGraphExecutor
from .model_reader import ModelReader, ModelUnavailableError
from .planner import PlanNeedsClarificationError, PlanNotExpressibleError, plan_order_question
from .result_check import QueryIncompleteError, complete_result
from .termination import CypherTerminationError, ExecutionTerminatedError, TerminationReason
from .terms import TermBinder, TermBindingError

SubjectResolver = Callable[[dict[str, Any]], str | None]


def _profile_subject(profile: dict[str, Any]) -> str | None:
    """The trusted subject comes from the server-side profile, never from options."""
    for key in ("userId", "sub", "email"):
        value = profile.get(key)
        if isinstance(value, str) and value:
            return value
    return None


class CypherStrategy:
    """Answer one pinned question from a verified, read-only LPG binding."""

    name: str = StrategyOption.NL_TO_CYPHER.value
    supported_backends: frozenset[StructuredBackend] = frozenset({StructuredBackend.LPG_CYPHER})

    def __init__(
        self,
        *,
        model_reader: ModelReader,
        authorization: TrustedQueryAuthorizationProvider,
        executor: ReadOnlyGraphExecutor | None = None,
        subject: SubjectResolver | None = None,
        column_types: Mapping[str, type] | None = None,
        executor_factory: Callable[[Any], ReadOnlyGraphExecutor] | None = None,
    ):
        """Inject the already-assembled groups 2–5 dependencies.

        Nothing here opens a connection or reads a credential: the reader, the
        authorization provider and the executor own those decisions.

        ``executor_factory`` optionally builds the request-level executor from
        the verified model (the formal deployment binds the snapshot per
        request); without it the fixed ``executor`` serves every request, which
        keeps the pre-existing injection untouched. A formal assembly wires
        only the factory — the snapshot the plan was compiled from does not
        exist before the model is read — so the fixed ``executor`` is optional:
        one of the two must be wired or execution refuses.
        """
        self._model_reader = model_reader
        self._authorization = authorization
        self._executor = executor
        self._executor_factory = executor_factory
        self._subject = subject or _profile_subject
        self._column_types = dict(column_types or {})

    async def resolve(self, query: str, namespace: str, context: StrategyContext) -> StrategyResult | None:
        """Resolve one pinned Cypher question, or terminate with a typed error."""
        stage = "capability"
        try:
            if not capability.available():
                raise CypherTerminationError(TerminationReason.TARGET_UNAVAILABLE, stage)

            # The deadline travels as an absolute instant on this process's
            # monotonic clock: the reader and the executor both compare against
            # ``time.monotonic()``, so converting the remaining budget to an
            # absolute instant here is the only correct cross-step hand-off
            # (a remaining-seconds value would silently become a deadline far
            # in the past once compared as an instant).
            deadline = None
            if context.deadline is not None:
                deadline = time.monotonic() + context.deadline.remaining_s()
            stage = "bind"
            model = self._model_reader.read(namespace, deadline=deadline)
            context.trace.record(
                StepId.T2_CYPHER_BIND,
                "success",
                0,
                detail={"domain": model.domain, "release": model.release, "generation": model.generation},
                tool_used="coa-ontology",
            )

            stage = "plan"
            allow_clarification = context.options.get("allowClarification", True)
            plan = plan_order_question(
                query,
                TermBinder(model),
                allow_clarification=allow_clarification if isinstance(allow_clarification, bool) else True,
            )
            context.trace.record(StepId.T2_CYPHER_PLAN, "success", 0, tool_used="coa-ontology")

            stage = "authorize"
            subject = self._subject(context.profile)
            decision = self._authorization.decide(
                subject,
                model.domain,
                model.graph_source,
                PermissionRequest(
                    node=plan.order_class.label,
                    filter_key=plan.key.field,
                    order_key=plan.order_id,
                    projection=frozenset(field.field for field in plan.projection),
                ),
            )
            context.trace.record(
                StepId.T2_CYPHER_AUTHORIZE,
                "success",
                0,
                detail={"revision": decision.revision, "rule": decision.rule_digest},
                tool_used="cedar",
            )

            stage = "compile"
            controlled = compile_order_query(plan)
            # The compiler adds the business key to the returned columns; the
            # frozen decision checks the *final* set, so an implicit column can
            # never widen what the request was granted.
            decision.require_readable(controlled.columns)
            context.trace.record(
                StepId.T2_CYPHER_COMPILE,
                "success",
                0,
                detail={"statement": controlled.statement, "columns": list(controlled.columns)},
                tool_used="cypher-compiler",
            )

            stage = "execute"
            # The request-level adapter binds this model's snapshot identity and
            # correlation id; the shared read-only protocol and ticket stay the
            # formal contract (design.md §A4).
            executor = self._executor_for(model)
            ticket = ExecutionTicket(
                request_id=context.request_id,
                subject_digest=decision.rule_digest,
            )
            raw_rows = executor.execute(controlled, deadline=deadline, ticket=ticket)
            context.trace.record(
                StepId.T2_CYPHER_EXECUTE,
                "success",
                0,
                detail={"rows": len(raw_rows)},
                tool_used="neo4j",
            )

            stage = "delivery"
            rows, truncated = complete_result(
                controlled,
                raw_rows,
                max_results=capped_max_rows(context.options),
                column_types=self._column_types,
            )
            context.trace.record(
                StepId.T2_CYPHER_VALIDATE,
                "success",
                0,
                detail={"rows": len(rows), "truncated": truncated},
                tool_used="cypher-result-check",
            )
        except CypherTerminationError as error:
            self._record_failure(context, error.stage, error.reason)
            raise
        except ExecutionTerminatedError as error:
            self._record_failure(context, stage, error.reason)
            raise CypherTerminationError(error.reason, stage) from None
        except QueryAccessDeniedError:
            self._record_failure(context, stage, TerminationReason.QUERY_ACCESS_DENIED)
            raise CypherTerminationError(TerminationReason.QUERY_ACCESS_DENIED, stage) from None
        except QueryIncompleteError:
            self._record_failure(context, stage, TerminationReason.QUERY_INCOMPLETE)
            raise CypherTerminationError(TerminationReason.QUERY_INCOMPLETE, stage) from None
        except (ModelUnavailableError, TermBindingError):
            self._record_failure(context, stage, TerminationReason.MODEL_UNAVAILABLE)
            raise CypherTerminationError(TerminationReason.MODEL_UNAVAILABLE, stage) from None
        except (PlanNotExpressibleError, PlanNeedsClarificationError):
            self._record_failure(context, stage, TerminationReason.NOT_EXPRESSIBLE)
            raise CypherTerminationError(TerminationReason.NOT_EXPRESSIBLE, stage) from None
        except TimeoutError:
            self._record_failure(context, stage, TerminationReason.TIMEOUT)
            raise CypherTerminationError(TerminationReason.TIMEOUT, stage) from None
        except ExecutionRefusedError:
            self._record_failure(context, stage, TerminationReason.TARGET_UNAVAILABLE)
            raise CypherTerminationError(TerminationReason.TARGET_UNAVAILABLE, stage) from None
        except Exception as error:  # noqa: BLE001 - the controlled boundary maps every unknown to a termination
            reason = self._classify_unknown(error, stage)
            self._record_failure(context, stage, reason)
            raise CypherTerminationError(reason, stage) from None

        # A pinned Tier 2 answer is final even when it is empty or the model's
        # self-reported confidence is low: the low-confidence empty degradation
        # belongs to the generic chain, which this strategy never enters.
        return StrategyResult(
            sql=controlled.statement,
            rows=[dict(row) for row in rows],
            columns=list(controlled.columns),
            confidence=1.0 if not rows else max(EMPTY_RESULT_CONFIDENCE_FLOOR, 1.0),
            strategy_name=self.name,
            trace_steps=[],
            data_source_id=model.graph_source,
            row_count=len(rows),
            truncated=truncated,
            empty_answer=not rows,
        )

    def _executor_for(self, model: Any) -> ReadOnlyGraphExecutor:
        """The executor for this request: the factory's binding, or the fixed one."""
        if self._executor_factory is not None:
            return self._executor_factory(model)
        if self._executor is None:
            # Unwired assembly: a refusal, not an AttributeError mid-request.
            raise ExecutionRefusedError("executor.unwired")
        return self._executor

    @staticmethod
    def _classify_unknown(error: BaseException, stage: str) -> TerminationReason:
        """Map an unwired dependency or a deadline expiry onto a controlled reason."""
        name = type(error).__name__
        if "Timeout" in name or "Deadline" in name:
            return TerminationReason.TIMEOUT
        if stage == "capability":
            return TerminationReason.TARGET_UNAVAILABLE
        return TerminationReason.MODEL_UNAVAILABLE

    @staticmethod
    def _record_failure(context: StrategyContext, stage: str, reason: TerminationReason) -> None:
        """Record only the step that actually ran before the termination."""
        context.trace.record(
            StepId.T2_CYPHER_FAILED,
            "failed",
            0,
            detail={"stage": stage, "reason": reason.value},
            tool_used="cypher",
        )
