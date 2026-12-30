# SPDX-License-Identifier: Apache-2.0
"""Service token renewal and published metadata access."""

import json
from pathlib import Path

import pytest
import vs_sdm_02_harness  # noqa: F401
from sdm_connector.api_client import SdmApiClient
from sdm_connector.credentials import CredentialResolutionError, SdmCredentialResolver
from sdm_connector.metadata_connector import SdmMetadataConnector
from sdm_connector.service_token import ServiceTokenProvider
from sdm_connector.version_manifest import VersionManifest
from vs_sdm_02_harness import DATABASE, NS, SRC, FixtureServer


def test_renewal_rotation_and_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"service": {"ak": "apk_test", "sk": "sk_first"}}))
    resolver = SdmCredentialResolver(environ={"SDM_API_KEYS_FILE": str(path)})
    provider = ServiceTokenProvider("https://sdm.invalid", resolver, "service")
    clock = [100.0]
    monkeypatch.setattr("sdm_connector.service_token.time.monotonic", lambda: clock[0])
    calls = []

    def exchange(endpoint, route, stage, **kwargs):
        assert endpoint == "https://sdm.invalid" and route == "/v1/auth/token"
        assert kwargs["headers"] == {}
        calls.append(kwargs["body"])
        return {"code": 200, "data": {"token": "t" + str(len(calls)), "token_type": "Bearer", "expires_in": 7200}}

    monkeypatch.setattr("sdm_connector.service_token.post_sdm_json", exchange)
    assert provider.resolve() == provider.resolve() == "Bearer t1"
    clock[0] += 7141
    assert provider.resolve() == "Bearer t2"
    path.write_text(json.dumps({"service": {"ak": "apk_test", "sk": "sk_second"}}))
    assert provider.resolve() == "Bearer t3"
    assert calls == [{"accessKey": "sk_first"}, {"accessKey": "sk_first"}, {"accessKey": "sk_second"}]
    path.unlink()
    with pytest.raises(CredentialResolutionError):
        provider.resolve()


def test_published_metadata_keeps_identity(tmp_path: Path) -> None:
    server = FixtureServer()
    try:
        fixture = Path(__file__).resolve().parents[2] / "deploy/shared/sdm-connector/fixtures/s00017g_live_envelope"
        code = "item_impl_detail"
        view_id = "S00017G"
        for suffix in ("api-protocol", "detail", "outputs", "inputs", "relations"):
            payload = json.loads((fixture / (suffix.replace("-", "_") + ".json")).read_text())
            if suffix == "detail":
                payload = {"item": payload["item"]["asset"]}
            server.routes[f"/v1/views/{code}" + ("/" + suffix if suffix != "detail" else "")] = (200, payload)
        client = SdmApiClient(server.endpoint, bearer=lambda: "Bearer service", published_model_codes={view_id: code})
        result = SdmMetadataConnector(
            client, VersionManifest(tmp_path / "manifest.json"), database=DATABASE
        ).discover_models(
            model_codes=[view_id], namespace_id=NS, source_id=SRC, table_filter="", table_exclude_filter=""
        )
        assert len(result.tables) == 1
        assert all(req["path"].startswith("/v1/views/") for req in server.served_paths())
    finally:
        server.close()


@pytest.mark.parametrize(
    "result",
    [
        {"code": 401},
        {"code": 200, "data": {}},
        {"code": 200, "data": {"token": "secret", "expires_in": 0, "token_type": "Bearer"}},
        {"code": 200, "data": {"token": "secret", "expires_in": 7200, "token_type": "other"}},
    ],
)
def test_invalid_exchange_rejects(result, monkeypatch: pytest.MonkeyPatch) -> None:
    resolver = SdmCredentialResolver(environ={"SDM_CREDENTIAL_SERVICE": "sk_test"})
    monkeypatch.setattr("sdm_connector.service_token.post_sdm_json", lambda *args, **kwargs: result)
    with pytest.raises(CredentialResolutionError) as error:
        ServiceTokenProvider("https://sdm.invalid", resolver, "service").resolve()
    assert "secret" not in str(error.value)
