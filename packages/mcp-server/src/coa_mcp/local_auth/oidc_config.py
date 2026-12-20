# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trusted OIDC issuer configuration for the local authentication path.

The file is operator-controlled and lists every issuer the local API may
accept, together with its fixed JWKS address, permitted clients and the single
API audience access tokens must carry. Nothing in this file is derived from
request data; unverified claims may at most select an already registered
issuer entry. Startup validation rejects non-loopback sources and blank
allow-lists before any token is accepted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

CONFIG_VERSION = 1
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class TrustedConfigError(Exception):
    """The trusted OIDC configuration is missing, unreadable or invalid."""


@dataclass(frozen=True)
class IssuerConfig:
    """One trusted issuer with its fixed key source and client allow-list."""

    issuer: str
    jwks_uri: str
    clients: tuple[str, ...]
    audience: str

    def validate(self) -> list[str]:
        """Return configuration errors for this issuer entry."""
        errors: list[str] = []
        if not self.issuer:
            errors.append("issuer_blank")
        elif urlparse(self.issuer).scheme != "http" or urlparse(self.issuer).hostname not in LOOPBACK_HOSTS:
            errors.append("issuer_not_loopback")
        if not self.jwks_uri:
            errors.append("jwks_uri_blank")
        else:
            parsed = urlparse(self.jwks_uri)
            if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
                errors.append("jwks_uri_not_loopback")
            if parsed.query or parsed.fragment or parsed.username or parsed.password:
                errors.append("jwks_uri_extra_components")
        if not self.clients:
            errors.append("clients_blank")
        elif any(not client for client in self.clients):
            errors.append("client_blank_entry")
        if not self.audience:
            errors.append("audience_blank")
        return errors

    def to_dict(self) -> dict[str, object]:
        """Serialize this issuer to a plain dict."""
        return {
            "issuer": self.issuer,
            "jwks_uri": self.jwks_uri,
            "clients": list(self.clients),
            "audience": self.audience,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> IssuerConfig:
        """Build one issuer entry from a plain dict."""
        if not isinstance(data, dict):
            raise TrustedConfigError("issuer entry must be an object")
        clients = data.get("clients")
        if not isinstance(clients, list) or not all(isinstance(c, str) for c in clients):
            raise TrustedConfigError("clients must be a list of strings")
        return cls(
            issuer=str(data.get("issuer", "")),
            jwks_uri=str(data.get("jwks_uri", "")),
            clients=tuple(clients),
            audience=str(data.get("audience", "")),
        )


@dataclass(frozen=True)
class TrustedOidcConfig:
    """The complete trusted issuer list for the local API."""

    issuers: tuple[IssuerConfig, ...]

    def issuer_config(self, issuer: str) -> IssuerConfig | None:
        """Return the exact-match entry for *issuer*, or None."""
        for entry in self.issuers:
            if entry.issuer == issuer:
                return entry
        return None

    def client_ids(self) -> frozenset[str]:
        """All client ids permitted across issuers."""
        return frozenset(client for entry in self.issuers for client in entry.clients)

    def validate(self) -> list[str]:
        """Return configuration errors; duplicate issuers or clients are rejected."""
        errors: list[str] = []
        if not self.issuers:
            errors.append("issuers_blank")
        seen_issuers: set[str] = set()
        for index, entry in enumerate(self.issuers):
            if entry.issuer and entry.issuer in seen_issuers:
                errors.append(f"duplicate_issuer[{index}]")
            seen_issuers.add(entry.issuer)
            for problem in entry.validate():
                errors.append(f"issuer[{index}]:{problem}")
        seen_clients: set[str] = set()
        for client in self.client_ids():
            if client in seen_clients:
                errors.append(f"duplicate_client:{client}")
            seen_clients.add(client)
        return errors

    def to_dict(self) -> dict[str, object]:
        """Serialize the config to a plain dict."""
        return {"version": CONFIG_VERSION, "issuers": [entry.to_dict() for entry in self.issuers]}

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TrustedOidcConfig:
        """Build the config from a plain dict."""
        if not isinstance(data, dict) or data.get("version") != CONFIG_VERSION:
            raise TrustedConfigError("unsupported trusted oidc config version")
        issuers_raw = data.get("issuers")
        if not isinstance(issuers_raw, list):
            raise TrustedConfigError("issuers must be a list")
        return cls(issuers=tuple(IssuerConfig.from_dict(entry) for entry in issuers_raw))


def load_trusted_config(path: Path) -> TrustedOidcConfig:
    """Load and validate the trusted issuer config; raise on any defect."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise TrustedConfigError(f"trusted oidc config not found: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise TrustedConfigError(f"trusted oidc config unreadable: {exc}") from exc
    config = TrustedOidcConfig.from_dict(raw)
    errors = config.validate()
    if errors:
        raise TrustedConfigError("invalid trusted oidc config: " + ", ".join(errors))
    return config
