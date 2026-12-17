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
from .cache import (
    CacheScope,
    CrossDomainCacheError,
    DeploymentScopedCache,
)
from .control import (
    ActiveDeployment,
    BindingVersionMismatchError,
    ControlConflictError,
    DeploymentRecord,
    GraphBindingRecord,
    LocalControl,
    NamespaceRecord,
    OntologyRecord,
    ReleaseGraphRecord,
    ReleaseRetiredError,
    UnauthorizedOperatorError,
    UnknownBindingError,
    UnknownNamespaceError,
    UnknownOntologyError,
    UnknownReleaseError,
    validate_public_uuid,
    validate_release_name,
    validate_revision_name,
)
from .deploy import (
    DeploymentConflictError,
    DeploymentRefusedError,
    DeploymentResult,
    DeploymentVerificationError,
    ReleaseDeployer,
    VerificationReport,
    resolve_read_endpoint,
)
from .graphs import (
    DEFAULT_GRAPH_BASE,
    OntologyParseError,
    graph_iri_for,
    parse_single_graph,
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
from .jena import (
    CrossDomainGraphError,
    GraphNameMismatchError,
    JenaGraphAdapter,
    JenaTransportError,
    SlotEndpoint,
    SlotSealedError,
    build_jena_adapter,
)
from .terms import (
    ALLOWED_EXTERNAL_NAMESPACES,
    STANDARD_DATATYPES,
    GraphTerms,
    TermIssue,
    TermIssueCode,
    TermKind,
    TermReference,
    TermValidationError,
    collect_terms,
    validate_release_terms,
)

__all__ = [
    "ALLOWED_EXTERNAL_NAMESPACES",
    "CONTROL_DB_NAME",
    "DEFAULT_GRAPH_BASE",
    "FIXTURE_ALT_DOMAIN_KEY",
    "FIXTURE_ALT_NAMESPACE_UUID",
    "FIXTURE_DOMAIN_KEY",
    "FIXTURE_NAMESPACE_UUID",
    "STANDARD_DATATYPES",
    "ActiveDeployment",
    "ArtifactExistsError",
    "BindingVersionMismatchError",
    "CacheScope",
    "ControlConflictError",
    "CrossDomainCacheError",
    "CrossDomainGraphError",
    "DeploymentConflictError",
    "DeploymentRecord",
    "DeploymentRefusedError",
    "DeploymentResult",
    "DeploymentScopedCache",
    "DeploymentVerificationError",
    "GraphBindingRecord",
    "GraphEntry",
    "GraphNameMismatchError",
    "GraphTerms",
    "InitializationResult",
    "JenaGraphAdapter",
    "JenaTransportError",
    "LocalArtifacts",
    "LocalControl",
    "ManifestIncompleteError",
    "ManifestTamperedError",
    "NamespaceRecord",
    "OntologyParseError",
    "OntologyRecord",
    "ReleaseDeployer",
    "ReleaseExistsError",
    "ReleaseGraphRecord",
    "ReleaseRetiredError",
    "SlotEndpoint",
    "SlotSealedError",
    "TermIssue",
    "TermIssueCode",
    "TermKind",
    "TermReference",
    "TermValidationError",
    "UnauthorizedOperatorError",
    "UnknownBindingError",
    "UnknownNamespaceError",
    "UnknownOntologyError",
    "UnknownReleaseError",
    "VerificationReport",
    "build_jena_adapter",
    "collect_terms",
    "control_db_path",
    "graph_iri_for",
    "initialize_fixture_state",
    "initialize_state",
    "parse_single_graph",
    "resolve_read_endpoint",
    "validate_public_uuid",
    "validate_release_name",
    "validate_release_terms",
    "validate_revision_name",
]
