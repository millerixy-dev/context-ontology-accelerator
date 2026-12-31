# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Data catalog endpoint for vs-jdbc-source-local (design.md Decision 4, EP-4).

The native ontology induction reads a data source's schema over HTTP:
``induce_catalog._fetch_catalog`` GETs ``{DATA_CATALOG_URL}/api/v1/catalogs/{id}``
(``CATALOG_SOURCE`` defaults to ``http``) and feeds the response's
``databases[].tables[].columns[]`` into proposal generation. This process
answers that contract from the local assembly's own records — the unified
sources table in ExtendDB for source identity, the DataZone assets written by
the scan pipeline for technical and reviewed business metadata — with no
engine change and no ``-mock`` fixture.

The table records are read through the native path unchanged:
``coa_common.metadata_store.reader.read_assets_for_datasource`` parses the
CoaTableMetadata forms with a plain boto3 ``datazone`` client, so the
endpoint's ``AWS_ENDPOINT_URL_DATAZONE`` points at the local datazone
endpoint and parsing semantics stay native. One deliberate deviation from
native ``catalog_reader.read_approved_catalog``: the native reader also
requires the SOURCE row to be APPROVED, while the local review flow approves
individual tables on a PENDING_REVIEW source (design.md Decision 4) — this
endpoint gates on table review status only, so an approved table is
deliverable to induction without bulk-approving the source, and revoking a
review drops the table from the next read.

    GET /api/v1/catalogs/{datasourceId}
      200 {"datasourceId", "sourceType", "databases": [{name, description, tables}]}
      404 {"error": ...} — unknown data source (or namespace without a project)
      400 {"error": ...} — malformed datasource id

Binds 127.0.0.1 only. Reads metadata only; no credentials appear in the
response and request paths are never logged with their contents.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.exceptions import ClientError
from coa_common.domain_models import ReviewStatus, Table
from coa_common.metadata_store.reader import read_assets_for_datasource

LISTEN_HOST = os.getenv("DATA_CATALOG_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("DATA_CATALOG_PORT", "8341"))
DDB_ENDPOINT = os.getenv("AWS_ENDPOINT_URL_DYNAMODB", "http://127.0.0.1:18080")
SOURCES_TABLE = os.getenv("SOURCES_TABLE", "vs-onto-engine-local-sources")
NAMESPACES_TABLE = os.getenv("NAMESPACES_TABLE", "vs-onto-engine-local-namespaces")
SMUS_DOMAIN_ID = os.getenv("SMUS_DOMAIN_ID", "")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
DDB_KEY = os.getenv("VS_ONTO_ENGINE_LOCAL_DDB_KEY", "AKIAIOSFODNN7EXAMPLE")
DDB_SECRET = os.getenv("VS_ONTO_ENGINE_LOCAL_DDB_SECRET", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")

_CATALOG_ROUTE = re.compile(r"^/api/v1/catalogs/(?P<datasourceId>[^/]+)$")
# Mirrors the engine's datasource_ids validation: the induction request (and
# the engine's own pre-request check) carries a bare UUID; the sources
# pipeline's DS#/SRC# spellings are accepted for operator convenience.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

logger = logging.getLogger("data_catalog_endpoint")


class SourceNotFoundError(LookupError):
    """The requested data source (or its namespace project) does not exist."""


def bare_datasource_id(value: str) -> str:
    """Strip the sources pipeline's DS#/SRC# prefixes, as the engine does."""
    return value.removeprefix("DS#").removeprefix("SRC#")


def find_source_row(sources, datasource_id: str) -> dict | None:
    """The unified sources row for a bare id: PK=NS#{ns}, SK=SRC#{id}."""
    bare = bare_datasource_id(datasource_id)
    scan_kwargs: dict = {"ConsistentRead": True}
    while True:
        response = sources.scan(**scan_kwargs)
        for item in response.get("Items", []):
            if str(item.get("SK", "")) == f"SRC#{bare}":
                return item
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return None
        scan_kwargs["ExclusiveStartKey"] = last_key


def project_id_for(namespaces, namespace_id: str) -> str | None:
    """The namespace row's provisioned DataZone project id, if any."""
    response = namespaces.get_item(Key={"PK": f"NS#{namespace_id}", "SK": "METADATA"})
    item = response.get("Item")
    if not item:
        return None
    project = item.get("dataZoneProjectId")
    return str(project) if project else None


def _business_metadata_output(biz) -> dict:
    """The business-metadata keys catalog_reader exposes to induction."""
    return {
        "description": biz.description,
        "synonyms": list(biz.synonyms),
        "glossaryTerms": list(biz.glossary_terms),
        "tags": list(biz.tags),
        "enrichmentSource": biz.enrichment_source,
        "reviewStatus": biz.review_status,
        "generatedFields": list(biz.generated_fields),
    }


def table_to_induction_format(table: Table) -> dict:
    """The per-table induction shape — mirrors native catalog_reader exactly."""
    tech = table.technical_metadata
    biz = table.business_metadata
    approved_cols = [c for c in table.columns if c.business_metadata.review_status == ReviewStatus.APPROVED]
    pk = (
        {
            "columns": table.primary_key.columns,
            "source": table.primary_key.source,
            "confidence": table.primary_key.confidence,
        }
        if table.primary_key.columns
        else None
    )
    return {
        "name": table.name,
        "technicalMetadata": {
            "columnCount": tech.column_count,
            "partitionKeys": list(tech.partition_keys),
            "format": tech.format,
            "location": tech.location,
        },
        "businessMetadata": _business_metadata_output(biz),
        "primaryKey": pk,
        "foreignKeys": [
            {
                "column": fk.column,
                "targetTable": fk.target_table,
                "targetColumn": fk.target_column,
                "source": fk.source,
                "confidence": fk.confidence,
                "reviewStatus": fk.review_status,
                "targetDatasourceId": fk.target_datasource_id,
                "provenance": fk.provenance,
            }
            for fk in table.foreign_keys
        ],
        "columns": [
            {
                "name": col.name,
                "type": col.data_type,
                "nullable": col.nullable,
                "distinctValues": list(col.distinct_values or []),
                "businessMetadata": _business_metadata_output(col.business_metadata),
            }
            for col in approved_cols
        ],
    }


def approved_databases(tables: list[Table]) -> list[dict]:
    """Approved-only tables grouped by database, in catalog_reader's shape."""
    databases: dict[str, list[Table]] = {}
    for table in tables:
        if table.business_metadata.review_status != ReviewStatus.APPROVED:
            continue
        databases.setdefault(table.database or "default", []).append(table)
    return [
        {
            "name": db_name,
            "description": db_tables[0].database_description,
            "tables": [table_to_induction_format(t) for t in db_tables],
        }
        for db_name, db_tables in databases.items()
    ]


def build_catalog(sources, namespaces, read_assets, datasource_id: str, domain_id: str) -> dict:
    """Compose the per-source catalog dict the engine's HTTP path expects.

    ``read_assets`` is the native ``read_assets_for_datasource`` (injectable
    for tests); ``sources``/``namespaces`` are boto3 Table objects.
    """
    bare = bare_datasource_id(datasource_id)
    if not _UUID_RE.fullmatch(bare):
        raise ValueError(f"invalid datasource id for catalog fetch: {datasource_id!r}")
    row = find_source_row(sources, bare)
    if not row:
        raise SourceNotFoundError(f"Data source {bare} not found in {sources.name}")
    namespace_id = str(row.get("namespaceId", "") or row.get("PK", "").removeprefix("NS#"))
    project_id = project_id_for(namespaces, namespace_id)
    if not project_id:
        raise SourceNotFoundError(f"Namespace {namespace_id} has no provisioned DataZone project")
    tables = read_assets(domain_id, project_id, bare)
    return {
        "datasourceId": bare,
        "sourceType": str(row.get("sourceType", "UNKNOWN")),
        "databases": approved_databases(tables),
    }


class _CatalogHTTPServer(ThreadingHTTPServer):
    server_ref: CatalogServer


class Handler(BaseHTTPRequestHandler):
    """Serve GET /api/v1/catalogs/{id}; JSON errors, no body logging."""

    server: _CatalogHTTPServer

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        """Route the catalog read; unknown paths and storage failures are JSON."""
        match = _CATALOG_ROUTE.fullmatch(self.path)
        if not match:
            self._respond(404, {"error": "Unknown route"})
            return
        server = self.server.server_ref
        try:
            catalog = build_catalog(
                server.sources,
                server.namespaces,
                server.read_assets,
                match.group("datasourceId"),
                server.domain_id,
            )
        except ValueError as exc:
            self._respond(400, {"error": str(exc)})
        except SourceNotFoundError as exc:
            self._respond(404, {"error": str(exc)})
        except ClientError as exc:
            logger.error("catalog_read_failed error=%s", exc.response.get("Error", {}).get("Code", ""))
            self._respond(502, {"error": "catalog storage read failed"})
        else:
            self._respond(200, catalog)

    def _respond(self, status: int, body: dict) -> None:
        """Write one JSON response with a fixed Content-Length."""
        payload = json.dumps(body)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        """Emit the base class access line through this module's logger."""
        logger.info("data_catalog_endpoint %s", format % args)


class CatalogServer:
    """Binds the loopback catalog listener with its boto3 table handles."""

    def __init__(self) -> None:
        """Bind the loopback listener and open the sources/namespaces handles."""
        self.domain_id = SMUS_DOMAIN_ID
        resource = boto3.resource(
            "dynamodb",
            region_name=AWS_REGION,
            endpoint_url=DDB_ENDPOINT,
            aws_access_key_id=DDB_KEY,
            aws_secret_access_key=DDB_SECRET,
        )
        self.sources = resource.Table(SOURCES_TABLE)
        self.namespaces = resource.Table(NAMESPACES_TABLE)
        self.read_assets = read_assets_for_datasource
        self.httpd = _CatalogHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
        self.httpd.daemon_threads = True
        self.httpd.server_ref = self
        logger.info(
            "data_catalog_listening endpoint=http://%s:%s sources=%s datazone_env=%s",
            LISTEN_HOST,
            LISTEN_PORT,
            SOURCES_TABLE,
            os.getenv("AWS_ENDPOINT_URL_DATAZONE", ""),
        )

    def serve_forever(self) -> None:
        """Block on the listener until the process is stopped."""
        self.httpd.serve_forever()


def self_check() -> None:
    """Wire self-check: both tables reachable and the datazone path answers.

    Read-only on purpose: a probe source row or asset would linger if the
    process died mid-check, so this only proves the storage handles and the
    native asset reader work before the listener starts.
    """
    if not SMUS_DOMAIN_ID:
        raise RuntimeError("SMUS_DOMAIN_ID is not configured for the data catalog endpoint")
    resource = boto3.resource(
        "dynamodb",
        region_name=AWS_REGION,
        endpoint_url=DDB_ENDPOINT,
        aws_access_key_id=DDB_KEY,
        aws_secret_access_key=DDB_SECRET,
    )
    resource.Table(SOURCES_TABLE).scan(Limit=1)
    resource.Table(NAMESPACES_TABLE).get_item(Key={"PK": "NS#selfcheck-probe", "SK": "METADATA"})
    tables = read_assets_for_datasource(SMUS_DOMAIN_ID, str(uuid.UUID(int=0)), "selfcheck-probe")
    logger.info("data_catalog_self_check_ok assets_for_probe=%d", len(tables))


def main() -> None:
    """Self-check, then serve the catalog listener until stopped."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(message)s")
    self_check()
    server = CatalogServer()
    logger.info("data_catalog_ready endpoint=http://%s:%s", LISTEN_HOST, LISTEN_PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
