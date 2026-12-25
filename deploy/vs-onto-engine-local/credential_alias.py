# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Self-hosted JDBC credential reference completion for ``vs-jdbc-credential-alias``.

The native console form and Smithy contract require ``credentialSecretArn`` to
look like a Secrets Manager ARN. In the self-hosted assembly that string is only
the identifier of an entry in ``jdbc-credentials.json`` (served by
``secrets_endpoint.py`` over the AWS JSON wire protocol). When ``CREDENTIAL_ALIAS``
is enabled, ``SourceRoutes`` uses this adapter to let the user leave the field
blank or type the short secret name:

    expand_request(body, namespace_id) -> full ARN for the native handler
    collapse_response(body)            -> short name for the console display

The native sources handler, binding check, scan worker and credentials file
format are unchanged. Credential values never leave ``load_credential_file``
and never appear in error messages or logs.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from secrets_endpoint import load_credential_file

NAMESPACE_TAG_KEY = "coa:namespace"
SECRET_ARN_RE = re.compile(r"^arn:(aws|aws-us-gov):secretsmanager:[a-z0-9-]+:\d{12}:secret:.+$")


class CredentialAliasError(ValueError):
    """A 400-shaped refusal whose message contains only the reference identifier."""


def _short_name(arn: str) -> str:
    """Secret name after ``:secret:`` — matches ``secrets_endpoint._name_from_arn``."""
    marker = ":secret:"
    return arn.split(marker, 1)[1] if marker in arn else arn


class CredentialAliasResolver:
    """Resolve blank or short credential references against the local file."""

    def __init__(self, entries: list[dict[str, Any]]):
        """Index entries by ARN, short name, and bound namespace in file order."""
        self._entries = entries
        self._by_arn: dict[str, dict[str, Any]] = {}
        self._by_name: dict[str, dict[str, Any]] = {}
        self._by_namespace: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            arn = entry["arn"]
            name = _short_name(arn)
            self._by_arn[arn] = entry
            self._by_name[name] = entry
            namespace = (entry.get("tags") or {}).get(NAMESPACE_TAG_KEY)
            if namespace:
                self._by_namespace.setdefault(namespace, []).append(entry)

    @classmethod
    def from_env(cls) -> CredentialAliasResolver | None:
        """Build a resolver when ``CREDENTIAL_ALIAS`` is on, else return ``None``."""
        if os.getenv("CREDENTIAL_ALIAS", "").lower() not in {"1", "true", "yes"}:
            return None
        path = os.getenv("JDBC_CREDENTIALS_FILE")
        if not path:
            raise SystemExit("credential_alias: CREDENTIAL_ALIAS requires JDBC_CREDENTIALS_FILE")
        return cls(load_credential_file(path))

    def default_for(self, namespace_id: str) -> str:
        """Return the first credential ARN bound to ``namespace_id``."""
        entries = self._by_namespace.get(namespace_id, [])
        if not entries:
            raise CredentialAliasError("No default credential bound to this namespace.")
        return entries[0]["arn"]

    def resolve(self, value: str | None, namespace_id: str) -> str:
        """Return the full ARN for a blank, short, or already-full reference."""
        text = "" if value is None else str(value).strip()
        if not text:
            return self.default_for(namespace_id)
        if SECRET_ARN_RE.match(text):
            return text
        entry = self._by_name.get(text)
        if entry is None:
            raise CredentialAliasError(f"Unknown credential reference: {text}")
        return entry["arn"]

    def collapse(self, value: str) -> str:
        """Return the short name of a known ARN, or the value unchanged."""
        return _short_name(value) if value in self._by_arn else value

    def expand_request(self, body: str, namespace_id: str) -> str:
        """Complete ``databaseSource.jdbcConfiguration.credentialSecretArn`` on create."""
        if not body:
            return body
        try:
            payload = json.loads(body)
        except (TypeError, ValueError):
            return body
        if not isinstance(payload, dict):
            return body
        database_source = payload.get("databaseSource")
        config = database_source.get("jdbcConfiguration") if isinstance(database_source, dict) else None
        if not isinstance(config, dict):
            return body
        original = config.get("credentialSecretArn")
        resolved = self.resolve(original, namespace_id)
        if resolved == original:
            return body
        config["credentialSecretArn"] = resolved
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def collapse_response(self, body: bytes) -> bytes:
        """Replace a known ARN in ``databaseDetails.jdbcConfiguration`` with its short name."""
        try:
            payload = json.loads(body)
        except (TypeError, ValueError):
            return body
        if not isinstance(payload, dict):
            return body
        details = payload.get("databaseDetails")
        config = details.get("jdbcConfiguration") if isinstance(details, dict) else None
        if not isinstance(config, dict):
            return body
        arn = config.get("credentialSecretArn")
        if not isinstance(arn, str):
            return body
        short = self.collapse(arn)
        if short == arn:
            return body
        config["credentialSecretArn"] = short
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
