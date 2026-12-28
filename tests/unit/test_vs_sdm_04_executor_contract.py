# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 1.1 — the native executor protocol and the zero-read refusals.

The executor must satisfy the native ``QueryExecutor`` protocol unchanged:
native keyword arguments, the native ``QueryResult`` shape and no identity
parameter. Every refusal listed here must leave zero business requests —
no rowset read and no SQL submission for refused plans. Two subjects with
different grants, a metadata-only resolution and a credential wider than its
grant pin where identity and enforcement actually live.
"""

from __future__ import annotations

import dataclasses

import pytest
from coa_serve.clients.base import QueryResult

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    ACTIVE_RELEASE,
    CODE,
    DATABASE,
    DETAIL_COLUMNS,
    DETAIL_SQL,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    QUERY_BEARER,
    QUERY_PATH,
    QUERY_VALUE,
    SRC,
    TABLE,
    SqlFixtureService,
    QueryFixtureServer,
    build_binding_candidate,
    build_manifest_entry,
    build_rowset,
    make_context,
    make_executor,
    make_protocol_reader,
    make_sql_client,
    sql_envelope,
)

from sdm_connector.query_executor import (
    ExecutorUnavailable,
    SdmExecutionRefused,
)
from sdm_connector.sql_pushdown import SdmPushdownEngine

pytestmark = pytest.mark.unit


def public_columns() -> frozenset[str]:
    """The manifest's published column names."""
    return frozenset(column["name"] for column in build_manifest_entry("ignored")["columns"])


def detail_rows(rows: int) -> list[dict[str, str]]:
    """The canned SDM detail projection for ``rows`` snapshot rows."""
    return [{column: row[column] for column in DETAIL_COLUMNS} for row in build_rowset(rows)]


def attach_detail_service(server: QueryFixtureServer, *, rows: int = 501) -> SqlFixtureService:
    """A canned SQL service answering the standard detail projection."""
    service = SqlFixtureService()
    types = {DETAIL_COLUMNS[0]: "Utf8", DETAIL_COLUMNS[1]: "Int64", DETAIL_COLUMNS[2]: "Boolean"}
    service.respond_default(200, sql_envelope(DETAIL_COLUMNS, detail_rows(rows), types=types))
    service.attach(server)
    return service


@pytest.mark.asyncio
async def test_executor_satisfies_native_protocol() -> None:
    """The executor implements the native protocol and returns its result shape."""
    server = QueryFixtureServer()
    service = attach_detail_service(server, rows=501)
    executor = make_executor(server, make_context(server.endpoint))
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert isinstance(result, QueryResult)
    assert result.engine == "sdm"
    assert result.row_count == 501
    assert result.truncated is False
    assert result.columns == list(DETAIL_COLUMNS)
    assert set(result.column_types) == set(DETAIL_COLUMNS)
    assert result.rows[0] == {"materials_name": "材料-0001", "copy_cnt": 2, "material_necessity": True}
    assert result.duration_ms >= 0
    assert isinstance(result.sql, str) and result.sql
    assert "item_material_requirement" in result.sql  # the bare logical relation
    assert DATABASE not in result.sql  # catalog qualification rewritten away
    assert len(service.requests) == 1  # the whole plan went to the SQL service once
    assert server.business_requests() == []  # the rowset path was never read
    server.close()


@pytest.mark.asyncio
async def test_native_argument_bounds_are_enforced() -> None:
    """Timeout and row bounds reject before any protocol read."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    for kwargs in (
        {"timeout_seconds": 0},
        {"timeout_seconds": 301},
        {"timeout_seconds": True},
        {"max_rows": 0},
        {"max_rows": 100_001},
        {"max_rows": True},
    ):
        with pytest.raises(ValueError):
            await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, **kwargs)
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_identity_mismatch_refuses_with_zero_business_requests() -> None:
    """A namespace or source that differs from the verified context refuses."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace="other-namespace", data_source_id=SRC)
    assert excused.value.reason == "identity-mismatch"
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id="other-source")
    assert excused.value.reason == "identity-mismatch"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_unauthorized_column_refuses_with_zero_business_requests() -> None:
    """A column outside the caller's grant refuses before any read."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(f"SELECT remark FROM {DATABASE}.{TABLE}", namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "column-not-authorized"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_cross_source_and_constructs_refuse_with_zero_business_requests() -> None:
    """Another table, CTEs, subqueries and multi-statements all refuse."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    cases = [
        ("SELECT id FROM other_db.other_table", "relation-scope"),
        (f"WITH cte AS (SELECT id FROM {DATABASE}.{TABLE}) SELECT id FROM cte", "unsupported-construct"),
        (
            f"SELECT id FROM {DATABASE}.{TABLE} WHERE id IN (SELECT id FROM {DATABASE}.{TABLE})",
            "unsupported-construct",
        ),
        (f"SELECT id FROM {DATABASE}.{TABLE}; SELECT 1", "multi-statement"),
        (f"DELETE FROM {DATABASE}.{TABLE}", "not-a-select"),
        ("", "unparseable"),
    ]
    for sql, reason in cases:
        with pytest.raises(SdmExecutionRefused) as excused:
            await executor.execute(sql, namespace=NS, data_source_id=SRC)
        assert excused.value.reason == reason, sql
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_external_function_refuses_with_zero_business_requests() -> None:
    """Functions outside the approved subset refuse before any read."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    for sql in (
        f"SELECT read_csv_auto('/etc/passwd') FROM {DATABASE}.{TABLE}",
        f"SELECT upper(materials_name) FROM {DATABASE}.{TABLE} WHERE current_date > DATE '2026-01-01'",
    ):
        with pytest.raises(SdmExecutionRefused) as excused:
            await executor.execute(sql, namespace=NS, data_source_id=SRC)
        assert excused.value.reason == "external-function"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_transformed_plan_drift_refuses_with_zero_business_requests() -> None:
    """A final plan that changed the referenced column set refuses unread."""
    import sqlglot
    from sdm_connector.query_executor import SingleModelPolicy
    from vs_sdm_04_harness import build_binding

    server = QueryFixtureServer()
    policy = SingleModelPolicy(
        binding=build_binding(server.endpoint),
        manifest_entry=build_manifest_entry(server.endpoint),
        protocol_reader=lambda: {"apiProtocol": {}},
        binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
        activation_reader=lambda: ACTIVE_RELEASE,
    )
    tree = sqlglot.parse_one("SELECT id FROM item_material_requirement", read="postgres")
    with pytest.raises(SdmExecutionRefused) as excused:
        policy._finalize(tree, frozenset({"id", "copy_cnt"}))
    assert excused.value.reason == "plan-transform-broke"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_two_subjects_get_their_own_grants_over_the_same_sql() -> None:
    """The same SQL text gives each subject exactly its own authorized columns."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    broad_sql = f"SELECT materials_name, copy_cnt FROM {DATABASE}.{TABLE}"
    service.respond_for(
        f"SELECT materials_name FROM {CODE}",
        sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]),
    )
    service.respond_for(
        f"SELECT materials_name, copy_cnt FROM {CODE}",
        sql_envelope(("materials_name", "copy_cnt"), [{"materials_name": "材料-0001", "copy_cnt": 2}]),
    )
    service.attach(server)
    narrow = make_context(server.endpoint, authorized=("id", "materials_id", "materials_name"))
    broad = make_context(server.endpoint, authorized=("id", "materials_id", "materials_name", "copy_cnt"))
    refused = make_executor(server, narrow)
    allowed = make_executor(server, broad)
    with pytest.raises(SdmExecutionRefused) as excused:
        await refused.execute(broad_sql, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "column-not-authorized"
    result = await allowed.execute(broad_sql, namespace=NS, data_source_id=SRC)
    assert result.row_count == 1
    assert set(result.column_types) == {"materials_name", "copy_cnt"}
    assert len(service.requests) == 1  # only the authorized subject reached the service
    server.close()


@pytest.mark.asyncio
async def test_each_subject_sends_only_its_own_query_credential() -> None:
    """Each subject's submission carries exactly that subject's own credential."""
    server = QueryFixtureServer()
    service = SqlFixtureService()
    service.respond_default(200, sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}]))
    service.attach(server)
    first_value = "query-credential-subject-one"
    second_value = "query-credential-subject-two"
    first = make_executor(
        server,
        make_context(server.endpoint),
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server, value=first_value)),
    )
    second = make_executor(
        server,
        make_context(server.endpoint),
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server, value=second_value)),
    )
    sql = "SELECT materials_name FROM sdm_gz.item_material_requirement"
    await first.execute(sql, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    await second.execute(sql, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    submissions = server.sql_requests()
    assert [request["authorization"] for request in submissions] == [f"Bearer {first_value}", f"Bearer {second_value}"]
    assert first_value != QUERY_VALUE and second_value != QUERY_VALUE  # no shared default credential
    server.close()


@pytest.mark.asyncio
async def test_metadata_credential_never_reaches_the_query_path() -> None:
    """Protocol reads resolve the metadata ref only; submissions carry the query credential."""
    server = QueryFixtureServer()
    attach_detail_service(server, rows=1)
    resolutions: list[str] = []
    executor = make_executor(server, make_context(server.endpoint), resolutions=resolutions)
    await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    health = await executor.health_check()
    assert health["ok"] is True
    assert health["model"] == CODE
    assert resolutions == [METADATA_REF, METADATA_REF]  # approve + health, never the query ref
    assert all(request["authorization"] == QUERY_BEARER for request in server.sql_requests())
    for request in server.served_paths():
        assert METADATA_VALUE not in request["authorization"]
        assert QUERY_VALUE not in str(request.get("params"))
    server.close()


@pytest.mark.asyncio
async def test_wider_credential_than_grant_refuses() -> None:
    """A credential reaching more columns than the grant refuses enforcement."""
    server = QueryFixtureServer()
    context = make_context(server.endpoint, authorized=("id", "materials_name"), scope=tuple(public_columns()))
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "credential-cannot-enforce-scope"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_credential_outside_published_contract_refuses() -> None:
    """A credential reaching columns the contract does not publish refuses."""
    server = QueryFixtureServer()
    context = make_context(server.endpoint, authorized=("id",), scope=("id", "s3cret_internal"))
    executor = make_executor(server, context)
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute("SELECT id FROM sdm_gz.item_material_requirement", namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "credential-scope-out-of-contract"
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_scope_and_basis_gaps_refuse() -> None:
    """No columns and no snapshot basis refuse; paging order keys no longer gate SQL."""
    server = QueryFixtureServer()
    service = attach_detail_service(server, rows=1)
    empty = make_context(server.endpoint, authorized=(), scope=())
    with pytest.raises(SdmExecutionRefused) as excused:
        await make_executor(server, empty).execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "no-authorized-columns"
    context = dataclasses.replace(make_context(server.endpoint), snapshot_basis="")
    with pytest.raises(SdmExecutionRefused) as excused:
        await make_executor(server, context).execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "no-snapshot-basis"
    hub = make_context(server.endpoint, authorized=("materials_name",), scope=("materials_name",))
    service.respond_for(
        f"SELECT materials_name FROM {CODE}",
        sql_envelope(("materials_name",), [{"materials_name": "材料-0001"}], types={"materials_name": "Utf8"}),
    )
    result = await make_executor(server, hub).execute(
        "SELECT materials_name FROM sdm_gz.item_material_requirement", namespace=NS, data_source_id=SRC
    )
    assert result.row_count == 1  # a qualified SQL plan runs without any declared sort key
    assert len(service.requests) == 1  # the hub subject's plan was submitted like any other
    server.close()


@pytest.mark.asyncio
async def test_a_missing_frozen_plan_refuses_before_any_submission() -> None:
    """A plan without a frozen logical plan refuses before the backend sees it (task 2.1)."""
    from sdm_connector.query_executor import ApprovedPlan

    server = QueryFixtureServer()
    service = attach_detail_service(server, rows=1)

    class UnfrozenPolicy:
        def approve(self, statement: str, params: object, max_rows: int, context: object) -> ApprovedPlan:
            return ApprovedPlan(
                statement=statement,
                relation=TABLE,
                model_code=CODE,
                published_version="v3",
                checksum="",
                query_path=QUERY_PATH,
                snapshot_basis="batch-2026-12-26",
                referenced_columns=frozenset(DETAIL_COLUMNS),
                max_rows=max_rows,
            )

    executor = make_executor(server, make_context(server.endpoint), manifest_entry=None)
    executor._policy = UnfrozenPolicy()
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000)
    assert excused.value.reason == "execution-plan-missing"
    assert service.requests == []  # the backend was never constructed or contacted
    server.close()


@pytest.mark.asyncio
async def test_an_executor_without_a_backend_never_starts() -> None:
    """An executor built without a backend factory refuses construction (task 2.1)."""
    from sdm_connector.query_executor import SdmQueryExecutor, SingleModelPolicy
    from vs_sdm_04_harness import build_binding

    server = QueryFixtureServer()
    context = make_context(server.endpoint)
    policy = SingleModelPolicy(
        binding=build_binding(server.endpoint),
        manifest_entry=build_manifest_entry(server.endpoint),
        protocol_reader=make_protocol_reader(server),
        binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
        activation_reader=lambda: ACTIVE_RELEASE,
    )
    with pytest.raises(ValueError, match="backend"):
        SdmQueryExecutor(context=context, policy=policy, backend_factory=None)  # type: ignore[arg-type]
    assert server.served_paths() == []
    server.close()


@pytest.mark.asyncio
async def test_health_check_never_raises() -> None:
    """Health reports the live protocol, a broken reader and the closed state."""
    from sdm_connector.query_executor import SdmQueryExecutor, SingleModelPolicy
    from vs_sdm_04_harness import build_binding

    def build_policy(server: QueryFixtureServer) -> SingleModelPolicy:
        return SingleModelPolicy(
            binding=build_binding(server.endpoint),
            manifest_entry=build_manifest_entry(server.endpoint),
            protocol_reader=make_protocol_reader(server),
            binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
            activation_reader=lambda: ACTIVE_RELEASE,
        )

    server = QueryFixtureServer()
    broken = SdmQueryExecutor(
        context=make_context(server.endpoint),
        policy=build_policy(server),
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server)),
        health_reader=lambda: (_ for _ in ()).throw(RuntimeError("protocol store down")),
    )
    assert await broken.health_check() == {"ok": False, "reason": "protocol store down"}
    unconfigured = SdmQueryExecutor(
        context=make_context(server.endpoint),
        policy=build_policy(server),
        backend_factory=lambda: SdmPushdownEngine(client=make_sql_client(server)),
        health_reader=None,
    )
    assert await unconfigured.health_check() == {"ok": False, "reason": "health-unconfigured"}
    await broken.close()
    assert await broken.health_check() == {"ok": False, "reason": "closed"}
    with pytest.raises(ExecutorUnavailable):
        await broken.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    server.close()
