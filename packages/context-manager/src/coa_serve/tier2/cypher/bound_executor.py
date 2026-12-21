# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The request-level executor adapter: one read bound to one verified snapshot.

The strategy compiles a plan against one :class:`EffectiveModel`; execution
must then happen against exactly that snapshot, not whatever the pointer says
by the time the statement is sent. This adapter freezes the model's binding
identity into an :class:`ExpectedBinding` and hands every read to the formal
executor's controlled entry (:meth:`VerifiedNeo4jExecutor.execute_bound`),
which refuses before the statement — and again before delivery — when the
binding it actually resolves is not that snapshot.

The adapter implements the same :class:`ReadOnlyGraphExecutor` protocol as the
disposable rehearsal executor, so one contract test covers both adapters. The
fixed-executor injection stays untouched: an assembly that wires the formal
executor directly keeps today's before/after equality semantics.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .executor import ControlledPlan, ExecutionTicket
from .verified_executor import ExpectedBinding, VerifiedNeo4jExecutor


@dataclass(frozen=True)
class BoundRequest:
    """One request's frozen execution context: target identity plus correlation."""

    domain: str
    graph_source: str
    expected: ExpectedBinding
    ticket: ExecutionTicket


class BoundNeo4jExecutor:
    """Executes against the snapshot the plan was compiled from, and only that one.

    Satisfies the :class:`ReadOnlyGraphExecutor` protocol (same ``execute``
    shape as the disposable rehearsal executor), which the shared contract
    test asserts for both adapters.
    """

    def __init__(self, *, executor: VerifiedNeo4jExecutor, request: BoundRequest):
        """Bind one formal executor to one request's frozen snapshot and ticket."""
        self._executor = executor
        self._request = request

    @property
    def request(self) -> BoundRequest:
        """The frozen request context, for audit and contract tests."""
        return self._request

    def execute(
        self,
        plan: ControlledPlan,
        *,
        deadline: float | None = None,
        ticket: ExecutionTicket | None = None,
    ) -> list[dict[str, Any]]:
        """Run one controlled read under the frozen expected binding."""
        return self._executor.execute_bound(
            plan,
            expected=self._request.expected,
            domain=self._request.domain,
            graph_source=self._request.graph_source,
            deadline=deadline,
            ticket=ticket or self._request.ticket,
        )
