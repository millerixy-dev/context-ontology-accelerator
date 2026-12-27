# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""EP9.2 — release evidence: the real-comparison proof a binding needs for normal queries.

回环夹具与受控验收入口之外，一个绑定要开放普通用户查询，必须有可复核的
真实对照证据（EP9.3）：同权限、同发布版本、同快照下与独立 SDM API 基准
的多重集与计数核对。证据按绑定键存盘，每次核验重读文件，撤回立即生效。
网关在既有就绪复核之外逐请求核对绑定、契约摘要、部署、范围与有效期，
缺任一项即关闭——控制台样本、其他模型或补充计算的证据不可替代。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

REAL_EVIDENCE_SOURCE = "sdm-real-comparison"

_EVIDENCE_FIELDS = (
    "publishedVersion",
    "contractDigest",
    "release",
    "approvedColumns",
    "evidenceSource",
    "recordedAt",
    "expiresAt",
)


class ReleaseEvidenceUnavailable(RuntimeError):
    """The binding has no usable release evidence; normal queries stay closed."""

    def __init__(self, reason: str) -> None:
        """Carry the machine-readable refusal reason beside the message."""
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ReleaseEvidence:
    """One sanitized real-comparison summary bound to one model version."""

    published_version: str
    contract_digest: str
    release: str
    approved_columns: tuple[str, ...]
    evidence_source: str
    recorded_at: str
    expires_at: str


class ReleaseEvidenceStore:
    """The file-backed evidence store, re-read on every lookup like the scope stores."""

    def __init__(self, path: Path) -> None:
        """Point the store at the evidence file the operator maintains."""
        self._path = path

    def evidence(self, namespace_id: str, source_id: str, code: str) -> ReleaseEvidence | None:
        """The binding's evidence, or None when absent or malformed (closed)."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        entry = raw.get(f"{namespace_id}/{source_id}/{code}")
        if not isinstance(entry, dict):
            return None
        string_fields = tuple(field for field in _EVIDENCE_FIELDS if field != "approvedColumns")
        if any(not isinstance(entry.get(field), str) or not entry[field].strip() for field in string_fields):
            return None
        columns = entry.get("approvedColumns")
        if isinstance(columns, str):
            columns = [column.strip() for column in columns.split(",")]
        if (
            not isinstance(columns, list)
            or not columns
            or not all(isinstance(column, str) and column.strip() for column in columns)
        ):
            return None
        return ReleaseEvidence(
            published_version=entry["publishedVersion"],
            contract_digest=entry["contractDigest"],
            release=entry["release"],
            approved_columns=tuple(column.strip() for column in columns),
            evidence_source=entry["evidenceSource"],
            recorded_at=entry["recordedAt"],
            expires_at=entry["expiresAt"],
        )


class ReleaseEvidenceGate:
    """The per-request release check composed beyond the readiness re-check (EP9.2)."""

    def __init__(self, store: ReleaseEvidenceStore) -> None:
        """Bind the gate to one evidence store."""
        self._store = store

    def verify(self, namespace_id: str, source_id: str, code: str, record: dict[str, Any]) -> None:
        """Refuse unless the evidence still covers the verified readiness record."""
        evidence = self._store.evidence(namespace_id, source_id, code)
        if evidence is None:
            raise ReleaseEvidenceUnavailable("release-evidence-missing")
        if evidence.evidence_source != REAL_EVIDENCE_SOURCE:
            raise ReleaseEvidenceUnavailable("release-evidence-source")
        if _expired(evidence.expires_at):
            raise ReleaseEvidenceUnavailable("release-evidence-expired")
        fingerprint = record.get("fingerprint") or {}
        if evidence.published_version != str(record.get("publishedVersion", "")):
            raise ReleaseEvidenceUnavailable("release-evidence-version")
        if evidence.contract_digest != str(fingerprint.get("contractDigest", "")):
            raise ReleaseEvidenceUnavailable("release-evidence-digest")
        if evidence.release != str(fingerprint.get("release", "")):
            raise ReleaseEvidenceUnavailable("release-evidence-release")
        approved = frozenset(str(column) for column in fingerprint.get("approvedColumns", []))
        if not approved <= frozenset(evidence.approved_columns):
            raise ReleaseEvidenceUnavailable("release-evidence-scope")


def _expired(expires_at: str) -> bool:
    """A past or unparseable validity end keeps the binding closed."""
    try:
        moment = datetime.fromisoformat(expires_at)
    except ValueError:
        return True
    return moment.date() < date.today()
