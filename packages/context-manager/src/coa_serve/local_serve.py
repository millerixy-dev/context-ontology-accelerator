# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local assembly of the verified model and the minimal query rules.

The native serve entry builds its dependencies for a cloud deployment; a local
deployment assembles the same contracts from an operator-written configuration
file instead (design.md §A2). This module is the assembly seam, not a second
implementation: it constructs the existing :class:`ModelReader` and
:class:`TrustedQueryAuthorizationProvider` from validated config and returns
them to the caller — no native entry point, processor or default route learns
about local mode.

Everything here fails closed. A configuration file that cannot be parsed, a
rule file that does not validate, or a graph target without its password
environment all disable the query path at assembly time rather than at query
time. Passwords never appear in config: targets name a password *environment
variable*, and the credential lookup stays with the executor.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from coa_model_runtime import load_registry
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel

from .tier2.cypher.authorization import TrustedQueryAuthorizationProvider, load_grants
from .tier2.cypher.model_reader import ModelReader


class LocalAssemblyError(Exception):
    """The local query assembly is misconfigured and must not start.

    Carries the config field that failed so the operator can fix the file;
    the message never contains file *contents*.
    """

    def __init__(self, field: str, reason: str):
        """Record which trusted input failed and why."""
        self.field = field
        super().__init__(f"{field}: {reason}")


class LocalQueryConfigModel(BaseModel):
    """The validated shape of the operator's local query configuration file."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    state_dir: Path
    query_sources: dict[str, str]
    registry_path: Path
    grants_path: Path


@dataclass(frozen=True)
class LocalQueryConfig:
    """One assembled local query configuration: paths and the domain-to-source map."""

    state_dir: Path
    query_sources: dict[str, str]
    registry_path: Path
    grants_path: Path


def load_local_query_config(path: Path) -> LocalQueryConfig:
    """Read and validate the operator's local query configuration file.

    Raises:
        LocalAssemblyError: The file is missing, unparsable or carries fields
            outside the contract — the query path stays off rather than half-on.
    """
    try:
        payload = json.loads(Path(path).read_bytes())
    except OSError as error:
        raise LocalAssemblyError("config", f"unreadable:{type(error).__name__}") from None
    except ValueError as error:
        raise LocalAssemblyError("config", f"unparsable:{type(error).__name__}") from None
    try:
        model = LocalQueryConfigModel.model_validate(payload)
    except ValidationError as error:
        raise LocalAssemblyError("config", f"invalid:{error.errors()[0]['loc'][0]}") from None
    if not model.state_dir.is_dir():
        raise LocalAssemblyError("stateDir", "not_a_directory")
    return LocalQueryConfig(
        state_dir=model.state_dir,
        query_sources=dict(model.query_sources),
        registry_path=model.registry_path,
        grants_path=model.grants_path,
    )


def build_model_reader(config: LocalQueryConfig, *, probe_transport: httpx.BaseTransport | None = None) -> ModelReader:
    """Assemble the existing ModelReader from the local configuration.

    The graph registry is the operator-approved target list (no credentials);
    the declaration probe transport is injectable so local tests never leave
    the process while production uses the real endpoint.

    Raises:
        LocalAssemblyError: The registry file is missing or does not validate.
    """
    try:
        registry = load_registry(config.registry_path)
    except FileNotFoundError:
        raise LocalAssemblyError("registryPath", "missing") from None
    except (ValidationError, OSError) as error:
        raise LocalAssemblyError("registryPath", f"invalid:{type(error).__name__}") from None
    return ModelReader(
        state_dir=config.state_dir,
        query_sources=config.query_sources,
        registry=registry,
        probe_transport=probe_transport,
    )


def build_query_authorization(
    config: LocalQueryConfig,
    *,
    clock: Any | None = None,
) -> TrustedQueryAuthorizationProvider:
    """Assemble the deployment authorization over a versioned rule file.

    The rules callable re-reads and re-validates the file on every check, so a
    deployed revision bump takes effect without a restart and a file that
    becomes unreadable closes the path instead of serving stale rules.

    Raises:
        LocalAssemblyError: The rule file is missing at assembly time.
    """
    grants_path = config.grants_path
    if not grants_path.is_file():
        raise LocalAssemblyError("grantsPath", "missing")
    # The file is validated once here so a malformed rule list stops startup;
    # the provider then re-reads per check for version updates, and a file
    # that becomes unreadable later closes the path at query time.
    try:
        load_grants(grants_path)
    except ValueError as error:
        raise LocalAssemblyError("grantsPath", f"invalid:{type(error).__name__}") from None
    return TrustedQueryAuthorizationProvider(rules=lambda: load_grants(grants_path), clock=clock)
