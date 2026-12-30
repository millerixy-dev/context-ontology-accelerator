# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Query credential selection for the paged model read (VS-SDM-07, EP7.3).

The deployment declares one query auth mode — ``bearer`` (the legacy compat
entry whose value still travels in the ``Authorization`` header the context
already carries) or ``api_key`` (an ``X-API-Key`` value the factory resolves
per request from the environment or mounted SDM_API_KEYS_FILE). Both modes reuse
:class:`~sdm_connector.credentials.SdmCredentialResolver` for reference-based
resolution and :class:`~sdm_connector.query_client.SdmQueryClient` for the
outbound read; an API key is never passed through the bearer field and a
bearer deployment never gains an API-key header.

The request-level factory (:class:`QueryClientFactory`) is what the executor
calls once per execution. It refuses instead of guessing: a deployment whose
credential cannot be resolved, and a request whose admission-time bearer and
read-time credential disagree, fail the execution before any page is read and
no alternative identity is tried.
"""

from __future__ import annotations

from typing import Protocol

from sdm_connector.api_client import DEFAULT_TIMEOUT_SECONDS
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.query_client import SdmQueryClient
from sdm_connector.query_executor import SdmExecutionFailed, _brief

BEARER_AUTH_MODE = "bearer"
API_KEY_AUTH_MODE = "api_key"
AUTH_MODES = (BEARER_AUTH_MODE, API_KEY_AUTH_MODE, "service_token")


class QueryCredentialProvider(Protocol):
    """One auth kind resolved per request from the deployment's credential store."""

    @property
    def kind(self) -> str:
        """The auth mode this provider speaks: ``bearer`` or ``api_key``."""
        ...

    def resolve(self) -> str:
        """The outbound credential value for one request.

        Raises:
            CredentialResolutionError: the reference resolves to nothing; the
                caller refuses the read instead of sending an empty header.
        """
        ...


class BearerQueryCredentialProvider:
    """The legacy compat entry: an ``Authorization`` bearer resolved per request."""

    kind = BEARER_AUTH_MODE

    def __init__(self, *, resolver: SdmCredentialResolver, ref: str) -> None:
        """Bind the resolver and the registry's query credential reference."""
        self._resolver = resolver
        self._ref = ref

    def resolve(self) -> str:
        """The full ``Authorization`` header value for the query credential ref."""
        return self._resolver.bearer_for(self._ref)


class ApiKeyQueryCredentialProvider:
    """An ``X-API-Key`` value resolved per request; never carried as a bearer."""

    kind = API_KEY_AUTH_MODE

    def __init__(self, *, resolver: SdmCredentialResolver, ref: str) -> None:
        """Bind the resolver and the registry's query credential reference."""
        self._resolver = resolver
        self._ref = ref

    def resolve(self) -> str:
        """The raw API key value for the query credential ref."""
        return self._resolver.api_key_for(self._ref)


def select_query_credential_provider(
    auth_mode: str, *, resolver: SdmCredentialResolver, ref: str, endpoint: str = ""
) -> QueryCredentialProvider:
    """The provider ``auth_mode`` names, over the deployment's resolver.

    Raises:
        ValueError: the mode is not one of the declared auth modes. The serve
            configuration validates the mode first; this guards the assembly.
    """
    if auth_mode == "service_token":
        from .service_token import ServiceTokenProvider

        if not endpoint:
            raise ValueError("service_token requires the trusted SDM endpoint")
        return ServiceTokenProvider(endpoint, resolver, ref)
    if auth_mode == BEARER_AUTH_MODE:
        return BearerQueryCredentialProvider(resolver=resolver, ref=ref)
    if auth_mode == API_KEY_AUTH_MODE:
        return ApiKeyQueryCredentialProvider(resolver=resolver, ref=ref)
    raise ValueError(f"unknown query auth mode {auth_mode!r}; expected one of {', '.join(AUTH_MODES)}")


class QueryClientFactory:
    """The request-level page-reader factory the executor calls once per execution.

    Exactly one credential kind travels per request: the provider's resolution
    becomes the only auth header the client carries. In bearer mode the
    admission-time bearer in the context must equal the read-time resolution —
    a deployment whose credential changed between admission and read refuses
    instead of sending either value. In API-key mode the context carries no
    bearer at all, so an API key can never leak into the ``Authorization``
    header.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        provider: QueryCredentialProvider,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Bind the connector's endpoint URL and the selected credential provider."""
        self._endpoint = endpoint.rstrip("/")
        self._provider = provider
        self._timeout = timeout

    def __call__(self, context_bearer: str) -> SdmQueryClient:
        """Build one client carrying the resolved query credential.

        Raises:
            SdmExecutionFailed: the credential cannot be resolved
                (``query-credential-unavailable``) or the request's context
                and the deployment's credential disagree
                (``query-credential-conflict``). No page is read and no
                alternative identity is tried.
        """
        try:
            credential = self._provider.resolve()
        except CredentialResolutionError as error:
            raise SdmExecutionFailed(
                "query-credential-unavailable",
                f"the query credential could not be resolved: {_brief(error)}",
            ) from None
        if self._provider.kind == API_KEY_AUTH_MODE:
            if context_bearer:
                raise SdmExecutionFailed(
                    "query-credential-conflict",
                    "the request carries a query bearer but this deployment resolves API keys; one auth kind only",
                )
            return SdmQueryClient(self._endpoint, api_key=credential, timeout=self._timeout)
        if context_bearer != credential:
            raise SdmExecutionFailed(
                "query-credential-conflict",
                "the request's query bearer and the deployment's query credential disagree; refusing to send either",
            )
        return SdmQueryClient(self._endpoint, bearer=credential, timeout=self._timeout)
