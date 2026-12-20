# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""报告汇总与分类单测。"""

from __future__ import annotations

import json
from pathlib import Path

from poc_driver.config import DOMAINS
from poc_driver.report import ADAPT, BLOCK, DIRECT, NOT_VERIFIED, classify, summarize


def _record(**changes: object) -> dict[str, object]:
    record: dict[str, object] = {
        "run_id": "unit",
        "backend": "A",
        "timestamp": "2026-12-20T00:00:00+00:00",
        "case_id": "P04",
        "subject": "admin",
        "domain": "R",
        "action": "viewOntology",
        "stage": "cedar",
        "expected": "allow",
        "actual": "allow",
    }
    record.update(changes)
    return record


def test_classify_decisions_and_product_gap() -> None:
    assert classify(_record()) == DIRECT
    assert classify(_record(expected="deny", actual="deny")) == DIRECT
    assert classify(_record(expected="allow", actual="deny")) == BLOCK
    assert classify(_record(actual="not-verified")) == NOT_VERIFIED
    assert (
        classify(
            _record(
                case_id="F04",
                stage="default-missing",
                expected="product requires deny",
                actual="allow",
                matches_product_expectation=False,
            )
        )
        == ADAPT
    )
    corrupt = _record(
        case_id="F04",
        stage="default-corrupt",
        expected="product requires deny",
        actual="deny",
    )
    assert classify(corrupt) == DIRECT


def test_classify_signature_difference_for_b() -> None:
    b_negative = _record(
        case_id="SIG-B-rejected",
        backend="B",
        subject="",
        domain="",
        action="",
        stage="signature",
        expected="rejected",
        actual="accepted",
    )
    assert classify(b_negative) == ADAPT
    assert classify(dict(b_negative, backend="A", case_id="SIG-A-rejected")) == BLOCK


def test_classify_f01_first_allowed_after_convergence() -> None:
    record = _record(
        case_id="F01",
        subject="bob",
        action="",
        stage="revocation",
        expected="first decision may be stale; stable deny required",
        actual="first_allowed=True; second_allowed=False; converged=True; samples=2",
        first_decision={"allowed": True},
        stable_decision={"allowed": False},
    )
    assert classify(record) == ADAPT
    assert classify(dict(record, actual="first_allowed=True; converged=False")) == BLOCK


def test_classify_writes_partial_write_is_blocking() -> None:
    p07 = _record(
        case_id="P07",
        action="",
        stage="conditional-update",
        expected="ConditionalCheckFailedException; version stays 2",
        actual="stale=ConditionalCheckFailedException; version=2",
        error_type="ConditionalCheckFailedException",
    )
    assert classify(p07) == DIRECT
    p08 = _record(
        case_id="P08",
        action="",
        stage="transaction",
        expected="TransactionCanceledException; no partial write",
        actual="error=TransactionCanceledException; new_key_exists=False",
        error_type="TransactionCanceledException",
        readback={"new_item": None},
    )
    assert classify(p08) == DIRECT
    assert classify(dict(p08, actual="error=TransactionCanceledException; new_key_exists=True")) == BLOCK


def test_classify_p08_index_state_is_direct() -> None:
    record = _record(
        case_id="P08",
        action="",
        stage="index-state",
        expected="isolated test keys visible",
        actual="{'PrincipalIndex': {'projection': 'ALL', 'items': 1, 'pages': 1}}",
    )
    assert classify(record) == DIRECT
    assert classify(dict(record, actual="{}")) == BLOCK


def test_classify_role_policy_probe_and_service_stop() -> None:
    p02 = _record(
        case_id="P02",
        action="",
        stage="role-resolution",
        expected="roles resolved from table",
        actual="global=0 resource=1",
        readback={"global_roles": [], "resource_roles": [{"role": "data-steward"}], "policies_nonempty": True},
    )
    assert classify(p02) == DIRECT
    p03 = _record(
        case_id="P03",
        action="",
        stage="policy-load",
        expected="non-empty policy text from Roles table",
        actual="non-empty",
        visibility={"policies_nonempty": True},
    )
    assert classify(p03) == DIRECT
    f07 = _record(
        case_id="F07",
        subject="multi",
        action="",
        stage="isolation",
        expected="probe only target UUID when allowed",
        actual=str([DOMAINS["R"]]),
        probe_calls=1,
    )
    assert classify(f07) == DIRECT
    assert classify(dict(f07, actual=str([DOMAINS["L"]]))) == BLOCK
    f05 = _record(
        case_id="F05",
        subject="admin",
        domain="R",
        action="",
        stage="service-stop",
        expected="deny; no probe",
        actual="deny",
        reject_layer="service-unavailable",
        probe_calls=0,
    )
    assert classify(f05) == DIRECT
    assert classify(dict(f05, reject_layer="cedar-denied")) == ADAPT


def test_summarize_uses_latest_record_and_flags_missing_backend(tmp_path: Path) -> None:
    old = _record(actual="deny", timestamp="2026-12-20T00:00:00+00:00")
    new = _record(actual="allow", timestamp="2026-12-20T00:01:00+00:00")
    (tmp_path / "P04.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in (old, new)) + "\n",
        encoding="utf-8",
    )
    result = summarize(tmp_path)
    assert result["backends"]["A"]["executed"] is True
    assert result["backends"]["A"]["records"] == 2
    assert result["backends"]["A"]["latest_records"] == 1
    assert result["backends"]["A"]["counts"] == {DIRECT: 1}
    assert result["backends"]["B"]["executed"] is False
    assert "B 轮未执行" in " ".join(result["differences"])
    assert result["completed"] is False


def test_summarize_reports_backend_differences(tmp_path: Path) -> None:
    for backend, actual in (("A", "allow"), ("B", "deny")):
        record = _record(backend=backend, expected="allow", actual=actual)
        (tmp_path / f"P04-{backend}.jsonl").write_text(
            json.dumps(record, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    result = summarize(tmp_path)
    assert result["completed"] is True
    assert any(item.startswith("P04:") for item in result["differences"])
