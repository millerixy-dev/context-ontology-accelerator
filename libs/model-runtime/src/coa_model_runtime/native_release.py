# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read the native ontology release a namespace currently serves.

One call decides whether a namespace's native deployment is fully effective
and delivers the ontology file verified against its immutable snapshot
manifest, plus the deployment identity that produced it. The evidence is the
native version API itself: the list page's ``activeVersion`` /
``servingDeployment`` / ``resetAfterVersion``, the deployment detail, the
version's manifest and a manifest-checked download. A final list read repeats
the selection evidence, so a switch observed during the read discards the
result. The window after that second read is not covered; cross-request
switching coordination belongs to a later slice.

The manifest digest serializes the manifest exactly like the native
``snapshot.dumps`` (sorted keys, two-space indent, trailing newline). This
library must not import the ontology engine, so the serialization is
replicated here and gated by ``formatVersion``: an unknown manifest format
refuses delivery instead of silently pinning a different byte layout.

Failures return a sanitized reason and never a stale result: the function is
stateless, performs no writes, and downloads artifacts without any API
identity headers.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

MANIFEST_FORMAT_VERSION = 1
ONTOLOGY_FILE = "ontology.ttl"

_PUBLISHED = "PUBLISHED"
_DEPLOYED = "DEPLOYED"

# JSON-shaped external input and HTTP plumbing; anything else is a bug worth raising.
_API_ERRORS = (httpx.HTTPError, OSError, ValueError, KeyError, TypeError)


class NativeVersionApi(Protocol):
    """The caller's authorized native version API; bodies are the Smithy camelCase documents."""

    def list_versions(self, namespace_id: str) -> dict[str, Any]:
        """Return one page of ``ListOntologyVersions`` with the namespace-level status fields."""
        ...

    def get_deployment(self, namespace_id: str, deployment_id: str) -> dict[str, Any]:
        """Return the ``GetOntologyDeployment`` body for one deployment id."""
        ...

    def get_version(self, namespace_id: str, version: int) -> dict[str, Any]:
        """Return the ``GetOntologyVersion`` body with manifest and download links."""
        ...


@dataclass(frozen=True)
class NativeOntologyRelease:
    """A verified effective release: the deployment identity and its checked ontology file."""

    instance_id: str
    namespace_id: str
    ontology_id: str
    version: int
    deployment_id: str
    manifest_sha256: str
    ontology_ttl: bytes


@dataclass(frozen=True)
class NativeOntologyReleaseUnavailable:
    """No deliverable release; ``reason`` is a sanitized description with no URLs or bodies."""

    reason: str


def read_native_ontology_release(
    *,
    instance_id: str,
    namespace_id: str,
    api: NativeVersionApi,
    allowed_artifact_origins: tuple[str, ...],
    download_transport: httpx.BaseTransport | None = None,
) -> NativeOntologyRelease | NativeOntologyReleaseUnavailable:
    """Return the release the namespace currently serves, or why none can be proven."""
    listing = _read("versions list", lambda: api.list_versions(namespace_id))
    if isinstance(listing, NativeOntologyReleaseUnavailable):
        return listing
    active_version = _active_version(listing)
    if active_version is None:
        return NativeOntologyReleaseUnavailable("no active version")
    deployment_id = _serving_deployment_id(listing)
    if not deployment_id:
        return NativeOntologyReleaseUnavailable("no verifiable deployment id")
    if _retired(listing, active_version):
        return NativeOntologyReleaseUnavailable("active version retired")
    serving = listing["servingDeployment"]
    if serving.get("version") != active_version:
        return NativeOntologyReleaseUnavailable("serving deployment matches another version")
    if serving.get("status") != _DEPLOYED:
        return NativeOntologyReleaseUnavailable("serving deployment not deployed")
    if serving.get("partial") is not False:
        return NativeOntologyReleaseUnavailable("serving is half-swapped")

    detail = _read("deployment detail", lambda: api.get_deployment(namespace_id, deployment_id))
    if isinstance(detail, NativeOntologyReleaseUnavailable):
        return detail
    if (
        detail.get("deploymentId") != deployment_id
        or detail.get("version") != active_version
        or detail.get("status") != _DEPLOYED
        or detail.get("partial") is not False
    ):
        return NativeOntologyReleaseUnavailable("deployment detail mismatch")

    version_body = _read("version read", lambda: api.get_version(namespace_id, active_version))
    if isinstance(version_body, NativeOntologyReleaseUnavailable):
        return version_body
    summary = version_body.get("version")
    if not isinstance(summary, dict) or summary.get("status") != _PUBLISHED or summary.get("version") != active_version:
        return NativeOntologyReleaseUnavailable("active version not published")
    ontology_id = summary.get("ontologyId")
    manifest = version_body.get("manifest")
    download_urls = version_body.get("downloadUrls")
    if not isinstance(manifest, dict) or manifest.get("formatVersion") != MANIFEST_FORMAT_VERSION:
        return NativeOntologyReleaseUnavailable("manifest format unknown")
    if (
        manifest.get("namespace") != namespace_id
        or manifest.get("version") != active_version
        or manifest.get("ontologyId") != ontology_id
    ):
        return NativeOntologyReleaseUnavailable("manifest identity mismatch")
    files = manifest.get("files")
    file_entry = files.get(ONTOLOGY_FILE) if isinstance(files, dict) else None
    if not isinstance(file_entry, dict):
        return NativeOntologyReleaseUnavailable("ontology file not in manifest")
    if not isinstance(download_urls, dict) or not download_urls.get(ONTOLOGY_FILE):
        return NativeOntologyReleaseUnavailable("download link missing")
    if not _origin_allowed(str(download_urls[ONTOLOGY_FILE]), allowed_artifact_origins):
        return NativeOntologyReleaseUnavailable("download origin not trusted")

    payload = _download(download_transport, str(download_urls[ONTOLOGY_FILE]))
    if isinstance(payload, NativeOntologyReleaseUnavailable):
        return payload
    if file_entry.get("bytes") != len(payload):
        return NativeOntologyReleaseUnavailable("artifact size mismatch")
    if file_entry.get("sha256") != hashlib.sha256(payload).hexdigest():
        return NativeOntologyReleaseUnavailable("artifact digest mismatch")

    recheck = _read("versions recheck", lambda: api.list_versions(namespace_id))
    if isinstance(recheck, NativeOntologyReleaseUnavailable):
        return recheck
    serving_again = recheck.get("servingDeployment")
    if (
        _active_version(recheck) != active_version
        or _serving_deployment_id(recheck) != deployment_id
        or _retired(recheck, active_version)
        or not isinstance(serving_again, dict)
        or serving_again.get("version") != active_version
        or serving_again.get("status") != _DEPLOYED
        or serving_again.get("partial") is not False
    ):
        return NativeOntologyReleaseUnavailable("namespace switched during read")

    return NativeOntologyRelease(
        instance_id=instance_id,
        namespace_id=namespace_id,
        ontology_id=str(ontology_id),
        version=active_version,
        deployment_id=str(deployment_id),
        manifest_sha256=_manifest_digest(manifest),
        ontology_ttl=payload,
    )


def _read(label: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any] | NativeOntologyReleaseUnavailable:
    """Call one native read; HTTP and shape failures become a sanitized unavailability."""
    try:
        body = call()
    except _API_ERRORS:
        return NativeOntologyReleaseUnavailable(f"{label} failed")
    if not isinstance(body, dict):
        return NativeOntologyReleaseUnavailable(f"{label} failed")
    return body


def _active_version(listing: dict[str, Any]) -> int | None:
    version = listing.get("activeVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return None
    return version


def _serving_deployment_id(listing: dict[str, Any]) -> str | None:
    serving = listing.get("servingDeployment")
    deployment_id = serving.get("deploymentId") if isinstance(serving, dict) else None
    return deployment_id if deployment_id else None


def _retired(listing: dict[str, Any], active_version: int) -> bool:
    reset_after = listing.get("resetAfterVersion")
    return reset_after is not None and active_version <= reset_after


def _origin_allowed(url: str, allowed_origins: tuple[str, ...]) -> bool:
    split = urlsplit(url)
    origin = f"{split.scheme.lower()}://{split.netloc.lower()}"
    return origin in {candidate.lower() for candidate in allowed_origins}


def _download(transport: httpx.BaseTransport | None, url: str) -> bytes | NativeOntologyReleaseUnavailable:
    # A fresh client without auth headers: presigned URLs must never carry API identity.
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        try:
            response = client.get(url)
        except (httpx.HTTPError, OSError):
            return NativeOntologyReleaseUnavailable("artifact download failed")
    if 300 <= response.status_code < 400:
        return NativeOntologyReleaseUnavailable("artifact download redirected")
    if response.status_code != 200:
        return NativeOntologyReleaseUnavailable("artifact download failed")
    return response.content


def _manifest_digest(manifest: dict[str, Any]) -> str:
    return hashlib.sha256((json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")).hexdigest()
