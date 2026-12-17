# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Controlled initialization for the local VS01 state directory.

Task 1.6 requires an initialization step, not just a bare ``register_namespace``
call: the operator names the state directory, the public UUID and the domain key
once, and everything downstream (ontology directories, graph IRIs, release
manifests) derives from that registration.

The step is deliberately narrow:

* It creates the state directory and ``control.sqlite3`` only when they are absent.
* It registers exactly one UUID ↔ domain-key pair, idempotently.
* It never overwrites an existing registration, never guesses a domain key from a
  directory name, and never registers a second domain implicitly.
* Every mutation names its operator; an unauthorized operator changes nothing.

Offline tests use the fixed fixture pair below so acceptance runs need no network,
no login and no cloud authorization.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from coa_common import validate_namespace_name

from .control import (
    ControlConflictError,
    LocalControl,
    NamespaceRecord,
    UnauthorizedOperatorError,
    validate_public_uuid,
)

CONTROL_DB_NAME = "control.sqlite3"

# Fixed offline pair for acceptance runs. The UUID matches the VS01 design's
# registration example and the VS00 fixture, so the three slices share one domain.
FIXTURE_NAMESPACE_UUID = "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1"
FIXTURE_DOMAIN_KEY = "retail"

# A second, independent pair for cross-domain isolation checks.
FIXTURE_ALT_NAMESPACE_UUID = "3f2a9c74-1d58-4e6b-9a21-5c7d0e4b8f36"
FIXTURE_ALT_DOMAIN_KEY = "logistics"


@dataclass(frozen=True)
class InitializationResult:
    """Outcome of one initialization step.

    ``created`` is True only when this call created the state directory and the
    control database. ``already_registered`` is True when the same pair was
    already present, which is the idempotent path and not an error.
    """

    namespace: NamespaceRecord
    control_path: Path
    state_dir: Path
    created: bool
    already_registered: bool

    @property
    def ontologies_dir(self) -> Path:
        """Directory that holds this domain's immutable revisions and releases."""
        return self.state_dir / "ontologies" / self.namespace.domain_key


def control_db_path(state_dir: Path | str) -> Path:
    """Return the control database path for *state_dir* without creating anything."""
    return Path(state_dir) / CONTROL_DB_NAME


def initialize_state(
    state_dir: Path | str,
    namespace_uuid: str,
    domain_key: str,
    *,
    operator: str,
    admin_operators: frozenset[str] | None = None,
) -> InitializationResult:
    """Run the controlled initialization step for one business domain.

    Args:
        state_dir: host directory for ``control.sqlite3`` and ``ontologies/``.
            It must live outside the source tree; the caller chooses it.
        namespace_uuid: public UUID v4 used by MCP, the Schema API and local
            start arguments.
        domain_key: local single-segment domain key used for directories and
            graph IRIs. Path separators, ``.`` and ``..`` are rejected.
        operator: name of the operator performing the step. It must appear in
            *admin_operators*.
        admin_operators: operator names allowed to mutate the control library.
            Defaults to the single *operator* performing this call.

    Returns:
        The registration plus whether this call created the state and whether the
        pair was already registered.

    Raises:
        ValueError: the UUID or domain key is malformed. Nothing is created.
        UnauthorizedOperatorError: *operator* is not an authorized administrator.
            Nothing is created.
        ControlConflictError: either side is already bound to a different value.
            The existing registration and deployment pointer are untouched.
    """
    # Validate before touching the filesystem so a malformed input cannot leave a
    # half-created state directory behind.
    validate_public_uuid(namespace_uuid)
    validate_namespace_name(domain_key)
    if not operator:
        raise ValueError("An operator name is required for initialization")

    admins = admin_operators if admin_operators is not None else frozenset({operator})
    if operator not in admins:
        raise UnauthorizedOperatorError(f"Operator {operator!r} is not an authorized administrator")

    root = Path(state_dir)
    db_path = control_db_path(root)
    created = not db_path.exists()
    root.mkdir(parents=True, exist_ok=True)

    with LocalControl(db_path, admin_operators=admins) as control:
        existing = control.resolve_namespace(namespace_uuid)
        already_registered = existing is not None and existing.domain_key == domain_key
        control.register_namespace(namespace_uuid, domain_key, operator=operator)
        record = control.resolve_namespace(namespace_uuid)

    if record is None:  # pragma: no cover - register_namespace would have raised
        raise ControlConflictError(f"Registration of {namespace_uuid} did not persist")

    return InitializationResult(
        namespace=record,
        control_path=db_path,
        state_dir=root,
        created=created,
        already_registered=already_registered,
    )


def initialize_fixture_state(
    state_dir: Path | str,
    *,
    operator: str = "vs01-local",
) -> InitializationResult:
    """Initialize *state_dir* with the fixed offline fixture pair.

    Acceptance runs use this so no network, login or cloud authorization is
    involved and the domain identity is identical across runs.
    """
    return initialize_state(
        state_dir,
        FIXTURE_NAMESPACE_UUID,
        FIXTURE_DOMAIN_KEY,
        operator=operator,
        admin_operators=frozenset({operator}),
    )


__all__ = [
    "CONTROL_DB_NAME",
    "FIXTURE_ALT_DOMAIN_KEY",
    "FIXTURE_ALT_NAMESPACE_UUID",
    "FIXTURE_DOMAIN_KEY",
    "FIXTURE_NAMESPACE_UUID",
    "InitializationResult",
    "control_db_path",
    "initialize_fixture_state",
    "initialize_state",
]
