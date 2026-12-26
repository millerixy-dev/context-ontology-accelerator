# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Request-level DataFusion session adapter for approved SDM plans (VS-SDM-04).

One :class:`LocalSqlEngine` instance serves exactly one execution. It
converts the authorized SDM rowset to Arrow RecordBatches under the manifest's
declared types, registers them under the bare logical relation name, executes
the approved final statement and closes the session. Rows never survive the
session: on success the result leaves as plain Python values, on failure or
cancellation the batches are dropped with the session.

Declared-type conversion is strict — a value that does not match its column's
published type (including a DATE column whose JSON string does not parse)
fails the whole query with a ``query-types`` reason. Nulls are preserved.
``page_format`` is the contract's known quirk: declared DATE, delivered as a
JSON expression string — the execution-time check parses it into a real date
and the result boundary renders it back to an ISO string.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import pyarrow as pa
from datafusion import SessionContext

from sdm_connector.query_executor import SdmExecutionFailed

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_ARROW_TYPES: dict[str, pa.DataType] = {
    "BIGINT": pa.int64(),
    "VARCHAR": pa.string(),
    "BOOLEAN": pa.bool_(),
    "DATE": pa.date32(),
}

_ENGINE_TYPE_NAMES: dict[str, str] = {
    "int64": "bigint",
    "int32": "integer",
    "string": "varchar",
    "large_string": "varchar",
    "bool": "boolean",
    "date32[day]": "date",
    "float64": "double",
    "float32": "real",
}


@dataclass(frozen=True)
class EngineResult:
    """The approved statement's result in boundary-safe Python values."""

    columns: list[str]
    column_types: dict[str, str]
    rows: list[dict[str, Any]]


class LocalSqlEngine:
    """An isolated DataFusion session over one request's authorized rowset."""

    def __init__(self) -> None:
        """Create a fresh, isolated session context."""
        self._ctx = SessionContext()

    def register(
        self,
        relation: str,
        schema_columns: Sequence[tuple[str, str]],
        rows: Sequence[Mapping[str, Any]],
    ) -> None:
        """Convert ``rows`` to Arrow batches under the declared schema and register.

        With rows, ``schema_columns`` is the manifest columns the rowset
        carries; without rows it is the declared credential scope, so an empty
        rowset still yields a typed, empty relation.
        """
        unknown = {data_type for _, data_type in schema_columns} - set(_ARROW_TYPES)
        if unknown:
            raise SdmExecutionFailed(
                "undeclared-type",
                f"the rowset carries types outside the published contract: {', '.join(sorted(unknown))}",
            )
        declared_names = {name for name, _ in schema_columns}
        if rows and declared_names - set(rows[0]):
            raise SdmExecutionFailed("rowset-drift", "the rowset lacks a declared schema column")
        names = [name for name, _ in schema_columns]
        arrays = [_convert_column(str(name), str(data_type), rows) for name, data_type in schema_columns]
        if not names:
            raise SdmExecutionFailed("no-columns", "the approved relation carries no readable column")
        table = pa.table(
            {name: array for name, array in zip(names, arrays, strict=True)},
            schema=pa.schema([(name, _ARROW_TYPES[data_type]) for name, data_type in schema_columns]),
        )
        batches = table.to_batches()
        if not batches:  # a zero-row table serializes to no batches; DataFusion refuses those
            batches = [
                pa.RecordBatch.from_arrays(
                    [pa.array([], type=field.type) for field in table.schema], schema=table.schema
                )
            ]
        self._ctx.register_record_batches(relation, [batches])

    def execute(self, statement: str, *, limit_rows: int, deadline: float | None = None) -> EngineResult:
        """Run the approved statement, keeping at most ``limit_rows`` result rows.

        ``limit_rows`` is the caller's row cap plus one: the extra row decides
        the final ``truncated`` flag without reducing any aggregate's input —
        the cap applies to the statement's output only.

        Raises:
            SdmExecutionFailed: ``timeout`` when the deadline passed around
                the collect, ``engine`` when DataFusion refuses the statement.
        """
        if deadline is not None and time.monotonic() > deadline:
            raise SdmExecutionFailed("timeout", "the execution deadline passed before the plan ran")
        try:
            frame = self._ctx.sql(statement)
            if limit_rows is not None:
                frame = frame.head(limit_rows)
            batches = frame.collect()
            if deadline is not None and time.monotonic() > deadline:
                raise SdmExecutionFailed("timeout", "the execution deadline passed while the plan ran")
            fields = list(frame.schema())
            columns = [field.name for field in fields]
            column_types = {
                name: _ENGINE_TYPE_NAMES.get(str(field.type), str(field.type))
                for name, field in zip(columns, fields, strict=True)
            }
            rows = _result_rows(batches, fields)
            return EngineResult(columns=columns, column_types=column_types, rows=rows)
        except SdmExecutionFailed:
            raise
        except Exception as exc:  # noqa: BLE001 — any engine failure fails the whole query
            raise SdmExecutionFailed("engine", f"the approved plan failed in the engine: {_brief(exc)}") from exc

    def close(self) -> None:
        """Drop the session and every batch it held."""
        self._ctx = None  # type: ignore[assignment]


def _convert_column(name: str, data_type: str, rows: Sequence[Mapping[str, Any]]) -> pa.Array:
    """One declared-typed Arrow array, with strict per-value checks."""
    values = [row.get(name) for row in rows]
    arrow_type = _ARROW_TYPES[data_type]
    converted: list[Any]
    if data_type == "BIGINT":
        converted = [_require_int(name, value) for value in values]
    elif data_type == "VARCHAR":
        converted = [_require_str(name, value) for value in values]
    elif data_type == "BOOLEAN":
        converted = [_require_bool(name, value) for value in values]
    else:  # DATE — the contract delivers JSON expression strings
        converted = [_require_date(name, value) for value in values]
    return pa.array(converted, type=arrow_type)


def _require_int(name: str, value: Any) -> int | None:
    """A BIGINT value or None; anything else is a type anomaly."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise SdmExecutionFailed("query-types", f"column '{name}' expects BIGINT")
    return value


def _require_str(name: str, value: Any) -> str | None:
    """A VARCHAR value or None; anything else is a type anomaly."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise SdmExecutionFailed("query-types", f"column '{name}' expects VARCHAR")
    return value


def _require_bool(name: str, value: Any) -> bool | None:
    """A BOOLEAN value or None; anything else is a type anomaly."""
    if value is None:
        return None
    if not isinstance(value, bool):
        raise SdmExecutionFailed("query-types", f"column '{name}' expects BOOLEAN")
    return value


def _require_date(name: str, value: Any) -> date | None:
    """A DATE delivered as an ISO JSON string; anything else is a type anomaly."""
    if value is None:
        return None
    if not isinstance(value, str) or not _ISO_DATE.match(value):
        raise SdmExecutionFailed("query-types", f"column '{name}' expects a DATE string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SdmExecutionFailed("query-types", f"column '{name}' carries an invalid DATE string") from exc


def _result_rows(batches: list[Any], fields: Sequence[Any]) -> list[dict[str, Any]]:
    """Boundary rows: date values render back to ISO strings, everything else passes."""
    rows: list[dict[str, Any]] = []
    date_columns = {field.name for field in fields if str(field.type) == "date32[day]"}
    for batch in batches:
        data = batch.to_pydict()
        for index in range(batch.num_rows):
            row = {name: data[name][index] for name in data}
            for name in date_columns:
                if isinstance(row[name], date):
                    row[name] = row[name].isoformat()
            rows.append(row)
    return rows


def _brief(exc: BaseException) -> str:
    """A short, single-line excerpt of an exception for client-safe messages."""
    return " ".join(str(exc).split())[:200]
