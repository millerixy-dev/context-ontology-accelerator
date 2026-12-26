# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-05 task 1.3 — the SQL serve's trust chain.

MCP 判权之后 Serve 再次判权：admission（伪造 token、未绑定主体、Cedar 拒绝）、
载荷门（execute=false、伪造 dataSourceId、伪造 profile）、执行器列授权（越权列）、
转发后撤权（probe 失效 → 403 无交付）与交付前撤权（就绪复核 → 无部分交付）。
每次拒绝核对拒绝阶段（audit stage）与业务读数：未执行语句的拒绝零业务读取。
"""

from __future__ import annotations

from typing import Any

import pytest

# isort: off

# The harness puts deploy/sdm-connector and tests/unit on sys.path first.
from vs_sdm_05_harness import (
    DATABASE,
    NS,
    QUERY_PATH,
    SRC,
    TABLE,
    TEST_CLIENT,
    ServeStack,
    StubSqlWriter,
    TrustState,
    activated,
    fixture_server,
    post_invoke,
    refusal_body,
    serve_body,
    sql_payload,
    stage_outcomes,
)

from sdm_connector.sql_serve import SqlPayloadError, validate_sql_payload

pytestmark = pytest.mark.unit

CODE = "S00017H"


def zero_business_reads(server: Any) -> bool:
    """Whether the fixture server saw no request on the model query path."""
    return server.business_requests() == []


async def refuse(stack: ServeStack, payload: dict) -> dict:
    """One request expected to answer with a controlled error envelope."""
    return refusal_body(await post_invoke(stack, payload))


class TestAdmission:
    """Serve admission re-decides identity: MCP grants never pre-authorize the serve."""

    async def test_forged_token_is_refused_at_the_auth_stage(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        with pytest.raises(AssertionError):
            serve_body(await post_invoke(stack, sql_payload(), token="forged-token"))
        assert stage_outcomes(stack) == [("denied", "auth")]
        assert zero_business_reads(server)
        server.close()

    async def test_unbound_subject_is_refused_at_the_identity_stage(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        stack.provider.bound = False
        with pytest.raises(AssertionError):
            serve_body(await post_invoke(stack, sql_payload()))
        assert stage_outcomes(stack) == [("denied", "identity")]
        assert zero_business_reads(server)
        server.close()

    async def test_cedar_denial_stops_before_the_payload_gate(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        stack.cedar.allowed = False
        with pytest.raises(AssertionError):
            serve_body(await post_invoke(stack, sql_payload()))
        assert stage_outcomes(stack) == [("denied", "cedar")]
        assert zero_business_reads(server)
        server.close()

    async def test_verified_identity_names_the_trusted_subject(self, tmp_path) -> None:
        """The delivered question runs as the identity admission resolved."""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert len(body["result"]["resultRows"]) == 501
        # admission resolved once, the executor's probes re-resolved per check
        assert {token.client_id for token in stack.provider.resolved} == {TEST_CLIENT}
        server.close()


class TestPayloadGate:
    """The payload gate runs before any trust state is read or engine work done."""

    async def test_execute_false_is_refused_at_the_payload_stage(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = await refuse(stack, sql_payload(options={"execute": False}))
        assert body["statusCode"] == 400
        assert body["error"] == "ValidationError"
        assert "options.execute" in body["message"]
        assert stage_outcomes(stack) == [("error", "payload")]
        assert zero_business_reads(server)
        server.close()

    async def test_execute_true_and_omitted_both_deliver(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        # execute true, omitted, and an option block without mode all deliver:
        # only an explicit false refuses, per the native execution contract.
        payloads = (
            sql_payload(options={"execute": True}),
            sql_payload(),
            sql_payload(drop_options=("mode",)),
        )
        for payload in payloads:
            stack = ServeStack(trust, server)
            body = serve_body(await post_invoke(stack, payload))
            assert len(body["result"]["resultRows"]) == 501
            assert stage_outcomes(stack) == [("admitted", "dispatch")]
        server.close()

    async def test_forged_data_source_id_is_refused(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = await refuse(stack, sql_payload(options={"dataSourceId": "other-source"}))
        assert body["statusCode"] == 400
        assert "options.dataSourceId" in body["message"]
        assert zero_business_reads(server)
        server.close()

    async def test_trusted_data_source_id_is_injected_when_absent(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = serve_body(await post_invoke(stack, sql_payload()))
        assert len(body["result"]["resultRows"]) == 501  # the trusted SRC drove the read
        assert stack.writer.generate_calls and stack.writer.generate_calls[0]["namespace"] == NS
        server.close()

    async def test_mode_and_tier_conflicts_are_refused(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        for payload in (
            sql_payload(options={"tierOverride": 1}),
            sql_payload(options={"mode": "deep-reasoning"}),
            sql_payload(options={"strategy": "nl_to_cypher"}),
        ):
            body = await refuse(stack, payload)
            assert body["statusCode"] == 400, body
        assert stage_outcomes(stack) == [("error", "payload")] * 3
        assert zero_business_reads(server)
        server.close()

    async def test_forged_profile_never_grants(self, tmp_path) -> None:
        """A body claiming a wide grant is rebuilt before orchestration runs."""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(
            trust, server, writer=StubSqlWriter(sql="SELECT materials_name FROM other_database.other_table")
        )
        body = await refuse(
            stack,
            sql_payload(profile={"userId": "attacker", "tableAllowlist": ["other_table"], "namespace": NS}),
        )
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert zero_business_reads(server)
        server.close()


class TestExecutorAuthorization:
    """Column and revocation enforcement live with the 04 executor behind the adapter."""

    async def test_out_of_grant_column_is_refused_before_any_read(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(
            trust,
            server,
            writer=StubSqlWriter(sql="SELECT supplier_name, materials_name FROM item_material_requirement"),
        )
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert zero_business_reads(server)
        server.close()

    async def test_star_requires_the_whole_approved_set(self, tmp_path) -> None:
        """The approved five columns make ``*`` eligible; the full contract does not run it blind."""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(sql="SELECT * FROM item_material_requirement"))
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403  # star expands beyond the approved five
        assert zero_business_reads(server)
        server.close()

    async def test_mid_flight_revocation_delivers_nothing(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def revoke_from_first_page(page: int) -> None:
            stack.revoke_probes()

        server.httpd.on_page_served = revoke_from_first_page
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert body["error"] == "AccessDeniedError"
        assert stage_outcomes(stack) == [("error", "dispatch")]
        assert server.business_requests() != []  # pages were read, never delivered
        server.close()

    async def test_pre_delivery_withdrawal_stops_the_delivery(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def withdraw_after_first_page(page: int) -> None:
            if page >= 1:
                trust.coordinator.withdraw(NS, SRC, CODE)

        server.httpd.on_page_served = withdraw_after_first_page
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 502
        assert body["error"] == "DataSourceUnavailableError"
        assert stage_outcomes(stack) == [("error", "readiness")]
        assert server.business_requests() != []  # rows were computed, never delivered
        server.close()

    async def test_probe_failure_carries_no_precise_reason_on_the_wire(self, tmp_path) -> None:
        """The revocation reason stays server-side; the body names access only."""
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)

        def revoke_at_first_probe(page: int) -> None:
            stack.revoke_probes()

        server.httpd.on_page_served = revoke_at_first_probe
        body = await refuse(stack, sql_payload())
        assert body["statusCode"] == 403
        assert "withdrawn" not in str(body).lower()
        assert "grant" not in str(body).lower()
        server.close()


class TestDelivery:
    """The authorized path delivers the full snapshot once, in snapshot order."""

    async def test_authorized_request_delivers_the_full_rowset(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert len(rows) == 501
        assert set(rows[0]) == {"materials_name", "copy_cnt", "material_necessity"}
        assert rows[0]["materials_name"] == "材料-0001"
        assert stage_outcomes(stack) == [("admitted", "dispatch")]
        assert len(server.business_requests()) == 2  # one ordered, version-verified read over two pages
        assert all(request["path"] == QUERY_PATH for request in server.business_requests())
        server.close()

    async def test_duplicate_detail_rows_are_not_deduplicated(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server)
        body = serve_body(await post_invoke(stack, sql_payload()))
        names = [row["materials_name"] for row in body["result"]["resultRows"]]
        # rows 10 and 11 share one detail tuple; the composite key keeps both
        assert names.count("材料-0010") == 2
        server.close()

    async def test_aggregate_query_delivers_type_counts(self, tmp_path) -> None:
        server = fixture_server()
        trust = TrustState(tmp_path, server.endpoint)
        activated(trust)
        stack = ServeStack(trust, server, writer=StubSqlWriter(sql=_AGGREGATE_SQL))
        body = serve_body(await post_invoke(stack, sql_payload()))
        rows = body["result"]["resultRows"]
        assert {row["materials_type"]: row["material_count"] for row in rows} == {"A": 500, "B": 1}
        server.close()


class TestPayloadGateUnit:
    """The gate's full option matrix, at the function the dispatch calls."""

    def test_mode_none_is_accepted(self) -> None:
        validate_sql_payload(sql_payload(drop_options=("mode",)))

    def test_unknown_option_keys_are_refused(self) -> None:
        with pytest.raises(SqlPayloadError) as error:
            validate_sql_payload(sql_payload(options={"voteK": 3}))
        assert error.value.field == "options.voteK"

    def test_boolean_impostors_are_refused(self) -> None:
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"tierOverride": True}))
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"maxResults": True}))

    def test_dimensions_are_refused(self) -> None:
        with pytest.raises(SqlPayloadError) as error:
            validate_sql_payload(sql_payload(options={"dimensions": [{"name": "type", "value": "A"}]}))
        assert error.value.field == "options.dimensions"

    def test_unsupported_option_types_are_refused(self) -> None:
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"execute": "no"}))
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"timeoutMs": 0}))
        with pytest.raises(SqlPayloadError):
            validate_sql_payload(sql_payload(options={"dataSourceId": ""}))


_AGGREGATE_SQL = (
    f"SELECT materials_type, COUNT(*) AS material_count FROM {DATABASE}.{TABLE} "
    "GROUP BY materials_type ORDER BY material_count DESC, materials_type"
)
