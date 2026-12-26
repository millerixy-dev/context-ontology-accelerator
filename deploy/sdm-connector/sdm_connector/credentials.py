# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Credential resolution for the self-hosted SDM connector.

The trusted registry carries credential *references*, never values. Values live
in the deployer's environment (``SDM_CREDENTIAL_<REF>``) and are resolved only
at the point of use: discovery resolves the metadata credential ref, the later
query slices resolve the query credential ref. Keeping every resolution behind
one class makes the "discovery never touches the query credential" claim
observable — a caller can wrap :class:`SdmCredentialResolver` and count
per-ref resolutions.
"""

from __future__ import annotations

import os
import re

_REF_SAFE = re.compile(r"[^A-Za-z0-9]+")


class CredentialResolutionError(RuntimeError):
    """A credential reference could not be resolved to a value."""


class SdmCredentialResolver:
    """Resolve a registry credential reference to its deployment-side value."""

    def __init__(self, *, environ: dict[str, str] | None = None) -> None:
        """Bind the environment values are read from (tests may inject one)."""
        self._environ = os.environ if environ is None else environ

    def env_name(self, ref: str) -> str:
        """The environment variable a reference resolves from."""
        return "SDM_CREDENTIAL_" + _REF_SAFE.sub("_", ref).upper().strip("_")

    def resolve(self, ref: str) -> str:
        """Return the credential value for ``ref``.

        Raises:
            CredentialResolutionError: the reference is empty or its
                environment variable is unset/empty. Discovery fails rather
                than calling the SDM API anonymously.
        """
        name = self.env_name(ref or "")
        if not ref or not ref.strip() or name == "SDM_CREDENTIAL_":
            raise CredentialResolutionError("credential reference is empty; the registry entry is malformed")
        value = self._environ.get(name, "")
        if not value:
            raise CredentialResolutionError(
                f"credential '{ref}' is not configured for this deployment: set {name} to the "
                "metadata credential value the SDM API accepts"
            )
        return value

    def bearer_for(self, ref: str) -> str:
        """The Authorization header value carrying ``ref``'s credential."""
        return f"Bearer {self.resolve(ref)}"
