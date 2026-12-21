# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trusted per-subject query authorization for explicit Cypher reads.

Native query authorization decides whether a caller may query a business
domain at all; it cannot derive which Neo4j nodes, filter keys, order-key
range or projected fields a Cypher read may touch. This module is that
separate, server-side decision: a versioned allow-rule per trusted subject,
business domain and graph source, injected by the deployment (or, locally, by
the disposable-test fixture) — never taken from a request payload.

The check order follows design.md §5: the business-domain query right first,
then the rule's own validity, then the node, filter key, order-key range and
every projected field. A request naming a restricted field is denied whole —
there is no partial projection, and no list of "the fields you may ask for
instead": the denial reason is internal, so callers learn only that access
was denied, never which terms exist.

Deployment rules arrive as an operator-controlled, versioned list
(:func:`load_grants`); the reserved disposable-test subject is refused there.
The fixed test subject and its revocable in-memory rules live in
:class:`TestAuthorization`, assembled only by the fixture that owns the
disposable run — no MCP parameter, auth-off local dev mode or deployment rule
file can enable them (design.md §5, "测试绑定的隔离").
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from coa_model_runtime.graph_verification import sha256
from coa_model_runtime.lpg import Version, _Contract
from pydantic import AwareDatetime, PositiveInt, StringConstraints

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]

DISCOVER_RIGHT = "discover"
QUERY_RIGHT = "query"

# The fixed subject of the disposable-test assembly. Deployment rules refuse
# it, so it can only ever be granted by the in-memory fixture rules.
TEST_SUBJECT = "vs02-disposable-test-subject"


class QueryAccessDeniedError(Exception):
    """A query was denied before any business instance was read.

    The reason is for the operator's log only. It is deliberately terse and
    never enumerates what *is* allowed: the caller sees a plain access-denied
    result, so invisible terms stay invisible (design.md §5).
    """

    def __init__(self, reason: str):
        """Record the internal reason; it is never sent to the caller."""
        self.reason = reason
        super().__init__(reason)


class QueryGrant(_Contract):
    """One versioned allow rule: what a trusted subject may read, and until when."""

    subject: str
    domain: Version
    graph_source: Version
    rights: frozenset[Literal["discover", "query"]]
    nodes: frozenset[Identifier]
    filter_keys: frozenset[Identifier]
    readable_fields: frozenset[Identifier]
    # ``None`` is an explicit whole-domain order-key permission; an explicit set
    # limits reads to those order keys. There is no third state.
    order_keys: frozenset[str] | None
    valid_from: AwareDatetime
    valid_until: AwareDatetime
    revision: PositiveInt

    def digest(self) -> str:
        """Stable rule identity for audit records, without the rule's contents."""
        return sha256(self.model_dump_json().encode())[:16]


class PermissionRequest:
    """What one query asks to read, after semantic binding and before compiling."""

    __slots__ = ("node", "filter_key", "order_key", "projection")

    def __init__(self, *, node: str, filter_key: str, order_key: str, projection: frozenset[str]):
        """Freeze one request: node label, single equality filter key and value, projections."""
        self.node = node
        self.filter_key = filter_key
        self.order_key = order_key
        self.projection = frozenset(projection)


class GrantedAuthorization:
    """The affirmative answer of one authorization check, for one request."""

    __slots__ = ("subject", "domain", "graph_source", "revision", "rule_digest")

    def __init__(self, *, subject: str, domain: str, graph_source: str, revision: int, rule_digest: str):
        """Record what was granted; carry no rule contents."""
        self.subject = subject
        self.domain = domain
        self.graph_source = graph_source
        self.revision = revision
        self.rule_digest = rule_digest


class QueryDecision:
    """One request's frozen authorization: the strategy re-checks final columns against it.

    The decision is created once per query from the matched rule snapshot and
    then reused for the compiler's final column set, so the initial check and
    the post-compile check answer from the same rule and the same digest — a
    rule that changes between the two checks cannot split one request into a
    granted plan and a delivered read. The raw rule never leaves this object;
    callers see only :meth:`require_readable` and the sanitized summary.
    """

    __slots__ = ("_grant", "_grant_rule")

    def __init__(
        self, *, subject: str, domain: str, graph_source: str, revision: int, rule_digest: str, grant_rule: Any = None
    ):
        """Freeze one decision; ``grant_rule`` is the private matched rule snapshot."""
        self._grant = GrantedAuthorization(
            subject=subject, domain=domain, graph_source=graph_source, revision=revision, rule_digest=rule_digest
        )
        self._grant_rule = grant_rule

    @property
    def granted(self) -> GrantedAuthorization:
        """The sanitized grant view for audit and traces."""
        return self._grant

    @property
    def revision(self) -> int:
        """The matched rule's revision."""
        return self._grant.revision

    @property
    def rule_digest(self) -> str:
        """The matched rule's digest."""
        return self._grant.rule_digest

    def summary(self) -> dict[str, Any]:
        """A sanitized summary for audit records — no rule contents."""
        return {
            "subject": self._grant.subject,
            "domain": self._grant.domain,
            "graph_source": self._grant.graph_source,
            "revision": self._grant.revision,
            "rule_digest": self._grant.rule_digest,
        }

    def require_readable(self, columns: Iterable[str]) -> None:
        """Refuse unless every final column is readable under the frozen rule.

        The compiler adds the business key to the returned columns; checking
        the *final* set here covers that implicit addition and any later
        projection change in one gate.

        Raises:
            QueryAccessDeniedError: Any column the frozen rule does not allow.
        """
        if self._grant_rule is None:
            raise QueryAccessDeniedError("decision_without_rule")
        readable = self._grant_rule.readable_fields
        for column in columns:
            if column not in readable:
                raise QueryAccessDeniedError("column_not_readable")


def validate_grants(grants: tuple[QueryGrant, ...]) -> None:
    """Validate an operator-supplied rule list before it is trusted.

    Deployment rules are themselves an attack surface: a malformed rule must
    fail closed at load, not at query time. Refused shapes include empty
    rights, a query rule with nothing to read, an unreadable mandatory order
    key, an inverted validity window, duplicate revisions, and the reserved
    disposable-test subject, which a deployment can never grant.
    """
    seen: set[tuple[str, str, str, int]] = set()
    for grant in grants:
        if not grant.rights:
            raise QueryAccessDeniedError("rules.empty_rights")
        if QUERY_RIGHT in grant.rights and not (grant.nodes and grant.filter_keys and grant.readable_fields):
            raise QueryAccessDeniedError("rules.query_rule_without_scope")
        if grant.order_keys is not None and not grant.order_keys:
            raise QueryAccessDeniedError("rules.empty_order_keys")
        if grant.valid_from >= grant.valid_until:
            raise QueryAccessDeniedError("rules.inverted_validity")
        scope = (grant.subject, grant.domain, grant.graph_source, grant.revision)
        if scope in seen:
            raise QueryAccessDeniedError("rules.duplicate_revision")
        seen.add(scope)
        if grant.subject == TEST_SUBJECT:
            raise QueryAccessDeniedError("rules.reserved_test_subject")


def load_grants(path: Path) -> tuple[QueryGrant, ...]:
    """Read and validate the deployment's operator-controlled rule list.

    A rule file that cannot be parsed or does not validate raises, so the
    feature stays closed rather than running on partial rules.
    """
    payload = json.loads(Path(path).read_bytes())
    if not isinstance(payload, list):
        raise QueryAccessDeniedError("rules.not_a_list")
    grants = tuple(QueryGrant.model_validate(item) for item in payload)
    validate_grants(grants)
    return grants


class TrustedQueryAuthorizationProvider:
    """Answers one question: may this subject read this, on this domain's graph source?"""

    def __init__(
        self,
        *,
        rules: Callable[[], tuple[QueryGrant, ...]],
        clock: Callable[[], datetime] | None = None,
    ):
        """Hold a rules source and a clock; both are re-read per check.

        Args:
            rules: Returns the currently effective rules. Deployments point
                this at a validated rule list; the disposable-test fixture
                points it at revocable in-memory rules.
            clock: Injectable now; tests move time across validity windows.
        """
        self._rules = rules
        self._clock = clock or (lambda: datetime.now(UTC))

    def decide(
        self,
        subject: str | None,
        domain: str,
        graph_source: str,
        request: PermissionRequest,
    ) -> QueryDecision:
        """Decide one request and freeze the matched rule for later column checks.

        Same checks and same denial reasons as :meth:`authorize`; the answer
        is the request-level decision the strategy re-checks the compiled
        columns against. The projection on ``request`` is validated now, and
        the compiler's final columns are validated by
        :meth:`QueryDecision.require_readable` from the same frozen snapshot.

        Raises:
            QueryAccessDeniedError: The same denials :meth:`authorize` raises.
        """
        if not subject:
            raise QueryAccessDeniedError("subject_missing")
        rules = self._rules()
        candidates = [
            grant
            for grant in rules
            if (grant.subject, grant.domain, grant.graph_source) == (subject, domain, graph_source)
        ]
        if not candidates:
            raise QueryAccessDeniedError("no_rule_for_scope")
        # The newest revision of the rule for this scope is the effective one.
        grant = max(candidates, key=lambda item: item.revision)
        if QUERY_RIGHT not in grant.rights:
            raise QueryAccessDeniedError("discovery_only")
        now = self._clock()
        if now < grant.valid_from:
            raise QueryAccessDeniedError("rule_not_yet_valid")
        if now >= grant.valid_until:
            raise QueryAccessDeniedError("rule_expired")
        if request.node not in grant.nodes:
            raise QueryAccessDeniedError("node_denied")
        if request.filter_key not in grant.filter_keys:
            raise QueryAccessDeniedError("filter_key_denied")
        if grant.order_keys is not None and request.order_key not in grant.order_keys:
            raise QueryAccessDeniedError("order_key_out_of_range")
        if not request.projection <= grant.readable_fields:
            raise QueryAccessDeniedError("field_not_readable")
        return QueryDecision(
            subject=grant.subject,
            domain=grant.domain,
            graph_source=grant.graph_source,
            revision=grant.revision,
            rule_digest=grant.digest(),
            grant_rule=grant,
        )

    def authorize(
        self,
        subject: str | None,
        domain: str,
        graph_source: str,
        request: PermissionRequest,
    ) -> GrantedAuthorization:
        """Check one request against the current rules for this subject and scope.

        Existing callers keep this shape: decide on the current rules, then
        require the requested projection readable under the frozen decision.

        Raises:
            QueryAccessDeniedError: No trusted subject, no rule for this exact
                subject/domain/source (including rules that exist only for
                another domain), a discovery-only grant, a rule outside its
                validity window, an unapproved node, filter key or order key,
                or any projected field the rule does not allow.
        """
        decision = self.decide(subject, domain, graph_source, request)
        decision.require_readable(request.projection)
        return decision.granted


class TestAuthorization:
    """The disposable-test assembly: a fixed subject with revocable in-memory rules.

    Only the fixture that owns the disposable run constructs this. The rules
    live in memory, are pinned to :data:`TEST_SUBJECT`, and vanish —
    individually or whole — the moment the fixture revokes them or the
    process ends. A deployment rule file cannot name the subject
    (:func:`validate_grants` refuses it), auth-off local dev mode identifies
    itself as ``local-dev``, and MCP parameters cannot carry an identity at
    all, so no configuration surface reaches this authorization.
    """

    def __init__(self, grant: QueryGrant):
        """Adopt one grant, re-pinned to the fixed test subject."""
        if grant.subject != TEST_SUBJECT:
            raise QueryAccessDeniedError("test_grant.wrong_subject")
        self._grants: list[QueryGrant] = [grant]

    @property
    def subject(self) -> str:
        """The fixed test subject injected into the query chain."""
        return TEST_SUBJECT

    def provider(self, *, clock: Callable[[], datetime] | None = None) -> TrustedQueryAuthorizationProvider:
        """A provider over the current in-memory rules, re-read per check."""
        return TrustedQueryAuthorizationProvider(rules=lambda: tuple(self._grants), clock=clock)

    def revoke(self) -> None:
        """Revoke every test rule; any later check on this subject is denied."""
        self._grants.clear()


def test_grant(**overrides: object) -> QueryGrant:
    """A disposable-test rule for the S2 order query, re-pinned to the test subject.

    The default grants query right on the ``SalesOrder`` node, the
    ``order_id`` filter key, order-status reading and the run's order keys;
    amount reading is deliberately absent so tests exercise "status readable,
    amount not". Overrides adjust single fields.
    """
    base = {
        "subject": TEST_SUBJECT,
        "domain": "retail",
        "graph_source": "s2-neo4j",
        "rights": frozenset({DISCOVER_RIGHT, QUERY_RIGHT}),
        "nodes": frozenset({"SalesOrder"}),
        "filter_keys": frozenset({"order_id"}),
        "readable_fields": frozenset({"order_id", "order_status"}),
        "order_keys": frozenset({"O001", "O003", "O005"}),
        # Rules take effect slightly before they are handed out, so a test clock
        # captured at fixture setup is inside the window.
        "valid_from": datetime.now(UTC) - timedelta(minutes=5),
        "valid_until": datetime.now(UTC) + timedelta(hours=1),
        "revision": 1,
    }
    return QueryGrant(**{**base, **overrides})  # type: ignore[arg-type]
