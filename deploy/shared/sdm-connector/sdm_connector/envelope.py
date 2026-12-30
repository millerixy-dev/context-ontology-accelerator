# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Metadata envelope adaptation (vs-sdm-envelope-adaptation).

The live SDM service publishes its metadata in a different envelope than the
connector's canonical contract documents (the SDM-02-era desensitized fixture
shape): every page is wrapped in ``{"item": ...}`` (list pages in
``{"items": ..., "total": ...}``), identity is nested (``protocol_meta`` on the
protocol page, ``asset`` on the detail page) with snake_case keys and integer
versions, and the outputs role vocabulary is the platform contract's
``attribute|dimension|measure|time|id`` (module 23, ``role`` field).

This module is the read-boundary adapter. ``normalize_document`` turns one
live metadata document into its canonical contract shape; the cross-page
``assemble_*`` helpers complete the few identity fields the live service
publishes on only one page. Everything is idempotent: a document already in
the canonical shape passes through untouched, so fixture-driven assemblies and
suites are unaffected. A document in an unrecognized shape, or a live
declaration the mapping cannot express without inventing values, is refused —
fail-closed, never fabricated.

Mapping provenance (locked from the desensitized live reads of S00017H/S00017G
plus the existing fixture documents):

* protocol: ``view_id``/``model``/``published_version`` → ``viewId``/``code``/
  ``publishedVersion`` (``v{N}``); ``published: true`` → ``status: PUBLISHED``
  (anything else refuses — discovery is for published contracts); the
  ``endpoint`` block re-encodes into ``apiProtocol`` (``path`` → queryPath,
  ``page_size`` params → page ceilings) and ``pagination.style == "page"``
  carries the canonical page-end semantics. ``protocol_meta.is_current`` is
  the platform's own declaration that the served protocol snapshot matches
  the model's current published revision (doc 35 §5): it maps to
  ``protocolCurrent`` when present, because ``generated_legacy`` snapshots
  pin ``published_version`` at their generation revision — the version
  number is not comparable with the detail page's runtime revision. The
  protocol page publishes NO
  checksum — :func:`assemble_identity` completes it from the detail page,
  whose ``asset.checksum`` is the only carrier.
* detail: ``asset`` → identity keys, ``logicalTable`` ← ``asset.code``,
  ``hub`` ← ``hub_identity_fields`` (a composite declaration is joined into
  the single canonical slot, order preserved); ``modelId``/``granularity``
  have no live counterpart and stay absent (manifest defaults).
* outputs: ``items`` → ``fields``; ``platform_type`` → ``dataType``;
  ``is_exposed`` → ``exposed``; ``measure`` → ``metric``, ``dimension``/
  ``time``/``id`` → ``attribute`` (the canonical vocabulary is attribute|metric
  — a dimension, a time field and an identifier are all non-metric fields;
  the live vocabulary is the platform contract's five-value role enumeration,
  module 23); entries carry no ``description`` key and none is invented.
* inputs: entry list passes through for :func:`sdm_connector.metadata_connector._split_inputs`;
  ``builtins`` rides along because the sort requirement lives there, not on
  the protocol page.
* relations: ``foreign_keys``/``referenced_by`` → ``outbound``/``inbound``
  entries passed through verbatim (the live entry shape is unobserved — the
  relation gate validates them); the model block's Hub declaration
  (``is_hub`` + ``hub_identity_fields``) re-encodes into the canonical
  ``hub`` block with ``status: DECLARED`` — platform-declared, never
  verified by mapping; ``publishedVersion`` is completed by
  :func:`assemble_relations_version` from the protocol page.
* dag: unwrap only — lineage evidence, never a discovery input.
"""

from __future__ import annotations

import re
from typing import Any

PAGE_END_SEMANTICS = "page-returned-rows"

_HEX = re.compile(r"[0-9a-fA-F]{32,}")

_ROLE_MAP = {
    "attribute": "attribute",
    "measure": "metric",
    "dimension": "attribute",
    "time": "attribute",
    "id": "attribute",
}

# The top-level feature keys that identify a document already in the canonical
# contract shape, per stage — the shape-feature routing of the design.
_CANONICAL_FEATURES = {
    "api-protocol": ("viewId", "apiProtocol"),
    "detail": ("viewId", "checksum"),
    "outputs": ("fields",),
    "inputs": ("viewId",),
    "relations": ("relations",),
}


class EnvelopeRefusal(Exception):
    """A metadata document the adapter cannot map without inventing values."""


def _is_canonical(stage: str, body: dict[str, Any]) -> bool:
    """Whether the document already carries its stage's canonical feature keys."""
    features = _CANONICAL_FEATURES.get(stage)
    return features is not None and all(key in body for key in features)


def normalize_document(stage: str, payload: object) -> object:
    """One metadata document from the wire to its canonical contract shape.

    A document already in the canonical shape (detected by its top-level
    feature keys) returns untouched — key-for-key, so fixture-driven
    assemblies and suites see no change. A live document is unwrapped and
    mapped; anything else raises :class:`EnvelopeRefusal` (the read boundary
    turns it into the connector's ``SdmContractError`` with the stage
    attached).
    """
    if not isinstance(payload, dict):
        raise EnvelopeRefusal("metadata response is not a JSON object")
    if _is_canonical(stage, payload):
        return payload
    if stage == "api-protocol":
        return _normalize_protocol(_unwrapped(payload, "viewId", "view_id"))
    if stage == "detail":
        return _normalize_detail(_unwrapped(payload, "viewId", "asset"))
    if stage == "outputs":
        return _normalize_outputs(_unwrapped(payload, "fields", "items"))
    if stage == "inputs":
        return _normalize_inputs(_unwrapped(payload, "viewId", "view_id"))
    if stage == "relations":
        return _normalize_relations(_unwrapped(payload, "relations", "foreign_keys"))
    if stage == "dag":
        return payload.get("item", payload) if "item" in payload else payload
    return payload


def _unwrapped(payload: dict[str, Any], canonical_key: str, live_key: str) -> dict[str, Any]:
    """The live page body: unwrap ``{item}``, keeping a wrapped canonical doc intact."""
    inner = payload.get("item")
    if isinstance(inner, dict):
        if canonical_key in inner:
            return inner  # a canonical document under the live wrapper still passes through
        if live_key in inner:
            return inner
    if canonical_key in payload:
        return payload
    if live_key not in payload:
        raise EnvelopeRefusal(f"unrecognized envelope shape: neither {canonical_key!r} nor {live_key!r} present")
    return payload


def _version_string(value: object) -> str:
    """A published version in the canonical ``v{N}`` form."""
    if isinstance(value, bool) or value is None or value == "":
        raise EnvelopeRefusal(f"published version {value!r} is not a version number")
    if isinstance(value, int):
        return f"v{value}"
    text = str(value)
    if text.startswith("v") and text[1:].isdigit():
        return text
    if text.isdigit():
        return f"v{int(text)}"
    raise EnvelopeRefusal(f"published version {value!r} is not a version number")


def _checksum_string(value: object) -> str:
    """A publish checksum in the canonical ``sha256:<hex>`` form."""
    if not isinstance(value, str) or not value.strip():
        raise EnvelopeRefusal(f"publish checksum {value!r} is missing")
    if value.startswith("sha256:"):
        return value
    if _HEX.fullmatch(value):
        return "sha256:" + value
    raise EnvelopeRefusal(f"publish checksum {value!r} is not a hex digest")


def _normalize_protocol(body: dict[str, Any]) -> dict[str, Any]:
    """The protocol page to the canonical identity-plus-declaration shape."""
    if _is_canonical("api-protocol", body):
        return body
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise EnvelopeRefusal("the protocol page carries no published model code")
    published = body.get("published")
    if published is not True:
        raise EnvelopeRefusal(f"the model is not published (published={published!r}); refusing discovery")
    endpoint = body.get("endpoint")
    if not isinstance(endpoint, dict):
        raise EnvelopeRefusal("the protocol page carries no endpoint block")
    query_path = endpoint.get("path")
    if not isinstance(query_path, str) or not query_path.startswith("/"):
        raise EnvelopeRefusal(f"the protocol page's query path {query_path!r} is not a path")
    pagination = endpoint.get("pagination")
    if not isinstance(pagination, dict) or pagination.get("style") != "page":
        style = pagination.get("style") if isinstance(pagination, dict) else None
        raise EnvelopeRefusal(f"pagination style {style!r} carries no canonical page-end semantics")
    ceilings = _page_size_ceilings(pagination.get("params"))
    meta = body.get("protocol_meta")
    current = meta.get("is_current") if isinstance(meta, dict) else None
    document: dict[str, Any] = {
        "viewId": str(body["view_id"]),
        "code": model,
        "publishedVersion": _version_string(body.get("published_version")),
        "status": "PUBLISHED",
        "apiProtocol": {
            "queryPath": query_path,
            "defaultPageSize": ceilings[0],
            "maxPageSize": ceilings[1],
            "pageEndSemantics": PAGE_END_SEMANTICS,
        },
    }
    if isinstance(current, bool):
        document["protocolCurrent"] = current
    return document


def _page_size_ceilings(params: object) -> tuple[int, int]:
    """The ``page_size`` parameter's default and single-page ceiling."""
    if not isinstance(params, list):
        raise EnvelopeRefusal("the pagination block carries no parameter list")
    for entry in params:
        if not isinstance(entry, dict) or entry.get("name") != "page_size":
            continue
        default, maximum = entry.get("default"), entry.get("maximum")
        if (
            isinstance(default, int)
            and not isinstance(default, bool)
            and isinstance(maximum, int)
            and not isinstance(maximum, bool)
            and 1 <= maximum <= 1000
        ):
            return default, maximum
        raise EnvelopeRefusal(f"the page_size parameter {entry!r} carries no usable page ceilings")
    raise EnvelopeRefusal("the pagination block declares no page_size parameter")


def _normalize_detail(body: dict[str, Any]) -> dict[str, Any]:
    """The detail page to the canonical identity-plus-structure shape."""
    if _is_canonical("detail", body):
        return body
    asset = body.get("asset")
    if not isinstance(asset, dict) or not asset.get("code"):
        raise EnvelopeRefusal("the detail page carries no asset identity")
    lifecycle = asset.get("lifecycle_status")
    if lifecycle != "published":
        raise EnvelopeRefusal(f"the model asset lifecycle is {lifecycle!r}; refusing discovery")
    view_id = asset.get("id")
    if not isinstance(view_id, str) or not view_id:
        raise EnvelopeRefusal("the model asset carries no view id")
    detail: dict[str, Any] = {
        "viewId": view_id,
        "code": str(asset["code"]),
        "publishedVersion": _version_string(asset.get("version")),
        "checksum": _checksum_string(asset.get("checksum")),
        "status": "PUBLISHED",
        "logicalTable": str(asset["code"]),
        "modelDescription": str(asset.get("description") or ""),
        "publishedAt": str(asset.get("published_at") or ""),
    }
    hub = _hub_declaration(asset)
    if hub is not None:
        detail["hub"] = hub
    return detail


def _hub_declaration(asset: dict[str, Any]) -> dict[str, Any] | None:
    """The platform's Hub declaration, or ``None`` when the asset declares none.

    A Hub identity list of one field maps directly; a composite list is joined
    into the single canonical slot in declared order — recording less than the
    platform declared would misstate the model's subject.
    """
    if asset.get("is_hub") is not True:
        return None
    fields = asset.get("hub_identity_fields")
    if not isinstance(fields, list) or not fields or not all(isinstance(field, str) and field for field in fields):
        raise EnvelopeRefusal("the asset declares a Hub without usable identity fields")
    return {"field": ",".join(fields), "label": str(asset.get("name") or ""), "evidence": "platform-declared"}


def _normalize_outputs(body: dict[str, Any]) -> dict[str, Any]:
    """The outputs page to the canonical public column list."""
    if _is_canonical("outputs", body):
        return body
    items = body.get("items")
    if not isinstance(items, list):
        raise EnvelopeRefusal("the outputs page carries no items list")
    fields: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            raise EnvelopeRefusal("outputs entry is not an object")
        raw_role = entry.get("role")
        role = _ROLE_MAP.get(raw_role) if isinstance(raw_role, str) else None
        if role is None:
            raise EnvelopeRefusal(f"output {entry.get('name')!r} has unknown role {entry.get('role')!r}")
        exposed = entry.get("is_exposed")
        if not isinstance(exposed, bool):
            raise EnvelopeRefusal(f"output {entry.get('name')!r} carries no exposure declaration")
        field: dict[str, Any] = {
            "ordinal": entry.get("ordinal"),
            "name": entry.get("name"),
            "role": role,
            "dataType": entry.get("platform_type"),
            "exposed": exposed,
        }
        if isinstance(entry.get("description"), str):
            field["description"] = entry["description"]
        fields.append(field)
    return {"total": body.get("total"), "fields": fields}


def _normalize_inputs(body: dict[str, Any]) -> dict[str, Any]:
    """The inputs page through to the canonical input declaration."""
    if _is_canonical("inputs", body):
        return body
    entries = body.get("inputs")
    if not isinstance(entries, list):
        raise EnvelopeRefusal("the inputs page carries no inputs list")
    normalized: dict[str, Any] = {"inputs": entries}
    if isinstance(body.get("builtins"), dict):
        normalized["builtins"] = body["builtins"]
    return normalized


def _normalize_relations(body: dict[str, Any]) -> dict[str, Any]:
    """The relations page to the canonical relation summary."""
    if _is_canonical("relations", body):
        return body
    outbound = body.get("foreign_keys")
    inbound = body.get("referenced_by")
    if not isinstance(outbound, list) or not isinstance(inbound, list):
        raise EnvelopeRefusal("the relations page carries no foreign_keys/referenced_by lists")
    normalized: dict[str, Any] = {"relations": {"outbound": outbound, "inbound": inbound}}
    hub = _relations_hub(body.get("model"))
    if hub is not None:
        normalized["relations"]["hub"] = hub
    return normalized


def _relations_hub(model: object) -> dict[str, Any] | None:
    """The relations page's declared Hub, or ``None`` when none is declared.

    The live page declares the Hub through the model block's ``is_hub`` and
    ``hub_identity_fields``; the relation gate reads a canonical ``hub`` block
    carrying an explicit ``DECLARED`` status, so the declaration is re-encoded
    as one — a mapping never upgrades a declared key to verified.
    """
    if not isinstance(model, dict) or model.get("is_hub") is not True:
        return None
    fields = model.get("hub_identity_fields")
    if not isinstance(fields, list) or not fields or not all(isinstance(field, str) and field for field in fields):
        raise EnvelopeRefusal("the relations page declares a Hub without usable identity fields")
    return {
        "field": ",".join(fields),
        "label": str(model.get("name") or ""),
        "evidence": "platform-declared",
        "status": "DECLARED",
    }


def assemble_identity(protocol: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    """Complete the protocol page's checksum from the detail page.

    The live protocol page publishes no checksum; the detail page's
    ``asset.checksum`` is the only carrier. Cross-page checksum equality is
    therefore only verifiable when both pages publish one — for live
    documents the single authoritative source fills the slot, and the
    mixed-version protection rests on the version fields both pages do
    publish. Canonical documents (checksum present) are untouched.
    """
    if "checksum" not in protocol:
        checksum = detail.get("checksum")
        if isinstance(checksum, str) and checksum:
            protocol["checksum"] = checksum
    return protocol


def assemble_relations_version(protocol: dict[str, Any], relations: dict[str, Any]) -> dict[str, Any]:
    """Complete the relations page's published version from the protocol page.

    The live relations page echoes no version; the protocol page is the
    version authority. A page that does echo one is still compared by the
    relation gate as before.
    """
    if "publishedVersion" not in relations:
        version = protocol.get("publishedVersion")
        if isinstance(version, str) and version:
            relations["publishedVersion"] = version
    return relations


def assemble_query_declaration(protocol: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    """Complete the query declaration's sort requirement from the inputs page.

    The live protocol page carries no ``sortRequired`` — the platform declares
    the sort requirement on the inputs page's ``builtins``. Canonical
    declarations (field present) are untouched, and an inputs page without the
    declaration leaves the slot empty so the executor's live check refuses
    rather than assuming a sort the platform never stated.
    """
    declaration = protocol.get("apiProtocol")
    if not isinstance(declaration, dict) or "sortRequired" in declaration:
        return protocol
    builtins = inputs.get("builtins") if isinstance(inputs, dict) else None
    sort_block = builtins.get("sort") if isinstance(builtins, dict) else None
    if isinstance(sort_block, dict) and "enabled" in sort_block:
        declaration["sortRequired"] = bool(sort_block["enabled"])
    return protocol
