# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resolve a verified access token into the trusted local request identity.

``OidcIdentityProvider`` closes the gap between HTTP authentication and the
VS-AUTH-01 authorization service: every request re-reads the current binding
and the current trusted identity file, so disablement, removal, group changes
and revocations take effect on the next request even while the access token
itself is still valid. Token claims never add permissions — groups, verified
email and enablement come from the trusted configuration only.

Shareable state: the provider instance may be shared across threads because
it holds only immutable configuration; each ``resolve`` builds a fresh
``BindingStore`` (and therefore a fresh, non-thread-safe DAO instance) and
returns an immutable ``RequestIdentity``. No identity, binding result, group
set or decision is kept across requests.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from coa_common.auth.oidc_authorizer import OIDCTokenAuthorizer  # noqa: F401  # contract guard: key-selection hook

from .identity import (
    FileIdentityProvider,
    PrincipalDisabledError,
    PrincipalIdentity,
)
from .oidc_binding import BindingStore, BindingUnavailableError, OidcBindingError
from .oidc_token import VerifiedAccessToken


class IdentityDeniedError(Exception):
    """403-class outcome: the verified identity has no usable local principal."""


class OidcIdentityUnavailableError(Exception):
    """503-class outcome: a dependency of identity resolution is unavailable."""


@dataclass(frozen=True)
class RequestIdentity:
    """The immutable trusted identity for one request."""

    principal: PrincipalIdentity
    namespaces: tuple[str, ...] | None

    def allows_namespace(self, namespace_id: str) -> bool:
        """Verified token restrictions may only narrow; None means unrestricted."""
        return self.namespaces is None or namespace_id in self.namespaces


class OidcIdentityProvider:
    """Bind one verified token to the current local principal, per request."""

    def __init__(
        self,
        *,
        binding_store_factory: Callable[[], BindingStore],
        identity_config_path: Path,
    ) -> None:
        """Configure the binding source and the trusted identity file.

        ``binding_store_factory`` must return an independent store each call
        so concurrent requests never share a non-thread-safe DAO instance.
        """
        self._binding_store_factory = binding_store_factory
        self._identity_config_path = identity_config_path

    def resolve(self, context: VerifiedAccessToken) -> RequestIdentity:
        """Resolve one verified token into the current trusted identity.

        Unbound identities and disabled or removed principals are
        authorization outcomes (403-class); binding storage and trusted
        configuration faults are dependency failures (503-class). Both stop
        before any role query or business read.
        """
        store = self._binding_store_factory()
        try:
            principal_id = store.resolve(issuer=context.issuer, subject=context.subject)
        except BindingUnavailableError:
            raise
        except OidcBindingError as exc:
            raise OidcIdentityUnavailableError(f"binding_lookup_failed:{exc}") from exc
        if principal_id is None:
            raise IdentityDeniedError("identity_not_bound")

        try:
            identity = FileIdentityProvider(self._identity_config_path, principal_id).resolve()
        except PrincipalDisabledError:
            raise IdentityDeniedError(f"principal_disabled_or_removed:{principal_id}") from None
        if identity.user_id != principal_id:
            raise OidcIdentityUnavailableError("identity_binding_mismatch")
        return RequestIdentity(principal=identity, namespaces=context.namespaces)
