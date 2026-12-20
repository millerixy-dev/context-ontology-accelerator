# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Explicit Namespace management extension for the local control plane.

Management mode is opt-in per process (``--enable-namespace-management``) and
adds exactly two operations to the Profile reads: ``POST /namespaces``
(CreateNamespace) and ``GET /namespaces/{namespaceId}`` (GetNamespace). The
services here are shared, read-only collaborators (DAOs, the authorization
service, the trusted identity configuration) plus a per-call LocalControl
connection factory bound to the state directory; the operation processors
themselves are wired at startup.

The internal operator name is a fixed server-side constant: user input never
reaches ``LocalControl.register_namespace`` as an operator, so no caller can
insert itself into the admin set.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coa_mcp.local_auth.service import AuthorizationService

from .handlers import OperationResult

# The trusted internal operator LocalControl mutations run under. Fixed at
# startup, never derived from request data.
MANAGEMENT_OPERATOR = "coa-local-control-plane"


@dataclass(frozen=True)
class ManagementHandlers:
    """The two management operation processors bound at startup.

    Signatures are the final gate-dispatch contract: keyword-only, returning an
    :class:`OperationResult`. Tests may bind substitute processors; the real
    processors are wired by the provisioning implementation groups.
    """

    create_namespace: Callable[..., OperationResult]
    get_namespace: Callable[..., OperationResult]


@dataclass
class ManagementServices:
    """Everything a management operation needs; shared across requests.

    ``control_factory`` opens a fresh LocalControl connection on the state
    directory's ``control.sqlite3`` per call; callers close what they open.
    The DAOs and the authorization service are the same instances the Profile
    reads use — management adds no second data plane. The table names feed
    the cross-table activation transaction, which must address each physical
    table explicitly.
    """

    authz: AuthorizationService
    namespaces_dao: Any
    roles_dao: Any
    mappings_dao: Any
    control_factory: Callable[[], Any]
    # Trusted configuration for owner resolution; None in engine-level tests
    # and storage verification that never resolve an owner.
    trust_config_path: Path | None
    namespaces_table: str
    roles_table: str
    mappings_table: str
    handlers: ManagementHandlers | None = None
