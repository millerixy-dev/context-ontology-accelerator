# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Task 3.1 evidence: the full chain reaches no AWS-managed endpoint.

Two independent probes, both printed as one evidence line to
~/.coa-vs-onto-engine-local/evidence/no-aws-endpoints.jsonl:

1. Environment audit — the running Engine (uvicorn) and entry
   (api_entry.py) processes' AWS_* variables must contain no amazonaws.com
   endpoint and no session token; every AWS_ENDPOINT_URL_* must be loopback.
2. Connection audit — for a live window (default 20s, overlapping real
   traffic when the acceptance suites run), ``lsof`` on both PIDs must show
   only loopback/loopback peers; any non-loopback remote peer fails the audit.
   Both processes bind loopback (Engine ``--host 127.0.0.1``, entry default),
   and AWS_EC2_METADATA_DISABLED=true is asserted so the metadata service is
   never consulted either.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

STATE_DIR = Path(os.getenv("COA_VS_ONTO_ENGINE_STATE", str(Path.home() / ".coa-vs-onto-engine-local")))
EVIDENCE = STATE_DIR / "evidence" / "no-aws-endpoints.jsonl"
WINDOW_SECONDS = int(os.getenv("COA_AWS_AUDIT_WINDOW", "20"))


def _pids() -> dict[str, int]:
    pids: dict[str, int] = {}
    probe = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    for line in probe.splitlines():
        pid, _, command = line.strip().partition(" ")
        if "api_entry.py" in command and "entry" not in pids:
            pids["entry"] = int(pid)
        if "uvicorn" in command and "coa_ontology.main:app" in command and "engine" not in pids:
            pids["engine"] = int(pid)
    return pids


def _env_audit(pid: int) -> tuple[bool, list[str]]:
    raw = subprocess.run(["ps", "eww", "-o", "command=", str(pid)], capture_output=True, text=True).stdout
    findings: list[str] = []
    aws_vars: dict[str, str] = {}
    for token in raw.split():
        if token.startswith("AWS_") and "=" in token:
            key, _, value = token.partition("=")
            aws_vars[key] = value
    if "AWS_SESSION_TOKEN" in aws_vars:
        findings.append("AWS_SESSION_TOKEN present")
    if os.environ.get("AWS_EC2_METADATA_DISABLED") != "true" and aws_vars.get("AWS_EC2_METADATA_DISABLED") != "true":
        findings.append("AWS_EC2_METADATA_DISABLED not true")
    for key, value in aws_vars.items():
        if "amazonaws.com" in value:
            findings.append(f"{key} points at amazonaws.com")
        if key.startswith("AWS_ENDPOINT_URL") and not re.match(r"https?://(127\.0\.0\.1|localhost|\[::1\])", value):
            findings.append(f"{key} is not loopback: {value}")
    endpoints = {k: v for k, v in aws_vars.items() if k.startswith("AWS_ENDPOINT_URL")}
    return not findings, findings + [f"{k}={v}" for k, v in sorted(endpoints.items())]


def _connection_audit(pids: dict[str, int]) -> tuple[bool, list[str]]:
    findings: list[str] = []
    deadline = time.monotonic() + WINDOW_SECONDS
    seen_remote: set[str] = set()
    while time.monotonic() < deadline:
        raw = subprocess.run(
            ["lsof", "-a", "-n", "-P", "-i", "-p", ",".join(str(p) for p in pids.values())],
            capture_output=True,
            text=True,
        ).stdout
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 9:
                continue
            for side in parts[8:]:
                host, _, port = side.rpartition(":")
                if host and host not in ("127.0.0.1", "localhost", "[::1]", "*") and not host.startswith("127."):
                    seen_remote.add(f"{host}:{port} ({parts[0]})")
        time.sleep(1.0)
    if seen_remote:
        findings.extend(sorted(seen_remote))
    return not findings, findings


def main() -> int:
    pids = _pids()
    if set(pids) != {"engine", "entry"}:
        print(f"aws-audit: expected engine+entry processes, found {pids}", flush=True)
        return 1
    env_ok, env_findings = True, []
    for name, pid in pids.items():
        ok, found = _env_audit(pid)
        env_ok = env_ok and ok
        env_findings.extend([f"{name}: {f}" for f in found])
    conn_ok, conn_findings = _connection_audit(pids)
    passed = env_ok and conn_ok
    record = {
        "case": "no-aws-endpoints",
        "pass": passed,
        "windowSeconds": WINDOW_SECONDS,
        "pids": {k: v for k, v in pids.items()},
        "envFindings": env_findings,
        "nonLoopbackPeers": conn_findings,
        "note": (
            "AWS_ENDPOINT_URL_* are the compatible backends; no amazonaws.com endpoint, "
            "no session token, no non-loopback peer during the window"
        ),
    }
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with open(EVIDENCE, "a") as fh:
        fh.write(json.dumps(record) + "\n")
    print(("PASS " if passed else "FAIL ") + "no-aws-endpoints", flush=True)
    for finding in env_findings:
        print("     env:", finding, flush=True)
    for finding in conn_findings:
        print("     conn:", finding, flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
