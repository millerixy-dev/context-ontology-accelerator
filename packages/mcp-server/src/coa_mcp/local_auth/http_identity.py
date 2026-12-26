# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Assemble a local HTTP identity provider for MCP or Serve at startup."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .cli import _binding_dao
from .endpoint import from_process_env
from .fixed_accounts import TEST_CLIENT_ID, FixedAccounts
from .oidc_binding import BindingStore
from .oidc_config import load_trusted_config
from .oidc_identity import OidcIdentityProvider
from .oidc_token import LocalAccessTokenValidator


def build_http_identity(
    *,
    oidc_config: Path | None,
    trust_config: Path | None,
    test_accounts: Path | None,
    allowed_clients: frozenset[str],
    check_oidc_clients: bool = False,
    binding_dao_factory: Callable[[], Any] | None = None,
) -> tuple[
    LocalAccessTokenValidator | FixedAccounts,
    Callable[[], OidcIdentityProvider | FixedAccounts],
]:
    """Select exactly one credential source before either local server listens.

    ``binding_dao_factory`` lets an assembly that must not rewrite process env
    bind the binding-table DAO to its own explicitly configured endpoint; the
    default reads the installed endpoint environment as before.
    """
    if test_accounts is not None:
        if oidc_config is not None or trust_config is not None:
            raise ValueError("--test-accounts is mutually exclusive with --oidc-config and --trust-config")
        if allowed_clients != {TEST_CLIENT_ID}:
            raise ValueError("--test-accounts requires the default local client")
        fixed = FixedAccounts(test_accounts)
        return fixed, lambda: fixed

    if oidc_config is None or trust_config is None:
        raise ValueError("--oidc-config and --trust-config are required without --test-accounts")
    if not trust_config.is_file():
        raise ValueError(f"trust config file does not exist: {trust_config}")
    trusted = load_trusted_config(oidc_config)
    unknown_clients = allowed_clients - trusted.client_ids()
    if check_oidc_clients and unknown_clients:
        raise ValueError(f"MCP clients not registered in the trusted OIDC config: {sorted(unknown_clients)}")

    binding_dao = binding_dao_factory if binding_dao_factory is not None else (lambda: _binding_dao(from_process_env()))

    def identity_provider_factory() -> OidcIdentityProvider:
        return OidcIdentityProvider(
            binding_store_factory=lambda: BindingStore(binding_dao()),
            identity_config_path=trust_config,
        )

    return LocalAccessTokenValidator(trusted), identity_provider_factory
