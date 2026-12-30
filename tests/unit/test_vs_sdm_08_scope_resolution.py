# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""VS-SDM-08 任务 1.1 — 主体授权与源端凭据范围的独立证据。

ScopeResolver 逐模型解析主体授权与凭据范围两条独立证据，并与审批投影组合：
同域内不同主体的行策略或可读列不同时只有匹配者可解析；证据缺失、过期或
缺来源/版本/行策略引用一律拒绝；行策略不可证等价拒绝；凭据超出主体授权与
审批交集拒绝而非截断。文件型门店按 (namespace, model, subject) 记录来源、
有效期与凭据版本，未知的键一律不可用，装配期即校验文件可读。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

# isort: off

# The harness puts deploy/shared/sdm-connector on sys.path before sdm_connector imports.
from vs_sdm_04_harness import NS
from vs_sdm_05_harness import (
    APPROVED_COLUMNS,
    CODE,
    TEST_SUBJECT,
    StubCredentialScopeProvider,
    fixture_credential,
    fixture_grant,
    fixture_scope_resolver,
)

from sdm_connector.query_executor import SdmExecutionRefused
from sdm_connector.scope_resolution import (
    CredentialScope,
    CredentialScopeStore,
    ScopeEvidenceUnavailable,
    ScopeResolver,
    SubjectGrant,
    SubjectScopeStore,
)

pytestmark = pytest.mark.unit

OTHER_SUBJECT = "user-sdm-08-b"
OTHER_NAMESPACE = "ns-sdm-08-other"


def grants(
    subject: str = TEST_SUBJECT,
    namespace: str = NS,
    model: str = CODE,
    **overrides: Any,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """One subject grant record keyed the way the stub provider looks it up."""
    return {(subject, namespace, model): fixture_grant(APPROVED_COLUMNS, **overrides)}


def scopes(
    namespace: str = NS,
    model: str = CODE,
    **overrides: Any,
) -> dict[tuple[str, str], dict[str, Any]]:
    """One credential scope record keyed the way the stub provider looks it up."""
    return {(namespace, model): fixture_credential(APPROVED_COLUMNS, **overrides)}


def resolve(
    grants_map: dict[tuple[str, str, str], dict[str, Any]],
    scopes_map: dict[tuple[str, str], dict[str, Any]],
    *,
    subject: str = TEST_SUBJECT,
    namespace: str = NS,
) -> dict[str, Any]:
    """One resolver pass over the stub stores; the refusal propagates."""
    resolver: ScopeResolver = fixture_scope_resolver(grants_map, scopes_map)
    return resolver.resolve(subject, namespace, {CODE: frozenset(APPROVED_COLUMNS)})


class TestIndependentEvidence:
    """The derived request scopes come from two independent sources, not from the approval."""

    def test_the_matching_subject_resolves_with_provenance(self) -> None:
        evidence = resolve(grants(), scopes())[CODE]
        assert evidence.authorized_columns == frozenset(APPROVED_COLUMNS)
        assert evidence.credential_scope_columns == frozenset(APPROVED_COLUMNS)
        assert evidence.row_policy_ref == "fixture-row-policy"
        assert evidence.subject_source == "fixture-subject-store"
        assert evidence.subject_version == "v1"
        assert evidence.credential_source == "fixture-credential-store"
        assert evidence.credential_version == "v1"

    def test_the_subject_grant_is_clamped_to_the_approval_not_the_other_way(self) -> None:
        """A wider grant stays inside the approval; a consistently narrower pair narrows the scope."""
        wider = grants()
        wider[(TEST_SUBJECT, NS, CODE)] = fixture_grant((*APPROVED_COLUMNS, "hub_only_column"))
        assert resolve(wider, scopes())[CODE].authorized_columns == frozenset(APPROVED_COLUMNS)
        narrower = grants()
        narrower[(TEST_SUBJECT, NS, CODE)] = fixture_grant(("id", "materials_name"))
        paired = scopes()
        paired[(NS, CODE)] = fixture_credential(("id", "materials_name"))
        evidence = resolve(narrower, paired)[CODE]
        assert evidence.authorized_columns == frozenset({"id", "materials_name"})
        assert evidence.credential_scope_columns == frozenset({"id", "materials_name"})

    def test_a_grant_narrower_than_the_credential_refuses(self) -> None:
        """授权收窄到凭据可及之下：凭据超出可证明交集，拒绝而非截断。"""
        narrower = grants()
        narrower[(TEST_SUBJECT, NS, CODE)] = fixture_grant(("id", "materials_name"))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(narrower, scopes())
        assert refused.value.reason == "credential-scope-overbroad"

    def test_credential_versions_travel_with_the_evidence(self) -> None:
        """The recorded credential version is the one the resolver proves against."""
        credential = scopes(version="v7")
        evidence = resolve(grants(), credential)[CODE]
        assert evidence.credential_version == "v7"


class TestSameDomainDifferentSubjects:
    """同一域内工具权限相同的两名主体，只有范围可证明者能解析。"""

    def test_the_subject_whose_row_policy_matches_resolves(self) -> None:
        both = grants()
        both[(OTHER_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, policy="fixture-row-policy")
        evidence = resolve(both, scopes())[CODE]
        assert evidence.authorized_columns == frozenset(APPROVED_COLUMNS)

    def test_the_subject_with_a_different_row_policy_refuses(self) -> None:
        """同样的工具权限、不同的行策略：与凭据策略不匹配者在解析期被拒。"""
        both = grants()
        both[(OTHER_SUBJECT, NS, CODE)] = fixture_grant(APPROVED_COLUMNS, policy="other-row-policy")
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(both, scopes(), subject=OTHER_SUBJECT)
        assert refused.value.reason == "row-policy-unproven"

    def test_the_subject_without_a_grant_refuses_while_the_other_resolves(self) -> None:
        both = grants()
        both[(OTHER_SUBJECT, NS, CODE)] = fixture_grant(("id",), policy="fixture-row-policy")
        evidence = resolve(both, scopes())[CODE]
        assert evidence.authorized_columns == frozenset(APPROVED_COLUMNS)
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(), scopes(), subject="user-unknown")
        assert refused.value.reason == "scope-evidence-missing"


class TestMissingOrExpiredEvidence:
    """证据缺失、过期或缺少来源/版本/行策略引用时全部拒绝。"""

    def test_expired_subject_grant_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(valid_until=1.0), scopes())
        assert refused.value.reason == "scope-evidence-expired"

    def test_expired_credential_scope_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(), scopes(valid_until=1.0))
        assert refused.value.reason == "scope-evidence-expired"

    def test_missing_subject_grant_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve({}, scopes())
        assert refused.value.reason == "scope-evidence-missing"

    def test_missing_credential_scope_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(), {})
        assert refused.value.reason == "scope-evidence-missing"

    def test_evidence_without_source_or_version_refuses(self) -> None:
        for override in ({"source": ""}, {"version": ""}):
            with pytest.raises(SdmExecutionRefused) as refused:
                resolve(grants(**override), scopes())
            assert refused.value.reason == "scope-evidence-missing"
        for override in ({"source": ""}, {"version": ""}):
            with pytest.raises(SdmExecutionRefused) as refused:
                resolve(grants(), scopes(**override))
            assert refused.value.reason == "scope-evidence-missing"

    def test_evidence_without_a_row_policy_reference_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(policy=""), scopes())
        assert refused.value.reason == "scope-evidence-missing"

    def test_a_grant_recorded_under_another_namespace_does_not_apply(self) -> None:
        """未知范围不推断等价：别的域登记的授权对本域不可见。"""
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(namespace=OTHER_NAMESPACE), scopes(), namespace=NS)
        assert refused.value.reason == "scope-evidence-missing"

    def test_a_provider_failure_is_missing_evidence_not_an_error_leak(self) -> None:
        class BrokenProvider:
            def subject_grant(self, subject: str, namespace_id: str, model_code: str) -> SubjectGrant:
                raise RuntimeError("store backend offline")

        resolver = ScopeResolver(
            subject_provider=BrokenProvider(),  # type: ignore[arg-type]
            credential_provider=StubCredentialScopeProvider(scopes()),
        )
        with pytest.raises(SdmExecutionRefused) as refused:
            resolver.resolve(TEST_SUBJECT, NS, {CODE: frozenset(APPROVED_COLUMNS)})
        assert refused.value.reason == "scope-evidence-missing"


class TestRowPolicyAndCredentialContainment:
    """行策略必须可证等价，凭据不得超出主体授权与审批的交集。"""

    def test_a_row_policy_mismatch_refuses(self) -> None:
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(), scopes(policy="other-row-policy"))
        assert refused.value.reason == "row-policy-unproven"

    def test_an_overbroad_credential_refuses_instead_of_being_clamped(self) -> None:
        wider = scopes()
        wider[(NS, CODE)] = fixture_credential((*APPROVED_COLUMNS, "secret_column"))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(grants(), wider)
        assert refused.value.reason == "credential-scope-overbroad"
        assert "secret_column" in str(refused.value)

    def test_an_overbroad_credential_refuses_even_inside_the_grant_but_outside_approval(self) -> None:
        """凭据可及但审批未含的列同样拒绝——审批投影是独立的一道边界。"""
        credential = scopes()
        credential[(NS, CODE)] = fixture_credential((*APPROVED_COLUMNS, "extra_approved_by_grant"))
        extra_grant = grants()
        extra_grant[(TEST_SUBJECT, NS, CODE)] = fixture_grant((*APPROVED_COLUMNS, "extra_approved_by_grant"))
        with pytest.raises(SdmExecutionRefused) as refused:
            resolve(extra_grant, credential)
        assert refused.value.reason == "credential-scope-overbroad"


class TestScopeStores:
    """文件型门店记录来源、有效期与凭据版本；未知键与坏记录一律不可用。"""

    def write_stores(
        self, tmp_path: Path, subject_doc: dict[str, Any], credential_doc: dict[str, Any]
    ) -> tuple[Path, Path]:
        subject_path = tmp_path / "subject-scope-store.json"
        credential_path = tmp_path / "credential-scope-store.json"
        subject_path.write_text(json.dumps(subject_doc), encoding="utf-8")
        credential_path.write_text(json.dumps(credential_doc), encoding="utf-8")
        return subject_path, credential_path

    def test_the_stores_serve_the_recorded_fields(self, tmp_path: Path) -> None:
        subject_doc = {
            NS: {CODE: {TEST_SUBJECT: dict(fixture_grant(APPROVED_COLUMNS))}},
        }
        credential_doc = {NS: {CODE: dict(fixture_credential(APPROVED_COLUMNS))}}
        subject_path, credential_path = self.write_stores(tmp_path, subject_doc, credential_doc)
        grant = SubjectScopeStore(subject_path).subject_grant(TEST_SUBJECT, NS, CODE)
        assert grant == SubjectGrant(
            model_code=CODE,
            readable_columns=frozenset(APPROVED_COLUMNS),
            row_policy_ref="fixture-row-policy",
            source="fixture-subject-store",
            authorization_version="v1",
            valid_until=4102444800.0,
        )
        scope = CredentialScopeStore(credential_path).credential_scope(NS, CODE)
        assert scope == CredentialScope(
            model_code=CODE,
            reachable_columns=frozenset(APPROVED_COLUMNS),
            row_policy_ref="fixture-row-policy",
            source="fixture-credential-store",
            credential_version="v1",
            valid_until=4102444800.0,
        )

    def test_unknown_keys_are_unavailable(self, tmp_path: Path) -> None:
        subject_path, credential_path = self.write_stores(
            tmp_path,
            {NS: {CODE: {TEST_SUBJECT: dict(fixture_grant(APPROVED_COLUMNS))}}},
            {NS: {CODE: dict(fixture_credential(APPROVED_COLUMNS))}},
        )
        store = SubjectScopeStore(subject_path)
        with pytest.raises(ScopeEvidenceUnavailable):
            store.subject_grant(OTHER_SUBJECT, NS, CODE)
        with pytest.raises(ScopeEvidenceUnavailable):
            store.subject_grant(TEST_SUBJECT, OTHER_NAMESPACE, CODE)
        with pytest.raises(ScopeEvidenceUnavailable):
            store.subject_grant(TEST_SUBJECT, NS, "S-other-model")
        with pytest.raises(ScopeEvidenceUnavailable):
            CredentialScopeStore(credential_path).credential_scope(NS, "S-other-model")

    def test_malformed_records_are_unavailable(self, tmp_path: Path) -> None:
        bad_columns = {NS: {CODE: {TEST_SUBJECT: {"rowPolicyRef": "p", "validUntil": 4102444800.0}}}}
        bad_validity = {
            NS: {CODE: {TEST_SUBJECT: dict(fixture_grant(APPROVED_COLUMNS), validUntil="soon")}},
        }
        for document in (bad_columns, bad_validity):
            subject_path, _ = self.write_stores(tmp_path, document, {})
            with pytest.raises(ScopeEvidenceUnavailable):
                SubjectScopeStore(subject_path).subject_grant(TEST_SUBJECT, NS, CODE)
        bad_credential = {NS: {CODE: {"reachableColumns": "id"}}}
        _, credential_path = self.write_stores(tmp_path, {}, bad_credential)
        with pytest.raises(ScopeEvidenceUnavailable):
            CredentialScopeStore(credential_path).credential_scope(NS, CODE)

    def test_the_store_file_is_validated_at_assembly_time(self, tmp_path: Path) -> None:
        with pytest.raises(ScopeEvidenceUnavailable):
            SubjectScopeStore(tmp_path / "missing.json")
        with pytest.raises(ScopeEvidenceUnavailable):
            CredentialScopeStore(tmp_path / "missing.json")
        broken = tmp_path / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with pytest.raises(ScopeEvidenceUnavailable):
            SubjectScopeStore(broken)
