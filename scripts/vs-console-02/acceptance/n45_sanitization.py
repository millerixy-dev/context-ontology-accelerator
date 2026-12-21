# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task 4.5: sanitization and audit-field verification over the evidence set.

Scans every ``*.jsonl`` evidence file under ``acceptance/out/`` for
credentials, raw tokens, full email addresses and stack traces, and verifies
that every live ``audit.jsonl`` entry carries a sanitized correlation ID
(``request_id``). One evidence line records the outcome.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ACCEPTANCE = Path(__file__).resolve().parent
OUT = ACCEPTANCE / "out"

PATTERNS = {
    "bearer": re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}"),
    "password_field": re.compile(r"(?i)(password|secret|credential)s?\"\s*[:=]"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "stack_hint": re.compile(r"(Traceback|\.py\", line \d+)"),
}


def main() -> None:
    issues: list[dict[str, object]] = []
    audit_total = audit_with_request_id = 0
    files = sorted(OUT.glob("*.jsonl"))
    total_lines = 0
    for path in files:
        for lineno, line in enumerate(path.open(encoding="utf-8"), 1):
            total_lines += 1
            for name, pattern in PATTERNS.items():
                if pattern.search(line):
                    issues.append({"file": path.name, "line": lineno, "kind": name})
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if path.name == "audit.jsonl":
                audit_total += 1
                if entry.get("request_id"):
                    audit_with_request_id += 1
    ok = not issues and audit_total > 0 and audit_total == audit_with_request_id
    with (OUT / "n45-sanitization.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "case": "n45.sanitization-and-audit-fields",
                    "expected": "no credentials/tokens/emails/stacks in evidence; every audit entry has request_id",
                    "actual": json.dumps(
                        {
                            "files": len(files),
                            "lines": total_lines,
                            "audit_entries": audit_total,
                            "audit_with_request_id": audit_with_request_id,
                            "issues": issues[:5],
                        }
                    ),
                    "ok": ok,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    print(f"sanitization check: {'PASS' if ok else 'FAIL'} ({total_lines} lines scanned)")


if __name__ == "__main__":
    main()
