# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Trusted connector registry for the self-hosted SDM assembly (VS-SDM-01, EP1).

The native ``CUSTOM_CONNECTOR`` create flow validates a caller-supplied Lambda
ARN against the function's own ``<prefix>:namespace`` tag. In this assembly no
customer Lambda exists: the ARN is a logical identifier that must resolve to a
deployment-side trust decision — which SDM service this connector talks to, for
which namespaces, against which database, within which model scope. That
decision belongs to the deployer, never to the API request, so this module is
the single place the request-side checks read it from.

The registry file (``SDM_CONNECTOR_REGISTRY``, JSON) is written by the deployer
and carries credential *references* only (secret identifiers, never values):

    {"connectors": {"sdm-gz": {
        "type": "sdm",
        "arn": "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz",
        "endpoint": "https://sdm.example.cn",
        "database": "sdm_gz",
        "namespaces": ["<namespace-uuid>"],
        "metadataCredentialRef": "sdm-metadata",
        "queryCredentialRef": "sdm-query",
        "models": ["S00017H"],
        "tables": ["item_material_requirement"]}}}

``models`` scopes the connector for the later slices (02 discovery, 04/05
execution); ``tables``, when declared, is the 01-side check that a request's
``tableFilter`` stays inside the connector's declared table scope. Neither is
authorization by itself — the binding here is what authorizes, and the scan
and serve slices re-check it against the stored source record.

VS-ONTOLOGY-013 adds the explicit ``discoveryMode`` choice. The default
``static`` keeps everything above: ``database`` is the pre-registered database
name a request must equal and ``models`` is the whitelist. A ``domain``
binding flips discovery to the SDM business-domain mode: the user hand-fills
the domain's stable id (``domain_code``) as the request's database name, the
deployer pre-registers NO database/models/tables/code mapping, the guard
validates the domain against the SDM API at create time, and every scan
re-checks it. The modes are mutually exclusive by construction — a dynamic
binding never falls back to a whitelist, and a static one never enumerates a
domain.

Downstream slices read the same binding: 02 resolves the metadata credential
ref, 04/05 the query credential ref. A binding without a query ref can be
discovered but never activated for query.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from coa_sources.database.connector_binding import unqualified_function_arn
from coa_sources.database.connectors.filters import split_glob_list

logger = logging.getLogger("sdm_connector.registry")

_FUNCTION_ARN_RE = re.compile(
    r"^arn:aws:lambda:(?P<region>[a-z]{2}(?:-[a-z0-9]+)*-\d):(?P<account>\d{12}):function:(?P<name>[A-Za-z0-9._-]+)$"
)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
# The documented business-domain id shape (module 04: the ``dom_domain`` slug).
_DOMAIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
_DISCOVERY_MODES = ("static", "domain")


class RegistryConfigError(RuntimeError):
    """The trusted registry file is missing, unreadable or malformed.

    Startup refuses rather than guessing: a deployment whose trust decisions
    cannot be read must not fall back to trusting whatever a request carries.
    """


class RegistryRefusal(Exception):
    """A request failed the trusted-binding check.

    ``reason`` is a stable machine-readable code for logs and tests; ``message``
    is caller-facing prose safe to return unredacted — it names the binding
    fact that failed, never an ARN account, a credential value or the SDM
    endpoint.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Carry the stable machine reason and the caller-safe message."""
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class ConnectorBinding:
    """One trusted connector and everything later slices resolve from it."""

    name: str
    arn: str
    region: str
    endpoint: str
    database: str
    namespaces: tuple[str, ...]
    metadata_credential_ref: str
    query_credential_ref: str
    models: tuple[str, ...]
    tables: tuple[str, ...]
    discovery_mode: str = "static"
    discover_metrics: bool = False
    published_model_codes: tuple[tuple[str, str], ...] = ()

    def filter_in_scope(self, table_filter: str) -> bool:
        """Whether every top-level ``tableFilter`` glob names a declared table.

        ``tables`` empty means the deployer declared no table scope, so nothing
        is filtered here — the model allow-list still binds discovery (02).
        """
        if not self.tables:
            return True
        globs = split_glob_list(table_filter or "")
        if not globs:
            return True
        return all(any(fnmatch.fnmatchcase(table, glob) for table in self.tables) for glob in globs)


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryConfigError(f"connector '{label}' must be a non-empty string")
    return value.strip()


def _require_arn(value: object, name: str, region: str) -> tuple[str, str]:
    arn = _require_str(value, f"{name}.arn")
    match = _FUNCTION_ARN_RE.fullmatch(arn)
    if not match:
        raise RegistryConfigError(
            f"connector '{name}' arn is not a full Lambda function ARN "
            "(arn:aws:lambda:<region>:<account>:function:<name>)"
        )
    if match.group("region") != region:
        raise RegistryConfigError(
            f"connector '{name}' arn region {match.group('region')!r} does not match the assembly region {region!r}"
        )
    return unqualified_function_arn(arn), match.group("name")


def _require_uuids(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise RegistryConfigError(f"connector '{name}' namespaces must be a non-empty list of namespace UUIDs")
    for entry in value:
        if not isinstance(entry, str) or not _UUID_RE.fullmatch(entry):
            raise RegistryConfigError(
                f"connector '{name}' namespaces entry {entry!r} is not a canonical namespace UUID"
            )
    return tuple(value)


def _require_strings(value: object, name: str, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(entry, str) or not entry.strip() for entry in value):
        raise RegistryConfigError(f"connector '{name}' {label} must be a list of non-empty strings when present")
    return tuple(entry.strip() for entry in value)


class ConnectorRegistry:
    """The deployment's trusted connector bindings, loaded once at startup."""

    def __init__(self, bindings: list[ConnectorBinding]) -> None:
        """Index the bindings by unqualified ARN, refusing duplicates."""
        self._by_arn: dict[str, ConnectorBinding] = {}
        for binding in bindings:
            if binding.arn in self._by_arn:
                raise RegistryConfigError(
                    f"connector '{binding.name}' arn duplicates connector '{self._by_arn[binding.arn].name}'"
                )
            self._by_arn[binding.arn] = binding
        self._bindings = tuple(bindings)

    @classmethod
    def from_path(cls, path: str | os.PathLike[str], *, region: str | None = None) -> ConnectorRegistry:
        """Load and fully validate the registry file; raise on any defect.

        The region every connector ARN carries must equal the assembly region:
        the native create flow already refuses cross-region connector ARNs, so
        a registry entry pointing elsewhere could never be used and would only
        blur which region the SDM endpoint serves.
        """
        region = region or os.environ.get("AWS_REGION", "")
        if not region:
            raise RegistryConfigError("AWS_REGION is not set; cannot validate connector regions")
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RegistryConfigError(f"trusted registry file not found: {path}") from exc
        except (json.JSONDecodeError, OSError) as exc:
            raise RegistryConfigError(f"trusted registry file {path} is unreadable: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("connectors"), dict) or not raw["connectors"]:
            raise RegistryConfigError(f"trusted registry file {path} must hold a non-empty 'connectors' object")
        bindings: list[ConnectorBinding] = []
        for name, entry in raw["connectors"].items():
            if not isinstance(entry, dict):
                raise RegistryConfigError(f"connector '{name}' must be an object")
            if entry.get("type") != "sdm":
                raise RegistryConfigError(f"connector '{name}' type must be 'sdm' (got {entry.get('type')!r})")
            arn, function_name = _require_arn(entry.get("arn"), name, region)
            endpoint = _require_str(entry.get("endpoint"), f"{name}.endpoint")
            parts = urlsplit(endpoint)
            if parts.scheme not in {"https", "http"} or not parts.netloc:
                raise RegistryConfigError(f"connector '{name}' endpoint must be an http(s) URL")
            discovery_mode = entry.get("discoveryMode", "static")
            if not isinstance(discovery_mode, str) or discovery_mode not in _DISCOVERY_MODES:
                raise RegistryConfigError(
                    f"connector '{name}' discoveryMode must be one of {', '.join(_DISCOVERY_MODES)} "
                    f"(got {discovery_mode!r})"
                )
            raw_database = entry.get("database")
            if discovery_mode == "domain":
                # Dynamic mode discovers from the SDM business domain the request
                # carries: nothing database/model/table-shaped is pre-registered.
                if raw_database is not None and (not isinstance(raw_database, str) or raw_database.strip()):
                    raise RegistryConfigError(
                        f"connector '{name}' in domain discovery mode must not pre-register a database; "
                        "the request's databaseName carries the business-domain id"
                    )
                if entry.get("models") or entry.get("tables"):
                    raise RegistryConfigError(
                        f"connector '{name}' in domain discovery mode must not carry a model or table "
                        "whitelist; models are enumerated from the business domain"
                    )
                database = ""
            else:
                database = _require_str(raw_database, f"{name}.database")
            namespaces = _require_uuids(entry.get("namespaces"), name)
            metadata_ref = _require_str(entry.get("metadataCredentialRef"), f"{name}.metadataCredentialRef")
            query_ref = entry.get("queryCredentialRef")
            if query_ref is not None and (not isinstance(query_ref, str) or not query_ref.strip()):
                raise RegistryConfigError(
                    f"connector '{name}' queryCredentialRef must be a non-empty string when present"
                )
            discover_metrics = entry.get("discoverMetrics", False)
            if not isinstance(discover_metrics, bool):
                raise RegistryConfigError(f"connector '{name}' discoverMetrics must be a boolean")
            model_codes = entry.get("publishedModelCodes", {})
            if discovery_mode == "domain" and model_codes:
                raise RegistryConfigError(
                    f"connector '{name}' in domain discovery mode must not pre-register publishedModelCodes; "
                    "model identity comes from the domain enumeration"
                )
            if (
                not isinstance(model_codes, dict)
                or any(
                    key not in entry.get("models", [])
                    or not isinstance(value, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]+", value)
                    for key, value in model_codes.items()
                )
                or (model_codes and set(model_codes) != set(entry.get("models", [])))
            ):
                raise RegistryConfigError("publishedModelCodes must map every trusted view ID to a model code")
            if model_codes and (discover_metrics or metadata_ref != query_ref):
                raise RegistryConfigError(
                    "published metadata requires one service credential reference and metrics disabled"
                )
            binding = ConnectorBinding(
                published_model_codes=tuple(sorted(model_codes.items())),
                discover_metrics=discover_metrics,
                name=name,
                arn=arn,
                region=region,
                endpoint=endpoint,
                database=database,
                namespaces=namespaces,
                metadata_credential_ref=metadata_ref,
                query_credential_ref=(query_ref or "").strip(),
                models=_require_strings(entry.get("models"), name, "models"),
                tables=_require_strings(entry.get("tables"), name, "tables"),
                discovery_mode=discovery_mode,
            )
            bindings.append(binding)
            logger.info(
                "sdm_connector_registered name=%s function=%s region=%s mode=%s database=%s namespaces=%d "
                "models=%d tables=%d query_ref=%s",
                name,
                function_name,
                region,
                discovery_mode,
                database,
                len(namespaces),
                len(binding.models),
                len(binding.tables),
                bool(binding.query_credential_ref),
            )
        return cls(bindings)

    @property
    def bindings(self) -> tuple[ConnectorBinding, ...]:
        """All trusted bindings, in file order."""
        return self._bindings

    def binding_for(self, function_arn: str) -> ConnectorBinding | None:
        """The trusted binding for an (unqualified) connector ARN, or ``None``."""
        return self._by_arn.get(unqualified_function_arn(function_arn or ""))

    def resolve(self, namespace_id: str, function_arn: str, database: str, table_filter: str = "") -> ConnectorBinding:
        """Resolve a create/update request against the trusted bindings.

        Every mismatch raises :class:`RegistryRefusal` — the caller answers the
        native error shape and nothing is written. The request can never widen
        the binding: namespace, ARN, database and filter scope all come from
        the registry, and the message names which one failed.

        In the ``domain`` discovery mode the request's databaseName *is* the
        business-domain id, so no pre-registered database is compared; only the
        documented id shape is checked here. Whether that domain exists and is
        reachable under the metadata credential is validated against the SDM
        API by the guard (create) and the scan (rescan), never trusted from
        the request alone.
        """
        binding = self.binding_for(function_arn)
        if binding is None:
            raise RegistryRefusal(
                "unknown-connector",
                "connectorFunctionArn is not registered in this deployment's trusted connector registry. "
                "A custom-connector source may only reference a connector the deployer registered.",
            )
        if namespace_id not in binding.namespaces:
            raise RegistryRefusal(
                "namespace-not-listed",
                f"Connector '{binding.name}' is not bound to namespace '{namespace_id}'. "
                "The trusted registry lists the namespaces allowed to use it.",
            )
        if binding.discovery_mode == "domain":
            if database and not _DOMAIN_ID_RE.fullmatch(database):
                raise RegistryRefusal(
                    "invalid-domain-id",
                    f"databaseName '{database}' is not a valid SDM business-domain id "
                    "(expected a lowercase slug such as 'item_domain').",
                )
        elif (database or "") != binding.database:
            raise RegistryRefusal(
                "database-mismatch",
                f"Connector '{binding.name}' is registered for database '{binding.database}', not '{database or ''}'.",
            )
        if not binding.filter_in_scope(table_filter or ""):
            raise RegistryRefusal(
                "filter-out-of-scope",
                f"Connector '{binding.name}' tableFilter names tables outside its registered scope.",
            )
        return binding
