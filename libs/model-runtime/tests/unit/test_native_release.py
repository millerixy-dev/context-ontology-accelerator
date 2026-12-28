# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixed-response acceptance for the native release reader.

Every body mirrors the camelCase shapes the native version API returns
(``versions/router.py`` and ``ontology-graph.smithy``); the download is served
by an ``httpx.MockTransport``. The pinned manifest digest was verified once
against the real ``coa_ontology.versions.snapshot.dumps`` serialization.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from coa_model_runtime.native_release import (
    NativeOntologyRelease,
    NativeOntologyReleaseUnavailable,
    read_native_ontology_release,
)

NAMESPACE_ID = "5f0ad9c1-3f6e-4a2e-9c3b-7d8e1f2a4b5c"
INSTANCE_ID = "serve-instance-1"
ONTOLOGY_ID = "http://coa.local/pc#"
ALLOWED_ORIGIN = "http://artifacts.local:9000"
DOWNLOAD_URL = f"{ALLOWED_ORIGIN}/coa-artifacts/ns/000002/ontology.ttl?X-Amz-Signature=presigned"
ONTOLOGY_TTL = b"@prefix pc: <http://coa.local/pc#> .\npc:Order a pc:Class .\n"
TTL_SHA256 = "7c3c11f5ab968d6d43fab911cc9850f27340edc4a14fc45c5e7d28c7783a0717"
EXPECTED_MANIFEST_SHA256 = "01eae902c7394b8c84c52d2c9e7085c797d8c5d30635d71a95fa2cbe319008a7"


class FakeApi:
    """Replays fixed native bodies through the three read endpoints and records the calls."""

    def __init__(
        self,
        listing: dict[str, Any],
        version: dict[str, Any],
        deployment: dict[str, Any],
        later_listings: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._listing = listing
        self._later_listings = later_listings or []
        self._version = version
        self._deployment = deployment
        self._error = error
        self._listed_once = False
        self.calls: list[str] = []

    def list_versions(self, namespace_id: str) -> dict[str, Any]:
        self.calls.append("list_versions")
        if self._error is not None:
            raise self._error
        if not self._listed_once:
            self._listed_once = True
            return self._listing
        return self._later_listings.pop(0) if self._later_listings else self._listing

    def get_deployment(self, namespace_id: str, deployment_id: str) -> dict[str, Any]:
        self.calls.append("get_deployment")
        if self._error is not None:
            raise self._error
        return self._deployment

    def get_version(self, namespace_id: str, version: int) -> dict[str, Any]:
        self.calls.append("get_version")
        if self._error is not None:
            raise self._error
        return self._version


class ArtifactServer:
    """Serves fixed presigned-download responses and records every request."""

    def __init__(self, responses: list[Any]) -> None:
        self._responses = responses
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            item = self._responses[0] if len(self._responses) == 1 else self._responses.pop(0)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, httpx.Response):
                return item
            return httpx.Response(200, content=item)

        return httpx.MockTransport(handler)

    @property
    def download_count(self) -> int:
        return len(self.requests)


def deployment(
    deployment_id: str = "dep-1", version: int = 2, status: str = "DEPLOYED", partial: bool = False
) -> dict[str, Any]:
    return {
        "deploymentId": deployment_id,
        "version": version,
        "status": status,
        "partial": partial,
        "progress": {"stage": "DONE"},
        "requestedBy": "user-steward",
        "error": None,
        "createdAt": "2026-12-28T00:00:00+00:00",
        "updatedAt": "2026-12-28T00:01:00+00:00",
    }


def manifest() -> dict[str, Any]:
    return {
        "createdAt": "2026-12-28T00:00:00+00:00",
        "createdBy": "user-steward",
        "files": {"ontology.ttl": {"bytes": len(ONTOLOGY_TTL), "sha256": TTL_SHA256}},
        "formatVersion": 1,
        "namespace": NAMESPACE_ID,
        "ontologyId": ONTOLOGY_ID,
        "parentVersion": 1,
        "source": "PROPOSAL",
        "sourceProposalId": "proposal-9",
        "sourceProposals": ["proposal-9"],
        "tripleCount": 42,
        "version": 2,
    }


def version_body(
    status: str = "PUBLISHED",
    manifest_dict: dict[str, Any] | None = None,
    download_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "version": {"version": 2, "status": status, "ontologyId": ONTOLOGY_ID},
        "manifest": manifest_dict if manifest_dict is not None else manifest(),
        "diff": {},
        "downloadUrls": download_urls
        if download_urls is not None
        else {"ontology.ttl": DOWNLOAD_URL, "diff.json": f"{ALLOWED_ORIGIN}/coa-artifacts/ns/000002/diff.json?sig=1"},
        "breakingMetrics": [],
    }


def base_listing() -> dict[str, Any]:
    # The active version A (v2) is deliberately absent from the version page: selection must
    # not depend on finding it among the newest summaries.
    return {
        "versions": [{"version": 3, "status": "PUBLISHED", "ontologyId": ONTOLOGY_ID}],
        "activeVersion": 2,
        "latestDeployment": deployment(),
        "servingDeployment": deployment(),
        "resetAfterVersion": None,
    }


def read(api: FakeApi, server: ArtifactServer, *, origins: tuple[str, ...] = (ALLOWED_ORIGIN,)) -> Any:
    return read_native_ontology_release(
        instance_id=INSTANCE_ID,
        namespace_id=NAMESPACE_ID,
        api=api,
        allowed_artifact_origins=origins,
        download_transport=server.transport(),
    )


def success_result() -> NativeOntologyRelease:
    result = read(FakeApi(base_listing(), version_body(), deployment()), ArtifactServer([ONTOLOGY_TTL]))
    assert isinstance(result, NativeOntologyRelease)
    return result


def test_delivers_serving_release_with_traceable_identity() -> None:
    api = FakeApi(base_listing(), version_body(), deployment())
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(api, server)
    assert isinstance(result, NativeOntologyRelease)
    assert result.instance_id == INSTANCE_ID
    assert result.namespace_id == NAMESPACE_ID
    assert result.ontology_id == ONTOLOGY_ID
    assert result.version == 2
    assert result.deployment_id == "dep-1"
    assert result.ontology_ttl == ONTOLOGY_TTL
    assert api.calls == ["list_versions", "get_deployment", "get_version", "list_versions"]


def test_selects_serving_deployment_not_latest_attempt() -> None:
    # v3 is the newest version and its redeploy failed before the swap; serving still proves v2.
    listing = base_listing()
    listing["latestDeployment"] = deployment("dep-2", version=3, status="DEPLOY_FAILED", partial=False)
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(listing, version_body(), deployment()), server)
    assert isinstance(result, NativeOntologyRelease)
    assert (result.version, result.deployment_id) == (2, "dep-1")


def test_manifest_digest_matches_native_serialization() -> None:
    assert success_result().manifest_sha256 == EXPECTED_MANIFEST_SHA256


def test_same_version_redeploy_replaces_deployment_identity() -> None:
    first = success_result()
    redeployed_listing = base_listing()
    redeployed_listing["servingDeployment"] = deployment("dep-2")
    redeployed_listing["latestDeployment"] = deployment("dep-2")
    second = read(FakeApi(redeployed_listing, version_body(), deployment("dep-2")), ArtifactServer([ONTOLOGY_TTL]))
    assert isinstance(second, NativeOntologyRelease)
    assert second.ontology_ttl == first.ontology_ttl
    assert second.manifest_sha256 == first.manifest_sha256
    assert first.deployment_id == "dep-1"
    assert second.deployment_id == "dep-2"


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda body: body.update(activeVersion=None), "no active version"),
        (lambda body: body.update(servingDeployment=None), "no verifiable deployment id"),
        (lambda body: body.update(servingDeployment=deployment(deployment_id="")), "no verifiable deployment id"),
        (lambda body: body.update(resetAfterVersion=2), "active version retired"),
        (
            lambda body: body.update(servingDeployment=deployment(version=3)),
            "serving deployment matches another version",
        ),
        (lambda body: body.update(servingDeployment=deployment(status="DEPLOYING")), "serving deployment not deployed"),
        (
            lambda body: body.update(servingDeployment=deployment(status="DEPLOY_FAILED", partial=True)),
            "serving deployment not deployed",
        ),
        (lambda body: body.update(servingDeployment=deployment(partial=True)), "serving is half-swapped"),
    ],
)
def test_selection_failures_deliver_nothing(mutate: Any, reason: str) -> None:
    listing = base_listing()
    mutate(listing)
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(listing, version_body(), deployment()), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == reason
    assert server.download_count == 0


@pytest.mark.parametrize(
    "detail",
    [
        deployment("dep-9"),
        deployment(version=3),
        deployment(status="DEPLOYING"),
        deployment(partial=True),
    ],
)
def test_deployment_detail_conflict_rejects(detail: dict[str, Any]) -> None:
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(base_listing(), version_body(), detail), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == "deployment detail mismatch"
    assert server.download_count == 0


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"status": "PUBLISHING"}, "active version not published"),
        ({"status": "PUBLISH_FAILED"}, "active version not published"),
        ({"manifest_dict": {**manifest(), "formatVersion": 2}}, "manifest format unknown"),
        ({"manifest_dict": {**manifest(), "namespace": "another-namespace"}}, "manifest identity mismatch"),
        ({"manifest_dict": {**manifest(), "version": 1}}, "manifest identity mismatch"),
        ({"manifest_dict": {**manifest(), "ontologyId": "http://elsewhere#"}}, "manifest identity mismatch"),
        ({"manifest_dict": {**manifest(), "files": {}}}, "ontology file not in manifest"),
        ({"download_urls": {}}, "download link missing"),
    ],
)
def test_version_evidence_failures_deliver_nothing(overrides: dict[str, Any], reason: str) -> None:
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(base_listing(), version_body(**overrides), deployment()), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == reason
    assert server.download_count == 0


def test_untrusted_download_origin_rejects_before_request() -> None:
    body = version_body(download_urls={"ontology.ttl": "http://elsewhere.local/ontology.ttl?sig=1"})
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(base_listing(), body, deployment()), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == "download origin not trusted"
    assert server.download_count == 0


@pytest.mark.parametrize(
    "responses, reason",
    [
        ([httpx.Response(302, headers={"location": "http://elsewhere.local/x"})], "artifact download redirected"),
        ([httpx.Response(403, content=b"forbidden")], "artifact download failed"),
        ([httpx.ConnectError("connection refused")], "artifact download failed"),
        ([ONTOLOGY_TTL[:-1]], "artifact size mismatch"),
        ([ONTOLOGY_TTL.replace(b"Order", b"OrdEr")], "artifact digest mismatch"),
    ],
)
def test_artifact_failures_deliver_nothing(responses: list[Any], reason: str) -> None:
    server = ArtifactServer(responses)
    result = read(FakeApi(base_listing(), version_body(), deployment()), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == reason
    assert server.download_count == 1
    assert ALLOWED_ORIGIN not in result.reason


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body.update(servingDeployment=deployment("dep-2")),
        lambda body: body.update(activeVersion=3),
        lambda body: body.update(resetAfterVersion=2),
        lambda body: body.update(servingDeployment=deployment(status="DEPLOYING")),
        lambda body: body.update(servingDeployment=None),
    ],
)
def test_switch_during_read_discards_result(mutate: Any) -> None:
    listings = [base_listing(), base_listing()]
    mutate(listings[1])
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(listings[0], version_body(), deployment(), later_listings=[listings[1]]), server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == "namespace switched during read"


def test_failure_after_success_does_not_fall_back() -> None:
    first = success_result()
    broken = FakeApi(base_listing(), version_body(), deployment(), error=httpx.ConnectTimeout("timed out"))
    second = read(broken, ArtifactServer([ONTOLOGY_TTL]))
    assert isinstance(second, NativeOntologyReleaseUnavailable)
    assert second.reason == "versions list failed"
    assert "timed out" not in second.reason
    assert first.ontology_ttl == ONTOLOGY_TTL


def test_api_failure_never_downloads() -> None:
    api = FakeApi(base_listing(), version_body(), deployment(), error=httpx.ConnectError("down"))
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(api, server)
    assert isinstance(result, NativeOntologyReleaseUnavailable)
    assert result.reason == "versions list failed"
    assert server.download_count == 0


def test_download_carries_no_api_identity_headers() -> None:
    server = ArtifactServer([ONTOLOGY_TTL])
    result = read(FakeApi(base_listing(), version_body(), deployment()), server)
    assert isinstance(result, NativeOntologyRelease)
    header_names = {name.lower() for name in server.requests[0].headers}
    assert "authorization" not in header_names
    assert not any(name.startswith("x-api-") for name in header_names)


def test_reader_only_calls_native_read_endpoints() -> None:
    api = FakeApi(base_listing(), version_body(), deployment())
    read(api, ArtifactServer([ONTOLOGY_TTL]))
    assert set(api.calls) == {"list_versions", "get_deployment", "get_version"}
