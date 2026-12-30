# SPDX-License-Identifier: Apache-2.0
"""SDM published metric protocol tests."""

import io
import json
import urllib.request
from typing import Any

import pytest
import vs_sdm_02_harness  # noqa: F401
from sdm_connector.api_client import SdmApiClient, SdmContractError, post_sdm_json
from sdm_connector.metric_client import SdmMetricClient


class Credentials:
    kind = "bearer"

    def resolve(self) -> str:
        return "Bearer test-only"


@pytest.mark.parametrize(
    ("kind", "suffix"), [("definition", "aggregate"), ("caliber", "aggregate"), ("derived", "derived")]
)
@pytest.mark.parametrize("sql_only", [False, True])
def test_metric_wire_contract(monkeypatch: pytest.MonkeyPatch, kind: str, suffix: str, sql_only: bool) -> None:
    calls = []

    def send(self: Any, req: urllib.request.Request, timeout: float) -> io.BytesIO:
        calls.append(req.full_url)
        assert req.get_header("Authorization") == "Bearer test-only"
        assert req.data
        raw = req.data
        assert isinstance(raw, (bytes, bytearray))
        body = json.loads(raw)
        assert body.pop("metric" if kind == "derived" else "metrics") == ("m" if kind == "derived" else ["m"])
        assert body == {"dimensions": ["region"], "filters": {"status": "paid"}, "conditions": []}
        return io.BytesIO(b'{"sql":"SELECT ...","columns":["region","m"],"rows":[["x",null]],"row_count":1}')

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", send)
    client = SdmMetricClient(
        "https://sdm.invalid", credential_provider=Credentials(), authorize=lambda path, body: True
    )
    result = client.request(
        kind,
        "m",
        options={"dimensions": ["region"], "filters": {"status": "paid"}, "conditions": []},
        sql_only=sql_only,
    )
    assert calls == ["https://sdm.invalid/v1/metrics/query:" + suffix + (":sql" if sql_only else "")]
    assert result == (
        {"sql": "SELECT ..."} if sql_only else {"columns": ["region", "m"], "rows": [["x", None]], "row_count": 1}
    )


def test_reject_before_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda *_a, **_kw: pytest.fail("unexpected HTTP"))
    client = SdmMetricClient(
        "https://sdm.invalid", credential_provider=Credentials(), authorize=lambda path, body: False
    )
    for options in ({"metric": "override"}, {"time": {"grain": "week"}}, {}):
        with pytest.raises(SdmContractError):
            client.request("derived", "m", options=options)
    with pytest.raises(SdmContractError):
        post_sdm_json("https://sdm.invalid", "/v1/metrics/query:other", "metrics", headers={}, timeout=1, body={})


def test_catalog_page_integrity(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SdmApiClient("https://sdm.invalid", bearer="metadata")
    rows = [
        {"view_id": "v", "code": str(i), "metric_category": "definition", "serving_status": "ready"} for i in range(201)
    ]
    pages = [{"items": rows[:200], "total": 201}, {"items": rows[200:], "total": 201}]

    def read(path: str, stage: str) -> object:
        assert "metric_category=definition_derived" in path and "page_size=200" in path
        return pages[1 if "&page=2&" in path else 0]

    monkeypatch.setattr(client, "request", read)
    assert len(client.metric_references(["v"])["v"]) == 201
    for bad in ({"items": [], "total": 201}, {"items": rows[:1], "total": 201}, {"items": rows[200:], "total": 202}):
        pages[1] = bad
        with pytest.raises(SdmContractError):
            client.metric_references(["v"])


@pytest.mark.parametrize(("category", "prefix"), [("definition", ""), ("caliber", ""), ("derived", "derived/")])
def test_detail_routes(category: str, prefix: str, monkeypatch: pytest.MonkeyPatch) -> None:
    client = SdmApiClient("https://sdm.invalid", bearer="metadata")

    def read(path: str, stage: str) -> object:
        assert path == f"/v1/console/metrics/{prefix}m"
        return {"item": {"code": "m", "name": "total", "expression": "private"}}

    monkeypatch.setattr(client, "request", read)
    assert client.metric_detail(category, "m") == {"code": "m", "name": "total"}
    with pytest.raises(SdmContractError):
        client.metric_detail(category, "../m")


def test_malformed_result_is_not_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def send(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(args[1])
        return {"columns": ["m"], "rows": [[1]], "row_count": 2}

    monkeypatch.setattr("sdm_connector.metric_client.post_sdm_json", send)
    client = SdmMetricClient(
        "https://sdm.invalid", credential_provider=Credentials(), authorize=lambda path, body: True
    )
    with pytest.raises(SdmContractError):
        client.request("derived", "m")
    assert calls == ["/v1/metrics/query:derived"]


def test_metric_revocation_discards_result(monkeypatch: pytest.MonkeyPatch) -> None:
    decisions = iter([True, False])
    client = SdmMetricClient(
        "https://sdm.invalid", credential_provider=Credentials(), authorize=lambda path, body: next(decisions)
    )
    monkeypatch.setattr("sdm_connector.metric_client.post_sdm_json", lambda *args, **kwargs: {"sql": "sensitive"})
    with pytest.raises(SdmContractError, match="revoked"):
        client.request("derived", "m", sql_only=True)
