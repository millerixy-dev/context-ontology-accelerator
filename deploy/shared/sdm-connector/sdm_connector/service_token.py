# SPDX-License-Identifier: Apache-2.0
"""Short-lived Studio tokens, renewed using a deployment service key."""

import threading
import time

from .api_client import SdmApiError, SdmContractError, post_sdm_json
from .credentials import CredentialResolutionError, SdmCredentialResolver


class ServiceTokenProvider:
    """Cache per origin and key reference. Refresh before expiry and after rotation."""

    kind = "bearer"

    def __init__(self, endpoint: str, resolver: SdmCredentialResolver, ref: str) -> None:
        """Bind a trusted origin and credential reference."""
        self._endpoint, self._resolver, self._ref = endpoint, resolver, ref
        self._lock = threading.Lock()
        self._key, self._token, self._deadline = "", "", 0.0

    def resolve(self) -> str:
        """Exchange on demand. Token and keys never enter exception messages."""
        with self._lock:
            key = self._resolver.api_key_for(self._ref)
            now = time.monotonic()
            if key == self._key and now < self._deadline:
                return self._token
            self._key, self._token, self._deadline = "", "", 0.0
            try:
                result = post_sdm_json(
                    self._endpoint,
                    "/v1/auth/token",
                    "token-exchange",
                    headers={},
                    timeout=30.0,
                    body={"accessKey": key},
                )
            except (SdmApiError, SdmContractError):
                raise CredentialResolutionError("SDM service token exchange failed") from None
            data = result.get("data") if isinstance(result, dict) and result.get("code") == 200 else None
            if not isinstance(data, dict):
                raise CredentialResolutionError("SDM service token envelope invalid")
            token, ttl = data.get("token"), data.get("expires_in")
            if (
                not isinstance(token, str)
                or not token
                or any(c.isspace() for c in token)
                or data.get("token_type") != "Bearer"
                or type(ttl) is not int
                or not 1 <= ttl <= 7200
            ):
                raise CredentialResolutionError("SDM service token expiry or type invalid")
            self._key, self._token = key, "Bearer " + token
            self._deadline = now + max(0, ttl - min(60, ttl / 10))
            return self._token
