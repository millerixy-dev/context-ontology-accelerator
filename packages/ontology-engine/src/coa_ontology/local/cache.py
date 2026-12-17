# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Deployment-scoped cache for local discovery results (VS01).

Design "缓存与响应": a cached result may be reused only after the business
domain UUID and the current deployment have been re-checked, and entries are
isolated by domain, deployment number and request parameters. A cross-domain
request is refused outright rather than served from another domain's entry.

Invalidation is a consequence of the key, not a separate bookkeeping step: an
entry records the update sequence it was computed under, and a read compares it
with the ACTIVE pointer. As soon as a deployment, rollback or rebuild moves the
pointer, every entry bound to the previous deployment stops matching and is
dropped, so a response can never mix two releases.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .control import LocalControl, UnknownNamespaceError

log = logging.getLogger(__name__)


class CrossDomainCacheError(Exception):
    """A request tried to read an entry belonging to another business domain."""


@dataclass(frozen=True)
class CacheScope:
    """The deployment a cache entry is bound to.

    Attributes:
        domain_key: the registered local domain key.
        namespace_uuid: the public UUID the request was resolved from.
        release: the ACTIVE release when the entry was computed.
        update_seq: the deployment sequence when the entry was computed.
    """

    domain_key: str
    namespace_uuid: str
    release: str
    update_seq: int


@dataclass
class _Entry:
    """One cached value together with the deployment it was computed under."""

    scope: CacheScope
    value: Any


def _canonical_params(params: dict[str, Any]) -> str:
    """Return a stable string for the request parameters, so equal requests share a key."""
    return json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass
class DeploymentScopedCache:
    """A cache whose entries expire exactly when the domain's deployment changes.

    Attributes:
        control: the control library that holds the UUID mapping and the pointer.
    """

    control: LocalControl
    _entries: dict[tuple[str, int, str], _Entry] = field(default_factory=dict, repr=False)

    # ── scope resolution ─────────────────────────────────────────────────────

    def current_scope(self, namespace_uuid: str) -> CacheScope:
        """Resolve the deployment a request must be served from.

        Args:
            namespace_uuid: the public UUID the caller was started with.

        Returns:
            The domain and its current deployment.

        Raises:
            UnknownNamespaceError: the UUID is not registered. Nothing is served
                and no other domain is consulted.
            LookupError: the domain is registered but has no ACTIVE deployment.
        """
        record = self.control.resolve_namespace(namespace_uuid)
        if record is None:
            raise UnknownNamespaceError(f"No namespace registered for UUID {namespace_uuid!r}")
        pointer = self.control.active(record.domain_key)
        if pointer is None or pointer.active_release is None:
            raise LookupError(f"Domain {record.domain_key!r} has no ACTIVE deployment")
        return CacheScope(
            domain_key=record.domain_key,
            namespace_uuid=namespace_uuid,
            release=pointer.active_release,
            update_seq=pointer.update_seq,
        )

    # ── reads and writes ─────────────────────────────────────────────────────

    def get(self, namespace_uuid: str, params: dict[str, Any]) -> Any | None:
        """Return the cached value for this request, or None when it may not be reused.

        The domain and the current deployment are re-checked on every read, so an
        entry computed under an earlier deployment is never returned after the
        pointer has moved.

        Raises:
            UnknownNamespaceError: the UUID is not registered.
            LookupError: the domain has no ACTIVE deployment.
        """
        scope = self.current_scope(namespace_uuid)
        key = (scope.domain_key, scope.update_seq, _canonical_params(params))
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.scope.namespace_uuid != namespace_uuid:
            raise CrossDomainCacheError(
                f"Cache entry of {entry.scope.domain_key!r} may not be served to {namespace_uuid!r}"
            )
        return entry.value

    def put(self, namespace_uuid: str, params: dict[str, Any], value: Any) -> CacheScope:
        """Store a value under the domain's current deployment and request parameters.

        Returns:
            The scope the value was bound to.
        """
        scope = self.current_scope(namespace_uuid)
        key = (scope.domain_key, scope.update_seq, _canonical_params(params))
        self._entries[key] = _Entry(scope=scope, value=value)
        return scope

    # ── invalidation ─────────────────────────────────────────────────────────

    def invalidate_stale(self) -> int:
        """Drop every entry whose deployment is no longer the domain's ACTIVE one.

        Returns:
            The number of dropped entries.
        """
        dropped = 0
        for key, entry in list(self._entries.items()):
            pointer = self.control.active(entry.scope.domain_key)
            if pointer is None or pointer.update_seq != entry.scope.update_seq:
                del self._entries[key]
                dropped += 1
        if dropped:
            log.info("invalidated %d cache entr(ies) bound to a superseded deployment", dropped)
        return dropped

    def size(self) -> int:
        """Return the number of entries currently held."""
        return len(self._entries)


__all__ = [
    "CacheScope",
    "CrossDomainCacheError",
    "DeploymentScopedCache",
]
