# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""SdmMetadataConnector — the SDM contract to native ``DiscoveredMetadata`` adapter (VS-SDM-02).

One whitelisted console view ID maps to one logical table. For each model the
adapter reads the published contract (protocol + detail + exposed outputs +
inputs + relations, DAG optional), verifies the three identity-bearing
documents agree (view id, code, published version, checksum — a disagreement
is a mixed-version conflict and refuses the scan), and assembles the native
``Table``/``Column`` objects the unmodified discovery handler already knows
how to write and merge.

VS-ONTOLOGY-013 adds the business-domain discovery mode: instead of a
whitelist, ``discover_domain_models`` re-checks the bound domain, pages
through the domain's published models (platform module 08 contract), applies
the include/exclude filters to the enumerated logical table names *before*
any per-model read, and reuses the same per-model contract verification.
Zero matches are a legal empty discovery; an incomplete page, a foreign
domain entry, or a duplicate identity refuses the scan so a partial result
can never overwrite the previous catalog.

Discovery semantics pinned by the change:

* only the metadata API is called — the client surface has no query path, so
  zero business rows are read and zero query-credential resolutions happen;
* ``outputs`` is the authoritative public column list (ordinal, role, declared
  type); a field the platform does not expose stays out of the table and is
  recorded as hidden in the version manifest — hidden fields never invent
  columns;
* required-but-unbound inputs block the model from registering as an ordinary
  view; fixed inputs are recorded in the manifest, not as columns;
* relations contribute PrimaryKey/ForeignKey ONLY from verified constraints.
  A declared-but-unverified hub stays a candidate in the manifest, and an
  explicit empty relation array is data (zero declared foreign keys), never a
  failure — while a relations READ FAILURE refuses the whole model so an
  incomplete result can never overwrite approved keys with empty ones;
* the DAG is lineage evidence only: absent, unreachable, or carrying upstream
  type changes, it changes nothing in the discovered structure.
"""

from __future__ import annotations

import logging
from typing import Any

from coa_common.domain_models import (
    BusinessMetadata,
    Column,
    DiscoveredMetadata,
    EnrichmentSource,
    ForeignKey,
    PrimaryKey,
    Table,
    TechnicalMetadata,
)
from coa_sources.database.connectors.custom_connector import _compute_hash
from coa_sources.database.connectors.filters import compile_filter, unmatched_regex_warning

from sdm_connector.api_client import SdmApiClient, SdmContractError, SdmDomainMissing
from sdm_connector.envelope import assemble_identity, assemble_query_declaration, assemble_relations_version
from sdm_connector.version_manifest import VersionManifest

logger = logging.getLogger("sdm_connector.metadata_connector")

_METRIC_ROLE = "metric"

_PK_COLUMNS_FIELD = "columns"

# The documented page-size ceiling of ``GET /v1/console/views`` (module 08:
# page_size clamped 1..100); the scan always requests the maximum.
_DOMAIN_PAGE_SIZE = 100


class SdmMetadataConnector:
    """Turn one trusted binding's whitelisted models into native discovery objects."""

    def __init__(
        self, client: SdmApiClient, manifest: VersionManifest, *, database: str, discover_metrics: bool = False
    ) -> None:
        """Bind the metadata API client, the version manifest and the declared database."""
        self._client = client
        self._manifest = manifest
        self._database = database
        self._discover_metrics = discover_metrics

    def discover_models(
        self,
        *,
        model_codes: list[str],
        namespace_id: str,
        source_id: str,
        table_filter: str,
        table_exclude_filter: str,
    ) -> DiscoveredMetadata:
        """Discover every whitelisted model the table filters leave in scope.

        Args:
            model_codes: the trusted binding's console view ID whitelist. Empty means the
                deployer declared no model scope, which refuses the scan: a
                connector without a declared model scope must not discover
                whatever the platform happens to publish.
            namespace_id: identity recorded in the manifest and on every table.
            source_id: the unprefixed source id for the manifest and tables.
            table_filter: the source record's include filter, applied to the
                mapped logical table names with the native glob semantics.
            table_exclude_filter: the source record's exclude filter.

        Returns:
            Native metadata for the in-scope models (an empty table list when
            the filters exclude everything, with the native regex-warning
            semantics preserved).

        Raises:
            SdmContractError: any contract verification failure. Nothing is
                written to the manifest and no partial metadata is returned.
        """
        if not model_codes:
            raise SdmContractError(
                "registry",
                "connector has no models declared in the trusted registry; refusing to discover",
            )

        include_re = compile_filter(table_filter, "tableFilter")
        exclude_re = compile_filter(table_exclude_filter, "tableExcludeFilter")
        tables: list[Table] = []
        mapped_names: list[str] = []
        metrics = self._client.metric_references(model_codes) if self._discover_metrics else None
        for code in model_codes:
            table = self._discover_model(
                code,
                namespace_id=namespace_id,
                source_id=source_id,
                metric_refs=metrics[code] if metrics is not None else None,
            )
            mapped_names.append(table.name)
            if include_re is not None and not include_re.match(table.name):
                logger.info("sdm_model_out_of_include_filter code=%s table=%s", code, table.name)
                continue
            if exclude_re is not None and exclude_re.match(table.name):
                logger.info("sdm_model_excluded_by_filter code=%s table=%s", code, table.name)
                continue
            tables.append(table)

        filter_warnings = [
            warning
            for warning in (
                unmatched_regex_warning(table_filter, "tableFilter", mapped_names),
                unmatched_regex_warning(table_exclude_filter, "tableExcludeFilter", mapped_names),
            )
            if warning
        ]
        tables.sort(key=lambda t: t.name)
        return DiscoveredMetadata(tables=tables, filter_warnings=filter_warnings)

    def discover_domain_models(
        self,
        *,
        domain_code: str,
        namespace_id: str,
        source_id: str,
        table_filter: str,
        table_exclude_filter: str,
    ) -> DiscoveredMetadata:
        """Discover every published model one SDM business domain leaves in scope.

        The domain discovery mode has no whitelist: the binding names the
        domain and every scan re-derives the model set from it.

        Args:
            domain_code: the trusted binding's business-domain id, already
                shape-checked by the registry; the scan re-verifies that the
                domain still exists and is reachable under the metadata
                credential before anything is enumerated.
            namespace_id: identity recorded in the manifest and on every table.
            source_id: the unprefixed source id for the manifest and tables.
            table_filter: the source record's include filter, matched against
                the enumerated logical table names (the published codes) with
                the native glob semantics — applied *before* any per-model
                read, so a filtered-out model is never read at all.
            table_exclude_filter: the source record's exclude filter.

        Returns:
            Native metadata for the in-scope models. Zero matches is a legal
            empty discovery carrying the filter warnings.

        Raises:
            SdmContractError: the domain recheck, the page enumeration, or any
                per-model contract verification failed. Nothing is returned
                and no partial metadata is produced — the caller keeps the
                previous catalog and reports a failed scan.
        """
        if not domain_code:
            raise SdmContractError(
                "registry",
                "domain discovery mode carries no business-domain id; refusing to discover",
            )

        include_re = compile_filter(table_filter, "tableFilter")
        exclude_re = compile_filter(table_exclude_filter, "tableExcludeFilter")

        # Scan-time recheck of the domain binding: a domain that vanished from
        # the ordinary registry face must fail the scan before any enumeration,
        # never read as an empty domain.
        if domain_code not in self._client.domain_codes():
            raise SdmDomainMissing(
                "domain-validate",
                f"business domain '{domain_code}' is no longer registered under the domain options face",
            )

        candidates = self._enumerate_domain(domain_code)
        selected = [
            (view_id, code)
            for view_id, code in candidates
            if (include_re is None or include_re.match(code)) and (exclude_re is None or not exclude_re.match(code))
        ]
        for view_id, code in candidates:
            if include_re is not None and not include_re.match(code):
                logger.info(
                    "sdm_domain_model_out_of_include_filter domain=%s code=%s view=%s", domain_code, code, view_id
                )
            if exclude_re is not None and exclude_re.match(code):
                logger.info("sdm_domain_model_excluded_by_filter domain=%s code=%s view=%s", domain_code, code, view_id)

        filter_warnings = [
            warning
            for warning in (
                unmatched_regex_warning(table_filter, "tableFilter", [code for _, code in candidates]),
                unmatched_regex_warning(table_exclude_filter, "tableExcludeFilter", [code for _, code in candidates]),
            )
            if warning
        ]
        if not selected:
            return DiscoveredMetadata(tables=[], filter_warnings=filter_warnings)

        metrics = (
            self._client.metric_references([view_id for view_id, _ in selected]) if self._discover_metrics else None
        )
        tables: list[Table] = []
        seen_tables: set[str] = set()
        for view_id, code in selected:
            table = self._discover_model(
                view_id,
                namespace_id=namespace_id,
                source_id=source_id,
                metric_refs=metrics[view_id] if metrics is not None else None,
                expected_table=code,
            )
            if table.name in seen_tables:
                raise SdmContractError(
                    "identity",
                    f"domain {domain_code}: models {view_id!r} and an earlier model both map to logical table "
                    f"{table.name!r}; refusing a duplicate table discovery",
                )
            seen_tables.add(table.name)
            tables.append(table)

        tables.sort(key=lambda t: t.name)
        return DiscoveredMetadata(tables=tables, filter_warnings=filter_warnings)

    def _enumerate_domain(self, domain_code: str) -> list[tuple[str, str]]:
        """Page through the domain's published models, refusing any incomplete envelope.

        Returns ``(viewId, publishedCode)`` pairs in listing order. The
        documented envelope (``{items, total, page, page_size, total_pages}``,
        Spring ``total_pages`` semantics with 0 for an empty set) is checked
        for completeness on every page: an echo mismatch, a moving total, a
        short page, or a wrong ``total_pages`` refuses the scan instead of
        quietly discovering a prefix of the domain.
        """
        pairs: list[tuple[str, str]] = []
        seen_ids: set[str] = set()
        seen_codes: set[str] = set()
        total: int | None = None
        page = 0
        while total is None or page * _DOMAIN_PAGE_SIZE < total:
            page += 1
            payload = self._client.published_views_page(domain_code, page, _DOMAIN_PAGE_SIZE)
            offset = (page - 1) * _DOMAIN_PAGE_SIZE
            if type(payload.get("total")) is not int or payload["total"] < 0:
                raise SdmContractError("domain-views", f"domain {domain_code}: view list carries no usable total")
            if total is None:
                total = payload["total"]
            elif payload["total"] != total:
                raise SdmContractError(
                    "domain-views",
                    f"domain {domain_code}: view list total moved from {total} to "
                    f"{payload['total']} during enumeration",
                )
            if payload.get("page") != page or payload.get("page_size") != _DOMAIN_PAGE_SIZE:
                raise SdmContractError(
                    "domain-views",
                    f"domain {domain_code}: page {page} echo does not match the request",
                )
            if payload.get("total_pages") != (total + _DOMAIN_PAGE_SIZE - 1) // _DOMAIN_PAGE_SIZE:
                raise SdmContractError(
                    "domain-views",
                    f"domain {domain_code}: total_pages {payload.get('total_pages')!r} disagrees with total {total}",
                )
            items = payload.get("items")
            if not isinstance(items, list) or len(items) != min(_DOMAIN_PAGE_SIZE, total - offset):
                raise SdmContractError("domain-views", f"domain {domain_code}: incomplete view list page {page}")
            for item in items:
                pairs.append(_domain_model_identity(domain_code, item, seen_ids, seen_codes))
        return pairs

    def _discover_model(
        self,
        code: str,
        *,
        namespace_id: str,
        source_id: str,
        metric_refs: list[dict[str, str]] | None = None,
        expected_table: str | None = None,
    ) -> Table:
        """Read one model's published contract, verify it, and build its table.

        ``expected_table`` pins the logical table name the caller already
        knows for this model (the enumerated published code in the domain
        discovery mode); a detail page answering a different name means the
        model changed between enumeration and read and refuses the scan.
        """
        protocol = _as_dict(self._client.api_protocol(code), "api-protocol", code)
        detail = _as_dict(self._client.detail(code), "detail", code)
        # The live protocol page publishes no checksum — the detail page's is
        # the only carrier — so the identity gate runs on the assembled pair.
        protocol = assemble_identity(protocol, detail)
        _verify_identity(code, protocol, detail)
        if expected_table is not None and str(protocol["code"]) != expected_table:
            raise SdmContractError(
                "identity",
                f"model {code}: published code {protocol['code']!r} does not match the enumerated model "
                f"{expected_table!r}; the enumeration and the contract disagree",
            )

        outputs = _as_dict(self._client.outputs(code), "outputs", code)
        _check_response_identity(code, protocol, outputs, "outputs")
        fields = _output_fields(code, outputs)
        inputs = _as_dict(self._client.inputs(code), "inputs", code)
        _check_response_identity(code, protocol, inputs, "inputs")
        # The live protocol page carries no sortRequired — the inputs page's
        # builtins declare it — so both protocol copies carry the same
        # declaration shape before the end-of-discovery drift comparison.
        protocol = assemble_query_declaration(protocol, inputs)
        fixed_inputs, unbound_required = _split_inputs(code, inputs)
        if unbound_required:
            names = ", ".join(sorted(unbound_required))
            raise SdmContractError(
                "inputs",
                f"model {code} has required input parameters that are not bound ({names}); "
                "an unbound required parameter blocks registration as an ordinary view",
            )

        relations = _as_dict(self._client.relations(code), "relations", code)
        # The live relations page echoes no published version — the protocol
        # page is the version authority the relation gate compares against.
        relations = assemble_relations_version(protocol, relations)
        _verify_relations_version(code, protocol, relations)
        primary_key, foreign_keys, declared_unverified = _verified_constraints(code, relations)

        dag = self._client.dag(code)
        upstream = _dag_upstream_summary(dag)
        current_protocol = _as_dict(self._client.api_protocol(code), "api-protocol", code)
        current_protocol = assemble_identity(current_protocol, detail)
        current_protocol = assemble_query_declaration(current_protocol, inputs)
        _verify_identity(code, current_protocol, detail)
        if current_protocol.get("apiProtocol") != protocol.get("apiProtocol"):
            raise SdmContractError("api-protocol", f"model {code}: query declaration changed during discovery")

        hidden = [field["name"] for field in fields if not field.get("exposed", False)]
        exposed = [field for field in fields if field.get("exposed", False)]
        if not exposed:
            raise SdmContractError("outputs", f"model {code} exposes no public fields; refusing an empty discovery")

        columns = [_build_column(field) for field in exposed]
        table = Table(
            name=str(detail["logicalTable"]),
            database=self._database,
            data_source_id=f"DS#{source_id}",
            namespace_id=namespace_id,
            business_metadata=BusinessMetadata(
                description=str(detail.get("modelDescription", "")),
                enrichment_source=EnrichmentSource.DETERMINISTIC,
                confidence=1.0,
            ),
            # An empty PrimaryKey, not a guessed one: the declared hub stays a
            # candidate until SDM-03 verifies it, and discovery never infers
            # row-key uniqueness.
            primary_key=primary_key or PrimaryKey(),
            foreign_keys=foreign_keys,
            columns=columns,
            technical_metadata=TechnicalMetadata(column_count=len(columns)),
            technical_metadata_hash=_compute_hash(columns),
        )
        if expected_table is not None and table.name != expected_table:
            raise SdmContractError(
                "detail",
                f"model {code}: logical table {table.name!r} does not match the enumerated model "
                f"{expected_table!r}; the published code changed between enumeration and read",
            )
        self._manifest.record(
            {
                "namespaceId": namespace_id,
                "sourceId": source_id,
                "modelId": str(detail.get("modelId", "")),
                "viewId": code,
                "code": str(protocol["code"]),
                "publishedVersion": str(protocol["publishedVersion"]),
                "queryProtocol": protocol.get("apiProtocol"),
                "checksum": str(protocol.get("checksum", "")),
                "table": table.name,
                "granularity": str(detail.get("granularity", "")),
                "hubField": str((detail.get("hub") or {}).get("field", "")),
                "columns": [
                    {
                        "ordinal": field["ordinal"],
                        "name": field["name"],
                        "dataType": field["dataType"],
                        "role": field["role"],
                    }
                    for field in exposed
                ],
                "hiddenFields": hidden,
                **({"metricRefs": metric_refs} if metric_refs is not None else {}),
                "fixedInputs": fixed_inputs,
                "primaryKeyEvidence": _pk_evidence(primary_key, relations),
                "declaredUnverifiedKeys": declared_unverified,
                "foreignKeys": [
                    {"column": fk.column, "targetTable": fk.target_table, "targetColumn": fk.target_column}
                    for fk in foreign_keys
                ],
                "upstream": upstream,
            }
        )
        logger.info(
            "sdm_model_discovered code=%s table=%s version=%s columns=%d hidden=%d foreign_keys=%d dag=%s",
            code,
            table.name,
            protocol["publishedVersion"],
            len(columns),
            len(hidden),
            len(foreign_keys),
            upstream is not None,
        )
        return table


def _as_dict(payload: object, stage: str, code: str) -> dict[str, Any]:
    """Assert a metadata document is a JSON object."""
    if not isinstance(payload, dict):
        raise SdmContractError(stage, f"model {code}: {stage} response is not a JSON object")
    return payload


def _domain_model_identity(domain_code: str, item: object, seen_ids: set[str], seen_codes: set[str]) -> tuple[str, str]:
    """Validate one view-list entry and return its ``(viewId, publishedCode)`` pair.

    Every entry must belong to the scanned domain and be published — the
    enumeration carries the filter server-side, so a foreign or unpublished
    row is a contract breach, not data. Duplicate view ids or codes refuse
    the scan before any per-model read; the documented ``code``-falls-back-
    to-``name`` rule supplies the logical table name candidate.
    """
    if not isinstance(item, dict):
        raise SdmContractError("domain-views", f"domain {domain_code}: view list entry is not an object")
    view_id = item.get("id")
    if not isinstance(view_id, str) or not view_id.strip():
        raise SdmContractError("domain-views", f"domain {domain_code}: view list entry carries no view id")
    if view_id in seen_ids:
        raise SdmContractError("domain-views", f"domain {domain_code}: duplicate view id {view_id!r} in enumeration")
    seen_ids.add(view_id)
    if str(item.get("domain", "")) != domain_code:
        raise SdmContractError(
            "domain-views",
            f"domain {domain_code}: view {view_id!r} reports foreign domain {item.get('domain')!r}; "
            "refusing a cross-domain scan",
        )
    if item.get("lifecycle_status") != "published":
        raise SdmContractError(
            "domain-views",
            f"domain {domain_code}: view {view_id!r} is not published",
        )
    code = str(item.get("code") or item.get("name") or "").strip()
    if not code:
        raise SdmContractError("domain-views", f"domain {domain_code}: view {view_id!r} carries no model code")
    if code in seen_codes:
        raise SdmContractError(
            "domain-views",
            f"domain {domain_code}: duplicate model code {code!r} in enumeration",
        )
    seen_codes.add(code)
    return view_id, code


def _require(payload: dict[str, Any], key: str, stage: str, code: str) -> Any:
    """Read a required document field, refusing its absence."""
    if key not in payload or payload[key] in (None, ""):
        raise SdmContractError(stage, f"model {code}: {stage} response is missing '{key}'")
    return payload[key]


def _verify_identity(code: str, protocol: dict[str, Any], detail: dict[str, Any]) -> None:
    """The two identity-bearing documents must describe the same published contract.

    View id, code and checksum are compared across ``api-protocol`` and
    ``detail``. The version comparison follows the platform's own currentness
    declaration (doc 35 §5): a protocol page carrying ``protocolCurrent``
    (from ``protocol_meta.is_current``) is authoritative — a ``true`` value
    adopts the detail page's runtime revision as the model version, because
    ``generated_legacy`` snapshots pin ``published_version`` at their
    generation revision; ``false`` refuses the stale snapshot outright. A
    protocol page without the declaration (canonical fixtures, legacy
    deployments) keeps the strict version equality: any disagreement is a
    mixed-version conflict and refuses the model rather than scanning one
    half of it.
    """
    for key in ("viewId", "code", "checksum"):
        left = _require(protocol, key, "api-protocol", code)
        right = _require(detail, key, "detail", code)
        if str(left) != str(right):
            raise SdmContractError(
                "identity",
                f"model {code}: {key} disagrees between api-protocol ({left!r}) and detail ({right!r}); "
                "refusing a mixed-version scan",
            )
    current = protocol.get("protocolCurrent")
    if current is None:
        left = _require(protocol, "publishedVersion", "api-protocol", code)
        right = _require(detail, "publishedVersion", "detail", code)
        if str(left) != str(right):
            raise SdmContractError(
                "identity",
                f"model {code}: publishedVersion disagrees between api-protocol ({left!r}) and detail "
                f"({right!r}); refusing a mixed-version scan",
            )
    elif current is not True:
        raise SdmContractError(
            "identity",
            f"model {code}: the platform serves a stale protocol snapshot (protocolCurrent=false); "
            "the model must be republished to regenerate its protocol",
        )
    else:
        protocol["publishedVersion"] = str(_require(detail, "publishedVersion", "detail", code))
    if str(protocol["viewId"]) != code:
        raise SdmContractError(
            "identity",
            f"model {code}: published viewId does not match the trusted registry",
        )
    logical_table = _require(detail, "logicalTable", "detail", code)
    published_code = protocol["code"]
    if not isinstance(published_code, str) or not published_code.strip():
        raise SdmContractError("identity", f"model {code}: invalid published code")
    if not isinstance(logical_table, str) or not logical_table.strip():
        raise SdmContractError("detail", f"model {code}: logicalTable is empty")
    if published_code != code and logical_table != published_code:
        raise SdmContractError("identity", f"model {code}: logical table does not match the published code")


def _check_response_identity(view_id: str, protocol: dict[str, Any], response: dict[str, Any], stage: str) -> None:
    """Verify any release identity fields echoed by a subordinate resource."""
    for key in ("viewId", "code", "checksum", "publishedVersion"):
        if key in response and str(response[key]) != str(protocol[key]):
            raise SdmContractError(stage, f"model {view_id}: {stage} disagrees on {key}")


def _verify_relations_version(code: str, protocol: dict[str, Any], relations: dict[str, Any]) -> None:
    """The relations document must carry the same published version.

    The relation summary is the third identity-bearing read; a version that
    lags or leads the protocol's is a mixed-version conflict.
    """
    for key in ("viewId", "code", "checksum"):
        if key in relations and relations[key] != protocol[key]:
            raise SdmContractError("relations", f"model {code}: relations disagree on {key}")
    version = _require(relations, "publishedVersion", "relations", code)
    if str(version) != str(protocol["publishedVersion"]):
        raise SdmContractError(
            "relations",
            f"model {code}: relations report publishedVersion {version!r} but api-protocol reports "
            f"{protocol['publishedVersion']!r}; refusing a mixed-version scan",
        )


def _output_fields(code: str, outputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and return the public field list, in published ordinal order.

    Ordinals must be contiguous from 0 or 1 and unique (they define the logical
    table's column order, which the steward reviews and SDM-04 replays);
    roles must be ``attribute`` or ``metric``.
    """
    fields = outputs.get("fields")
    if not isinstance(fields, list) or not fields:
        raise SdmContractError("outputs", f"model {code}: outputs response carries no fields")
    seen_ordinals: set[int] = set()
    seen_names: set[str] = set()
    for field in fields:
        if not isinstance(field, dict):
            raise SdmContractError("outputs", f"model {code}: outputs entry is not an object")
        for key in ("ordinal", "name", "role", "dataType"):
            _require(field, key, "outputs", code)
        ordinal = field["ordinal"]
        if not isinstance(ordinal, int) or isinstance(ordinal, bool) or ordinal < 0:
            raise SdmContractError("outputs", f"model {code}: invalid ordinal")
        if ordinal in seen_ordinals:
            raise SdmContractError("outputs", f"model {code}: duplicate ordinal {ordinal}")
        seen_ordinals.add(ordinal)
        if field["role"] not in ("attribute", "metric"):
            raise SdmContractError(
                "outputs", f"model {code}: field {field['name']!r} has unknown role {field['role']!r}"
            )
        name = field["name"]
        if not isinstance(name, str) or not name.strip() or name.casefold() in seen_names:
            raise SdmContractError("outputs", f"model {code}: invalid or duplicate output name")
        seen_names.add(name.casefold())
        if not isinstance(field["dataType"], str) or not field["dataType"].strip():
            raise SdmContractError("outputs", f"model {code}: field {field['name']!r} carries no declared type")
    first_ordinal = 0 if 0 in seen_ordinals else 1
    if max(seen_ordinals) != first_ordinal + len(seen_ordinals) - 1:
        missing = next(i for i in range(first_ordinal, first_ordinal + len(seen_ordinals)) if i not in seen_ordinals)
        raise SdmContractError("outputs", f"model {code}: ordinal gap at {missing}; fields must be contiguous")
    return sorted(fields, key=lambda field: field["ordinal"])


def _split_inputs(code: str, inputs: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Split the input list into (fixed inputs, unbound required names).

    An explicit empty list is data — a model without inputs, like S00017H v3 —
    and never a failure. A required input with no bound value blocks the model
    from registering as an ordinary view.
    """
    entries = inputs.get("inputs", [])
    if not isinstance(entries, list):
        raise SdmContractError("inputs", f"model {code}: inputs response is not a list")
    fixed: list[dict[str, Any]] = []
    unbound: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or "name" not in entry:
            raise SdmContractError("inputs", f"model {code}: inputs entry is malformed")
        required = bool(entry.get("required", False))
        bound = entry.get("fixed") not in (None, "")
        if required and not bound:
            unbound.append(str(entry["name"]))
        if bound:
            fixed.append({"name": str(entry["name"]), "fixed": str(entry["fixed"]), "required": required})
    return fixed, unbound


def _verified_constraints(
    code: str, relations: dict[str, Any]
) -> tuple[PrimaryKey, list[ForeignKey], list[dict[str, Any]]]:
    """Only VERIFIED constraints become keys; everything else stays a candidate.

    Returns ``(primary_key, foreign_keys, declared_unverified)``. An explicit
    empty ``outbound``/``inbound``/``evidence`` array is zero declared keys —
    recorded as such, never treated as a read failure. A ``DECLARED`` hub or
    constraint is carried to the manifest as a candidate for SDM-03 to verify;
    it does NOT reach the native Table as a key, because discovery must not
    write unverified keys over approved ones.
    """
    body = relations.get("relations")
    if not isinstance(body, dict):
        raise SdmContractError("relations", f"model {code}: relations response carries no relations object")

    declared_unverified: list[dict[str, Any]] = []
    hub = body.get("hub")
    if isinstance(hub, dict) and hub.get("field"):
        declared_unverified.append(
            {
                "kind": "hub",
                "field": str(hub["field"]),
                "evidence": str(hub.get("evidence", "")),
                "status": str(hub.get("status", "")),
            }
        )

    primary_key = PrimaryKey()
    pk_entry = _find_verified(body, "primaryKey", code)
    columns = (pk_entry or {}).get(_PK_COLUMNS_FIELD)
    if isinstance(columns, list) and columns:
        primary_key = PrimaryKey(
            columns=[str(c) for c in columns],
            source=EnrichmentSource.DETERMINISTIC,
            confidence=1.0,
        )

    foreign_keys: list[ForeignKey] = []
    for direction in ("outbound", "inbound"):
        entries = body.get(direction, [])
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise SdmContractError("relations", f"model {code}: relations '{direction}' is not a list")
        for entry in entries:
            if not isinstance(entry, dict) or "column" not in entry:
                raise SdmContractError("relations", f"model {code}: {direction} entry is malformed")
            if str(entry.get("status", "")) != "VERIFIED":
                declared_unverified.append(
                    {
                        "kind": direction,
                        "column": str(entry.get("column", "")),
                        "targetTable": str(entry.get("targetTable", "")),
                        "targetColumn": str(entry.get("targetColumn", "")),
                        "status": str(entry.get("status", "")),
                    }
                )
                continue
            foreign_keys.append(
                ForeignKey(
                    column=str(entry.get("column", "")),
                    target_table=str(entry.get("targetTable", "")),
                    target_column=str(entry.get("targetColumn", "")),
                    source=EnrichmentSource.DETERMINISTIC,
                    confidence=1.0,
                )
            )
    return primary_key, foreign_keys, declared_unverified


def _find_verified(body: dict[str, Any], key: str, code: str) -> dict[str, Any] | None:
    """The verified ``primaryKey`` constraint entry, if the document carries one."""
    entry = body.get(key)
    if entry is None:
        return None
    if not isinstance(entry, dict):
        raise SdmContractError("relations", f"model {code}: relations '{key}' is malformed")
    if str(entry.get("status", "")) != "VERIFIED":
        return None
    return entry


def _pk_evidence(primary_key: PrimaryKey, relations: dict[str, Any]) -> str:
    """The manifest's key-evidence note for this model."""
    if primary_key.columns:
        return "verified-constraint"
    hub = (relations.get("relations") or {}).get("hub")
    if isinstance(hub, dict) and hub.get("field"):
        return "declared-hub-candidate"
    return "none"


def _dag_upstream_summary(dag: object | None) -> dict[str, Any] | None:
    """A minimal upstream summary from the optional DAG, or ``None``.

    Upstream source-type changes do not affect discovery of the same published
    contract, so the summary is recorded for traceability only and never
    contributes columns or keys.
    """
    if not isinstance(dag, dict):
        return None
    upstream = dag.get("upstream")
    if not isinstance(upstream, list):
        return {"raw": False}
    return {
        "raw": False,
        "nodes": [
            {"name": str(node.get("name", "")), "sourceType": str(node.get("sourceType", ""))}
            for node in upstream
            if isinstance(node, dict)
        ],
    }


def _build_column(field: dict[str, Any]) -> Column:
    """One public field to a native ``Column``, in published ordinal order."""
    description = str(field.get("description", ""))
    return Column(
        name=str(field["name"]),
        data_type=str(field["dataType"]),
        # The SDM contract declares no nullability; absent must keep meaning
        # nullable, matching how the native connectors treat untagged columns.
        nullable=True,
        business_metadata=(
            BusinessMetadata(
                description=description,
                enrichment_source=EnrichmentSource.DETERMINISTIC,
                confidence=1.0,
            )
            if description
            else BusinessMetadata()
        ),
    )


def live_query_protocol(client: SdmApiClient, view_id: str) -> dict[str, Any]:
    """Reassemble split live declarations with the same identity checks as discovery."""
    protocol = _as_dict(client.api_protocol(view_id), "api-protocol", view_id)
    declaration = protocol.get("apiProtocol")
    if "checksum" in protocol or not isinstance(declaration, dict) or "sortRequired" in declaration:
        return protocol
    detail = _as_dict(client.detail(view_id), "detail", view_id)
    protocol = assemble_identity(protocol, detail)
    _verify_identity(view_id, protocol, detail)
    inputs = _as_dict(client.inputs(view_id), "inputs", view_id)
    _check_response_identity(view_id, protocol, inputs, "inputs")
    return assemble_query_declaration(protocol, inputs)
