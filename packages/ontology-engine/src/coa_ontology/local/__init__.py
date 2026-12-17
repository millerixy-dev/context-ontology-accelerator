# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local ontology lifecycle components for the VS01 slice (OSS entry).

The local path replaces the native S3 / DynamoDB / Neptune plumbing with a
host-side state directory (immutable revision snapshots and release
manifests) plus a SQLite control library. Selection of the concrete
implementation stays with the caller: nothing here changes native factory
behavior or public contracts.
"""

from .artifacts import (
    ArtifactExistsError,
    GraphEntry,
    LocalArtifacts,
    ManifestIncompleteError,
    ManifestTamperedError,
    ReleaseExistsError,
)
from .control import (
    ActiveDeployment,
    ControlConflictError,
    LocalControl,
    NamespaceRecord,
    OntologyRecord,
    UnauthorizedOperatorError,
    UnknownNamespaceError,
    validate_public_uuid,
    validate_release_name,
)
from .initialize import (
    CONTROL_DB_NAME,
    FIXTURE_ALT_DOMAIN_KEY,
    FIXTURE_ALT_NAMESPACE_UUID,
    FIXTURE_DOMAIN_KEY,
    FIXTURE_NAMESPACE_UUID,
    InitializationResult,
    control_db_path,
    initialize_fixture_state,
    initialize_state,
)

__all__ = [
    "CONTROL_DB_NAME",
    "FIXTURE_ALT_DOMAIN_KEY",
    "FIXTURE_ALT_NAMESPACE_UUID",
    "FIXTURE_DOMAIN_KEY",
    "FIXTURE_NAMESPACE_UUID",
    "ActiveDeployment",
    "ArtifactExistsError",
    "ControlConflictError",
    "GraphEntry",
    "InitializationResult",
    "LocalArtifacts",
    "LocalControl",
    "ManifestIncompleteError",
    "ManifestTamperedError",
    "NamespaceRecord",
    "OntologyRecord",
    "ReleaseExistsError",
    "UnauthorizedOperatorError",
    "UnknownNamespaceError",
    "control_db_path",
    "initialize_fixture_state",
    "initialize_state",
    "validate_public_uuid",
    "validate_release_name",
]
