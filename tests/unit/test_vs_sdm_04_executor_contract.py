# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-04 task 1.1 — the native executor protocol and the zero-read refusals.

The executor must satisfy the native ``QueryExecutor`` protocol unchanged:
native keyword arguments, the native ``QueryResult`` shape and no identity
parameter. Every refusal listed here must leave zero business requests on the
SDM query path — refused plans never reach the source. Two subjects with
different grants, a metadata-only resolution and a credential wider than its
grant pin where identity and enforcement actually live.
"""

from __future__ import annotations

import dataclasses

import pytest
from coa_serve.clients.base import QueryExecutor, QueryResult

# isort: off

# The harness puts deploy/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import (
    ACTIVE_RELEASE,
    CODE,
    DATABASE,
    DETAIL_SQL,
    METADATA_REF,
    METADATA_VALUE,
    NS,
    QUERY_BEARER,
    QUERY_VALUE,
    SRC,
    TABLE,
    QueryFixtureServer,
    build_binding_candidate,
    build_manifest_entry,
    build_rowset,
    make_context,
    make_executor,
)

from sdm_connector.query_executor import (
    ExecutorUnavailable,
    SdmExecutionRefused,
)

pytestmark = pytest.mark.unit


def public_columns() -> frozenset[str]:
    """The manifest's published column names."""
    return frozenset(column["name"] for column in build_manifest_entry("ignored")["columns"])


@pytest.mark.asyncio
async def test_executor_satisfies_native_protocol() -> None:
    """The executor implements the native protocol and returns its result shape."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    executor = make_executor(server, make_context(server.endpoint))
    assert isinstance(executor, QueryExecutor)
    result = await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    assert isinstance(result, QueryResult)
    assert result.engine == "sdm"
    assert result.row_count == 501
    assert result.truncated is False
    assert result.columns == ["materials_name", "copy_cnt", "material_necessity"]
    assert set(result.column_types) == {"materials_name", "copy_cnt", "material_necessity"}
    assert result.rows[0] == {"materials_name": "材料-0001", "copy_cnt": 2, "material_necessity": True}
    assert result.duration_ms >= 0
    assert isinstance(result.sql, str) and result.sql
    assert "item_material_requirement" in result.sql  # the bare logical relation
    assert DATABASE not in result.sql  # catalog qualification rewritten away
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
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_identity_mismatch_refuses_with_zero_business_requests() -> None:
    """A namespace or source that differs from the verified context refuses."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace="other-namespace", data_source_id=SRC)
    assert excused.value.reason == "identity-mismatch"
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(DETAIL_SQL, namespace=NS, data_source_id="other-source")
    assert excused.value.reason == "identity-mismatch"
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_unauthorized_column_refuses_with_zero_business_requests() -> None:
    """A column outside the caller's grant refuses before any read."""
    server = QueryFixtureServer()
    executor = make_executor(server, make_context(server.endpoint))
    with pytest.raises(SdmExecutionRefused) as excused:
        await executor.execute(f"SELECT remark FROM {DATABASE}.{TABLE}", namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "column-not-authorized"
    assert server.business_requests() == []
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
    assert server.business_requests() == []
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
    assert server.business_requests() == []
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
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_two_subjects_get_their_own_grants_over_the_same_sql() -> None:
    """The same SQL text gives each subject exactly its own authorized columns."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    narrow = make_context(server.endpoint, authorized=("id", "materials_id", "materials_name"))
    broad = make_context(server.endpoint, authorized=("id", "materials_id", "materials_name", "copy_cnt"))
    sql = f"SELECT materials_name, copy_cnt FROM {DATABASE}.{TABLE}"
    refused = make_executor(server, narrow)
    allowed = make_executor(server, broad)
    with pytest.raises(SdmExecutionRefused) as excused:
        await refused.execute(sql, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "column-not-authorized"
    result = await allowed.execute(sql, namespace=NS, data_source_id=SRC)
    assert result.row_count == 501
    assert set(result.column_types) == {"materials_name", "copy_cnt"}
    server.close()


@pytest.mark.asyncio
async def test_each_subject_sends_only_its_own_query_credential() -> None:
    """The executor hands the page reader the context's own bearer value."""
    from sdm_connector.query_client import SdmQueryClient
    from sdm_connector.query_executor import RequestBudget, SdmQueryExecutor, SingleModelPolicy, TrustedQueryContext
    from sdm_connector.sql_engine import LocalSqlEngine
    from vs_sdm_04_harness import build_binding, make_protocol_reader

    other_bearer = "Bearer query-credential-other-subject"
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    context = TrustedQueryContext(
        subject="user-two",
        namespace_id=NS,
        source_id=SRC,
        authorized_columns=frozenset({"id", "materials_id", "materials_name"}),
        credential_scope_columns=frozenset({"id", "materials_id", "materials_name"}),
        query_bearer=other_bearer,
        snapshot_basis="batch-2026-12-26",
        authorization_probe=lambda: None,
        budget=RequestBudget(wall_clock_seconds=60.0),
    )
    policy = SingleModelPolicy(
        binding=build_binding(server.endpoint),
        manifest_entry=build_manifest_entry(server.endpoint),
        protocol_reader=make_protocol_reader(server),
        binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
        activation_reader=lambda: ACTIVE_RELEASE,
    )
    captured: list[str] = []

    def factory(bearer: str) -> SdmQueryClient:
        captured.append(bearer)
        return SdmQueryClient(server.endpoint, bearer=bearer, timeout=10.0)

    executor = SdmQueryExecutor(
        context=context,
        policy=policy,
        page_reader_factory=factory,
        session_factory=LocalSqlEngine,
    )
    await executor.execute(
        "SELECT materials_name FROM sdm_gz.item_material_requirement",
        namespace=NS,
        data_source_id=SRC,
        max_rows=1000,
        timeout_seconds=30,
    )
    assert captured == [other_bearer]
    assert all(request["authorization"] == other_bearer for request in server.business_requests())
    assert other_bearer != QUERY_BEARER
    server.close()


@pytest.mark.asyncio
async def test_metadata_credential_never_reaches_the_query_path() -> None:
    """Protocol reads resolve the metadata ref only; pages carry the query bearer."""
    server = QueryFixtureServer()
    server.httpd.rows = build_rowset(501)
    resolutions: list[str] = []
    executor = make_executor(server, make_context(server.endpoint), resolutions=resolutions)
    await executor.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC, max_rows=1000, timeout_seconds=30)
    health = await executor.health_check()
    assert health["ok"] is True
    assert health["model"] == CODE
    assert resolutions == [METADATA_REF, METADATA_REF]  # approve + health, never the query ref
    assert all(request["authorization"] == QUERY_BEARER for request in server.business_requests())
    for request in server.served_paths():
        assert METADATA_VALUE not in request["authorization"]
        assert QUERY_VALUE not in str(request["params"])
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
    assert server.business_requests() == []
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
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_scope_and_basis_gaps_refuse() -> None:
    """No columns, no order key in scope and no snapshot basis all refuse."""
    server = QueryFixtureServer()
    empty = make_context(server.endpoint, authorized=(), scope=())
    with pytest.raises(SdmExecutionRefused) as excused:
        await make_executor(server, empty).execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "no-authorized-columns"
    context = dataclasses.replace(make_context(server.endpoint), snapshot_basis="")
    with pytest.raises(SdmExecutionRefused) as excused:
        await make_executor(server, context).execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    assert excused.value.reason == "no-snapshot-basis"
    hub = dataclasses.replace(make_context(server.endpoint, authorized=("materials_name",), scope=("materials_name",)))
    with pytest.raises(SdmExecutionRefused) as excused:
        await make_executor(server, hub).execute(
            "SELECT materials_name FROM sdm_gz.item_material_requirement", namespace=NS, data_source_id=SRC
        )
    assert excused.value.reason == "order-key-out-of-scope"
    assert server.business_requests() == []
    server.close()


@pytest.mark.asyncio
async def test_health_check_never_raises() -> None:
    """Health reports the live protocol, a broken reader and the closed state."""
    from sdm_connector.query_executor import SdmQueryExecutor, SingleModelPolicy
    from vs_sdm_04_harness import (
        build_binding,
        build_binding_candidate,
        make_page_reader_factory,
        make_protocol_reader,
    )

    server = QueryFixtureServer()
    broken = SdmQueryExecutor(
        context=make_context(server.endpoint),
        policy=SingleModelPolicy(
            binding=build_binding(server.endpoint),
            manifest_entry=build_manifest_entry(server.endpoint),
            protocol_reader=make_protocol_reader(server),
            binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
            activation_reader=lambda: ACTIVE_RELEASE,
        ),
        page_reader_factory=make_page_reader_factory(server),
        session_factory=lambda: None,
        health_reader=lambda: (_ for _ in ()).throw(RuntimeError("protocol store down")),
    )
    assert await broken.health_check() == {"ok": False, "reason": "protocol store down"}
    unconfigured = SdmQueryExecutor(
        context=make_context(server.endpoint),
        policy=SingleModelPolicy(
            binding=build_binding(server.endpoint),
            manifest_entry=build_manifest_entry(server.endpoint),
            protocol_reader=make_protocol_reader(server),
            binding_candidate=build_binding_candidate(build_manifest_entry(server.endpoint)),
            activation_reader=lambda: ACTIVE_RELEASE,
        ),
        page_reader_factory=make_page_reader_factory(server),
        session_factory=lambda: None,
    )
    assert await unconfigured.health_check() == {"ok": False, "reason": "health-unconfigured"}
    await broken.close()
    assert await broken.health_check() == {"ok": False, "reason": "closed"}
    with pytest.raises(ExecutorUnavailable):
        await broken.execute(DETAIL_SQL, namespace=NS, data_source_id=SRC)
    server.close()
