# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-level trusted identity backed by an operator-controlled config file.

The controlled stdio process binds one stable principal at startup. Every
request re-reads the trusted config so operator changes to group membership,
enablement or email binding take effect on the next call. The config is saved
atomically with restricted permissions; a caller cannot influence identity
through tool arguments.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from coa_common import sanitize_principal_key

CONFIG_VERSION = 1


class IdentityUnavailableError(Exception):
    """The trusted identity source cannot be read or parsed (service failure)."""


class PrincipalDisabledError(Exception):
    """The bound principal is disabled or removed (authorization outcome)."""


@dataclass(frozen=True)
class PrincipalIdentity:
    """The trusted identity for one request."""

    user_id: str
    email: str = ""
    groups: tuple[str, ...] = ()
    enabled: bool = True


class IdentityProvider(Protocol):
    """Resolve a trusted identity for the current request."""

    def resolve(self) -> PrincipalIdentity:
        """Return the trusted identity for this request."""
        ...


@dataclass(frozen=True)
class PrincipalRecord:
    """A persisted principal entry."""

    user_id: str
    email: str = ""
    email_verified: bool = False
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize this principal to a plain dict."""
        return {
            "user_id": self.user_id,
            "email": self.email,
            "email_verified": self.email_verified,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PrincipalRecord:
        """Build a principal from a plain dict."""
        return cls(
            user_id=str(data["user_id"]),
            email=str(data.get("email", "")),
            email_verified=bool(data.get("email_verified", False)),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class GroupRecord:
    """A persisted trusted group and its members."""

    name: str
    enabled: bool = True
    members: frozenset[str] = field(default_factory=frozenset)

    def to_dict(self) -> dict[str, Any]:
        """Serialize this group to a plain dict."""
        return {"name": self.name, "enabled": self.enabled, "members": sorted(self.members)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GroupRecord:
        """Build a group from a plain dict."""
        members = data.get("members", [])
        if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
            raise ValueError("invalid group members")
        return cls(name=str(data["name"]), enabled=bool(data.get("enabled", True)), members=frozenset(members))


@dataclass(frozen=True)
class TrustConfig:
    """The complete trusted identity configuration."""

    principals: dict[str, PrincipalRecord] = field(default_factory=dict)
    groups: dict[str, GroupRecord] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full trusted config to a plain dict."""
        return {
            "version": CONFIG_VERSION,
            "principals": {key: value.to_dict() for key, value in self.principals.items()},
            "groups": {key: value.to_dict() for key, value in self.groups.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrustConfig:
        """Build a trusted config from a plain dict."""
        if data.get("version") != CONFIG_VERSION:
            raise ValueError("unsupported trust config version")
        principals_raw = data.get("principals")
        groups_raw = data.get("groups")
        if not isinstance(principals_raw, dict) or not isinstance(groups_raw, dict):
            raise ValueError("invalid trust config shape")
        principals = {key: PrincipalRecord.from_dict(value) for key, value in principals_raw.items()}
        groups = {key: GroupRecord.from_dict(value) for key, value in groups_raw.items()}
        return cls(principals=principals, groups=groups)


def normalize_email(value: str) -> str:
    """Normalize an email for native principal-key encoding (lowercase, trimmed)."""
    return value.strip().lower()


def validate_config(config: TrustConfig) -> list[str]:
    """Return errors: every principal id and verified email must map to a unique User:: key."""
    errors: list[str] = []
    seen: dict[str, str] = {}
    for key, record in config.principals.items():
        identifiers = [record.user_id]
        if record.email_verified and record.email:
            identifiers.append(normalize_email(record.email))
        for identifier in identifiers:
            principal_key = f"User::{sanitize_principal_key(identifier)}"
            owner = seen.get(principal_key)
            if owner is not None and owner != key:
                errors.append(f"principal_key_conflict:{principal_key}")
            seen[principal_key] = key
    return errors


def atomic_save(config: TrustConfig, path: Path) -> None:
    """Validate and atomically persist *config* with owner-only permissions."""
    errors = validate_config(config)
    if errors:
        raise ValueError("invalid trust config: " + ", ".join(errors))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".coa-auth-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config.to_dict(), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def load_config(path: Path) -> TrustConfig:
    """Load and validate the trusted config; raises IdentityUnavailableError on any problem."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        config = TrustConfig.from_dict(data)
    except Exception as exc:
        raise IdentityUnavailableError(f"cannot read trusted identity config: {type(exc).__name__}") from exc
    errors = validate_config(config)
    if errors:
        raise IdentityUnavailableError("invalid trusted identity config: " + ", ".join(errors))
    return config


class FileIdentityProvider:
    """Resolve the bound principal from the trusted config on every request."""

    def __init__(self, path: Path, bound_user_id: str) -> None:
        """Bind this provider to a config path and a stable principal id."""
        if not bound_user_id:
            raise ValueError("bound_user_id is required")
        self._path = path
        self._bound_user_id = bound_user_id

    def resolve(self) -> PrincipalIdentity:
        """Re-read the trusted config and resolve the bound principal."""
        config = load_config(self._path)
        record = config.principals.get(self._bound_user_id)
        if record is None or not record.enabled:
            raise PrincipalDisabledError(f"principal is disabled or removed: {self._bound_user_id}")
        email = normalize_email(record.email) if record.email_verified and record.email else ""
        groups = tuple(
            name for name, group in config.groups.items() if group.enabled and self._bound_user_id in group.members
        )
        return PrincipalIdentity(user_id=record.user_id, email=email, groups=groups, enabled=True)


class InMemoryIdentityProvider:
    """In-memory provider for concurrent cross-principal authorization tests."""

    def __init__(self, config: TrustConfig, user_id: str) -> None:
        """Bind this in-memory provider to a principal id."""
        self._config = config
        self._user_id = user_id

    def resolve(self) -> PrincipalIdentity:
        """Resolve the bound principal from the in-memory config."""
        record = self._config.principals.get(self._user_id)
        if record is None or not record.enabled:
            raise PrincipalDisabledError(f"principal is disabled or removed: {self._user_id}")
        email = normalize_email(record.email) if record.email_verified and record.email else ""
        groups = tuple(
            name for name, group in self._config.groups.items() if group.enabled and self._user_id in group.members
        )
        return PrincipalIdentity(user_id=record.user_id, email=email, groups=groups, enabled=True)
