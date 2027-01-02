# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local access-token validation with strict key rotation and claim checks.

The validator reuses the native ``TokenAuthorizer.verify_claims`` signature
path (RS256, issuer match) but tightens two behaviors the native cache allows:

- the native cache may serve an expired key set while the IdP is unreachable;
  the local adapter never does — a needed refresh that fails is a dependency
  fault, while an unexpired hit keeps working through an outage;
- the native decode keeps a 30 second leeway; the local adapter re-checks
  ``exp``/``nbf`` with zero tolerance on the verified claims.

Unverified claims are used at most to select an already registered issuer
entry; signature verification pins every other decision. Failures split into
401-class ``LocalOidcError`` (authentication) and 503-class
``LocalOidcDependencyError`` (key source unreachable with no usable key).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt
import requests
from coa_common.auth.oidc_authorizer import OIDCTokenAuthorizer
from jwt.exceptions import PyJWTError

from .oidc_config import IssuerConfig, TrustedOidcConfig

NAMESPACE_ALIASES = ("namespaces", "custom:namespaces", "scl_namespaces")
DEFAULT_KEY_TTL_S = 300.0
DEFAULT_REFRESH_MIN_INTERVAL_S = 1.0
DEFAULT_HTTP_TIMEOUT_S = 3.0


class LocalOidcError(Exception):
    """401-class authentication failure; the request never reaches authorization."""


class LocalOidcDependencyError(Exception):
    """503-class dependency failure; no fallback path is allowed."""


class JwksUnavailableError(LocalOidcDependencyError):
    """The configured key source is unreachable and no unexpired key matches."""


def _keys_from_document(document: Any) -> dict[str, Any]:
    """Index a JWKS document by kid, skipping malformed entries."""
    keys_raw = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys_raw, list):
        raise JwksUnavailableError("jwks_document_invalid")
    keys: dict[str, Any] = {}
    for item in keys_raw:
        if not isinstance(item, dict) or not isinstance(item.get("kid"), str):
            continue
        try:
            keys[item["kid"]] = jwt.api_jwk.PyJWK.from_json(json.dumps(item)).key
        except (ValueError, TypeError, jwt.exceptions.PyJWTError):
            continue
    return keys


@dataclass(frozen=True)
class VerifiedAccessToken:
    """The verified access-token claims the local API relies on."""

    issuer: str
    subject: str
    client_id: str
    audience: str
    expires_at: int
    namespaces: tuple[str, ...] | None


def _numeric_date(claims: dict[str, Any], name: str, *, required: bool) -> float | None:
    """Read one NumericDate claim; bool is not an acceptable number."""
    value = claims.get(name)
    if value is None:
        if required:
            raise LocalOidcError(f"missing_{name}")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LocalOidcError(f"invalid_{name}")
    return float(value)


class CachedJwksAuthorizer(OIDCTokenAuthorizer):
    """Native signature path with a strict, issuer-isolated key cache.

    Overrides only the public-key selection hook; signature verification and
    claim decoding stay in the native library. Contract tests pin the hook
    name and behavior so a native upgrade that removes it blocks the local
    path instead of silently changing semantics.
    """

    def __init__(
        self,
        *,
        entry: IssuerConfig,
        ttl_s: float = DEFAULT_KEY_TTL_S,
        refresh_min_interval_s: float = DEFAULT_REFRESH_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.time,
        http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    ) -> None:
        """Configure one authorizer per trusted issuer entry."""
        super().__init__(
            issuer=entry.issuer,
            audience=entry.audience,
            jwks_uri=entry.jwks_uri,
            require_id_token=False,
        )
        self._entry = entry
        self._ttl_s = ttl_s
        self._refresh_min_interval_s = refresh_min_interval_s
        self._clock = clock
        self._http_timeout_s = http_timeout_s
        self._keys: dict[str, Any] = {}
        self._fetched_at: float | None = None
        self._last_refresh_attempt: float | None = None
        self._refresh_lock = threading.Lock()

    @property
    def entry(self) -> IssuerConfig:
        """The trusted issuer entry this authorizer validates against."""
        return self._entry

    def usable_key_count(self) -> int:
        """Number of cached keys inside their TTL window (for diagnostics)."""
        if self._fetched_at is None or self._clock() - self._fetched_at >= self._ttl_s:
            return 0
        return len(self._keys)

    def _get_public_key(self, kid: str) -> Any:
        """Strict key selection: unexpired hits never touch the network.

        A miss inside a valid cache triggers a rate-limited refresh whose
        failure is still a 401 (the cache itself is trustworthy); an expired
        or empty cache that fails to refresh is a 503 dependency fault, and
        the rate limiter keeps failing requests from hammering the key
        source. A successful refresh replaces the whole set and never leaves
        the old lifetime in place.
        """
        with self._refresh_lock:
            now = self._clock()
            age = None if self._fetched_at is None else now - self._fetched_at
            if kid in self._keys and age is not None and age < self._ttl_s:
                return self._keys[kid]
            cache_valid = age is not None and age < self._ttl_s
            if (
                self._last_refresh_attempt is not None
                and now - self._last_refresh_attempt < self._refresh_min_interval_s
            ):
                if cache_valid:
                    raise LocalOidcError(f"key_id_unknown:{kid}")
                raise JwksUnavailableError("jwks_refresh_rate_limited")
            self._last_refresh_attempt = now
            keys = self._fetch_local_keys()
            self._keys = keys
            self._fetched_at = now
            if kid not in keys:
                raise LocalOidcError(f"key_id_unknown:{kid}")
            return keys[kid]

    def _fetch_local_keys(self) -> dict[str, Any]:
        """Fetch the JWKS from the configured address and index it by kid.

        The address is operator-configured, so the fetch never follows a
        redirect and verifies the certificate chain against the entry's
        explicit trust anchor when one is configured.
        """
        try:
            resp = requests.get(
                self._entry.jwks_uri,
                timeout=self._http_timeout_s,
                verify=self._entry.ca_bundle if self._entry.ca_bundle else True,
                allow_redirects=False,
            )
            if resp.is_redirect or resp.is_permanent_redirect:
                raise JwksUnavailableError("jwks_redirect_rejected")
            resp.raise_for_status()
            document = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise JwksUnavailableError(f"jwks_fetch_failed:{exc}") from exc
        return _keys_from_document(document)


class LocalAccessTokenValidator:
    """Validate one Bearer access token against the trusted issuer list."""

    def __init__(
        self,
        trusted: TrustedOidcConfig,
        *,
        ttl_s: float = DEFAULT_KEY_TTL_S,
        refresh_min_interval_s: float = DEFAULT_REFRESH_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.time,
        http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    ) -> None:
        """Build one authorizer per trusted issuer; requests share only the cache."""
        self._trusted = trusted
        self._clock = clock
        self._authorizers: dict[str, CachedJwksAuthorizer] = {
            entry.issuer.rstrip("/"): CachedJwksAuthorizer(
                entry=entry,
                ttl_s=ttl_s,
                refresh_min_interval_s=refresh_min_interval_s,
                clock=clock,
                http_timeout_s=http_timeout_s,
            )
            for entry in trusted.issuers
        }

    def authorizer_for(self, issuer: str) -> CachedJwksAuthorizer | None:
        """Return the authorizer of an exactly matching trusted issuer."""
        return self._authorizers.get(issuer.rstrip("/"))

    def validate(
        self,
        authorization_header: str | None,
        *,
        allowed_clients: frozenset[str] | None = None,
    ) -> VerifiedAccessToken:
        """Verify one Bearer header and return the claims the API may rely on.

        ``allowed_clients`` narrows the entry's configured client list for the
        calling route; the route supplies it, never the request. Every
        failure raises before any binding, authorization or business read.
        """
        token = self._extract_bearer(authorization_header)
        entry = self._select_entry(token)
        authorizer = self._authorizers[entry.issuer.rstrip("/")]
        try:
            claims = authorizer.verify_claims("Bearer " + token)
        except LocalOidcError:
            raise
        except JwksUnavailableError:
            raise
        except (ValueError, PyJWTError) as exc:
            raise LocalOidcError(f"signature_or_claims_rejected:{exc}") from exc
        return self._strict_check(claims, entry, allowed_clients)

    def _extract_bearer(self, header: str | None) -> str:
        """Accept exactly one well-formed ``Bearer <token>`` credential."""
        if not header or not isinstance(header, str):
            raise LocalOidcError("missing_bearer")
        if not header.startswith("Bearer "):
            raise LocalOidcError("malformed_bearer")
        token = header[len("Bearer ") :]
        if not token:
            raise LocalOidcError("missing_bearer")
        if token.split() != [token]:
            raise LocalOidcError("malformed_bearer")
        return token

    def _select_entry(self, token: str) -> IssuerConfig:
        """Use the unverified ``iss`` only to pick a registered issuer entry."""
        try:
            unverified = jwt.decode(
                token,
                options={"verify_signature": False},
                algorithms=["RS256"],
            )
        except (PyJWTError, ValueError) as exc:
            raise LocalOidcError(f"malformed_token:{exc}") from exc
        issuer = unverified.get("iss")
        if not isinstance(issuer, str):
            raise LocalOidcError("missing_iss")
        entry = self._trusted.issuer_config(issuer.rstrip("/")) or self._trusted.issuer_config(issuer)
        if entry is None:
            raise LocalOidcError("untrusted_issuer")
        return entry

    def _strict_check(
        self,
        claims: dict[str, Any],
        entry: IssuerConfig,
        allowed_clients: frozenset[str] | None,
    ) -> VerifiedAccessToken:
        """Zero-tolerance claim checks on top of the verified signature."""
        issuer = claims.get("iss")
        if not isinstance(issuer, str) or issuer.rstrip("/") != entry.issuer.rstrip("/"):
            raise LocalOidcError("issuer_mismatch")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise LocalOidcError("missing_sub")

        now = self._clock()
        exp = _numeric_date(claims, "exp", required=True)
        assert exp is not None
        if not now < exp:
            raise LocalOidcError("token_expired")
        nbf = _numeric_date(claims, "nbf", required=False)
        if nbf is not None and not nbf <= now:
            raise LocalOidcError("token_not_yet_valid")

        audience = claims.get("aud")
        if isinstance(audience, str):
            audiences = {audience}
        elif isinstance(audience, list) and audience and all(isinstance(a, str) and a for a in audience):
            audiences = set(audience)
        else:
            raise LocalOidcError("invalid_aud")
        if entry.audience not in audiences:
            raise LocalOidcError("audience_mismatch")

        client_id = claims.get("azp")
        permitted = allowed_clients if allowed_clients is not None else frozenset(entry.clients)
        if not isinstance(client_id, str) or not client_id or client_id not in permitted:
            raise LocalOidcError("client_mismatch")

        if claims.get(entry.token_use_claim) != entry.token_use_value:
            raise LocalOidcError("token_use_mismatch")
        native_use = claims.get("token_use")
        if native_use is not None and native_use != "access":
            raise LocalOidcError("token_use_mismatch")

        return VerifiedAccessToken(
            issuer=issuer.rstrip("/"),
            subject=subject,
            client_id=client_id,
            audience=entry.audience,
            expires_at=int(exp),
            namespaces=self._namespace_restriction(claims),
        )

    def _namespace_restriction(self, claims: dict[str, Any]) -> tuple[str, ...] | None:
        """Resolve the namespace restriction; conflicting or invalid claims are 401."""
        present: dict[str, set[str]] = {}
        for alias in NAMESPACE_ALIASES:
            value = claims.get(alias)
            if value is None:
                continue
            if not isinstance(value, list) or any(not isinstance(member, str) for member in value):
                raise LocalOidcError(f"invalid_namespace_claim:{alias}")
            for member in value:
                try:
                    if uuid.UUID(member).version != 4:
                        raise ValueError("not uuid v4")
                except (ValueError, AttributeError) as exc:
                    raise LocalOidcError(f"invalid_namespace_claim:{alias}") from exc
            present[alias] = set(value)
        if not present:
            return None
        sets = list(present.values())
        first = sets[0]
        if any(other != first for other in sets[1:]):
            raise LocalOidcError("namespace_claim_conflict")
        if not first:
            return None
        return tuple(sorted(first))
