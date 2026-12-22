# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Opt-in local graph-source registry and read-only Neo4j access."""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, PositiveFloat, model_validator

from .lpg import Version, _Contract


class GraphSourceError(ValueError):
    """A source is disabled, unapproved or unavailable."""


class GraphTarget(_Contract):
    """An operator-approved target and credential reference, without a password."""

    domain: Version
    graph_source: Version
    database: Version
    generation: Version
    uri: Version
    username: Version
    password_env: Version
    timeout: PositiveFloat = 10
    enabled: bool = False

    @model_validator(mode="after")
    def validate_target(self) -> "GraphTarget":
        """Exclude URI credentials, routing parameters and ambiguous targets."""
        parsed = urlsplit(self.uri)
        if (
            parsed.scheme not in {"bolt", "bolt+s"}
            or not parsed.hostname
            or parsed.port is None
            or parsed.path not in {"", "/"}
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("expected a direct Bolt URI with host and port")
        if not self.password_env.startswith("COA_VS01_"):
            raise ValueError("expected a VS01 password environment reference")
        return self


class ReadOnlyProof(_Contract):
    """Deployment-side evidence supplied by the operator, scoped and time-limited."""

    target: GraphTarget
    roles: frozenset[Version]
    authorization: Literal["independent-read-only-account"]
    evidence_ref: Version
    expires_at: AwareDatetime


def proof_digest(proof: ReadOnlyProof) -> str:
    """Stable digest of a proof: what a report's ``proof_sha256`` must equal.

    Roles are sorted so an equivalent proof with reordered roles hashes the
    same. The formal activation and resolve entries, and the deployment query
    executor, all compare this digest against the verification report's
    ``proof_sha256`` — which is also why a disposable-test report (whose proof
    digest is the VS02 test sentinel) can never satisfy a formal check.
    """
    data = proof.model_dump(mode="json")
    data["roles"] = sorted(proof.roles)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class GraphRegistry(_Contract):
    """Trusted local registry, supplied by the developer outside MCP."""

    targets: tuple[GraphTarget, ...]

    def resolve(self, domain: str, source: str, generation: str) -> GraphTarget:
        """Resolve exactly one enabled target by its full scope."""
        matches = [t for t in self.targets if (t.domain, t.graph_source, t.generation) == (domain, source, generation)]
        if len(matches) != 1 or not matches[0].enabled:
            raise GraphSourceError("graph_source.unregistered_or_disabled")
        return matches[0]


def load_registry(path: Path | None) -> GraphRegistry:
    """Read operator configuration; an absent configuration disables the feature."""
    if path is None:
        raise GraphSourceError("graph_source.disabled")
    return GraphRegistry.model_validate_json(path.read_bytes())


def verify_read_only_proof(target: GraphTarget, proof: ReadOnlyProof) -> None:
    """Check the proof matches the registered endpoint, identity and generation."""
    if (
        not target.enabled
        or proof.target != target
        or proof.expires_at <= datetime.now(UTC)
        or not proof.roles.difference({"PUBLIC"})
        or proof.roles.intersection({"admin", "architect", "publisher", "editor"})
        or target.username == "neo4j"
    ):
        raise GraphSourceError("graph_source.read_only_proof")


def read_graph[T](
    target: GraphTarget, proof: ReadOnlyProof, credentials: Callable[[str], str | None], operation: Callable[[Any], T]
) -> T:
    """Run a local verification reader in an explicitly read-only transaction."""
    verify_read_only_proof(target, proof)
    password = credentials(target.password_env)
    if not password:
        raise GraphSourceError("graph_source.missing_credentials")
    try:
        neo4j = import_module("neo4j")
    except ImportError:
        raise GraphSourceError("graph_source.driver_unavailable") from None

    # The identity probe is an administration statement and the database probe
    # a read query; the current server refuses to mix statement types in one
    # explicit transaction, so each check (and the operation itself) runs in
    # its own read transaction, in that order.
    def probe_user(tx: Any) -> Any:
        return tx.run("SHOW CURRENT USER").single(strict=True)

    def probe_database(tx: Any) -> Any:
        return tx.run("CALL db.info() YIELD name RETURN name").single(strict=True)

    try:
        with (
            neo4j.GraphDatabase.driver(
                target.uri,
                auth=(target.username, password),
                connection_timeout=target.timeout,
                connection_acquisition_timeout=target.timeout,
                max_transaction_retry_time=0,
            ) as driver,
            driver.session(database=target.database, default_access_mode=neo4j.READ_ACCESS) as session,
        ):
            user = session.execute_read(neo4j.unit_of_work(timeout=target.timeout)(probe_user))
            if user["user"] != target.username or frozenset(user["roles"] or ()) != proof.roles:
                raise GraphSourceError("graph_source.identity_mismatch")
            database = session.execute_read(neo4j.unit_of_work(timeout=target.timeout)(probe_database))
            if database["name"] != target.database:
                raise GraphSourceError("graph_source.database_mismatch")
            verify_read_only_proof(target, proof)
            return session.execute_read(neo4j.unit_of_work(timeout=target.timeout)(operation))
    except (
        neo4j.exceptions.Neo4jError,
        neo4j.exceptions.DriverError,
        OSError,
    ):
        raise GraphSourceError("graph_source.connection_or_read_failed") from None
