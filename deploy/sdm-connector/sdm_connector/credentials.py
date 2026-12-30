# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Credential resolution for the self-hosted SDM connector.

The trusted registry carries credential *references*, never values. Values live
in the environment (``SDM_CREDENTIAL_<REF>``) or, for query API keys only,
in the mounted JSON file named by ``SDM_API_KEYS_FILE``. They are resolved only
at the point of use: discovery resolves the metadata credential ref, the later
query slices resolve the query credential ref. Keeping every resolution behind
one class makes the "discovery never touches the query credential" claim
observable — a caller can wrap :class:`SdmCredentialResolver` and count
per-ref resolutions.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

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

    def api_key_for(self, ref: str) -> str:
        """Resolve the Studio key on each submission, never falling back after a file error.

        Studio issues an apk_ identifier (ak) and sk_ secret (sk). The identifier
        is for operator inventory only. Only the secret belongs in X-API-Key.
        """
        path = self._environ.get("SDM_API_KEYS_FILE")
        if path is None:
            return self.resolve(ref)
        try:
            keys = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            raise CredentialResolutionError("SDM_API_KEYS_FILE is unreadable or invalid JSON") from None
        entry = keys.get(ref) if isinstance(keys, dict) and ref.strip() else None
        if not isinstance(entry, dict):
            raise CredentialResolutionError("missing query credential in SDM_API_KEYS_FILE")
        ak, sk = entry.get("ak"), entry.get("sk")
        if not (
            isinstance(ak, str)
            and re.fullmatch(r"apk_[A-Za-z0-9_-]+", ak)
            and isinstance(sk, str)
            and re.fullmatch(r"sk_[A-Za-z0-9_-]+", sk)
        ):
            raise CredentialResolutionError("invalid SDM_API_KEYS_FILE entry: expected apk_ ID and sk_ API key")
        return sk

    def bearer_for(self, ref: str) -> str:
        """The Authorization header value carrying ``ref``'s credential."""
        return f"Bearer {self.resolve(ref)}"
