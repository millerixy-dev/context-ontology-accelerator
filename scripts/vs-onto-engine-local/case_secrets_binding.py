# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Task 2.2 verification: native binding verdicts against the compat endpoint.

Spawns ``deploy/macos/vs-onto-engine-local/secrets_endpoint.py`` on an ephemeral
loopback port with a controlled two-entry credentials file, points boto3's
service-level endpoint env vars at it (the same variables the script exports
for the entry and scan-worker processes), then asserts the native
``check_secret_namespace_binding`` verdicts the assembly depends on:

  1. entry tagged with this namespace          -> ok / bound
  2. entry tagged with another namespace       -> refused / not-listed
  3. unknown ARN (ResourceNotFound, HTTP 400)  -> refused / unverifiable, NOT retryable
  4. no credentialSecretArn                    -> ok / no-secret
  5. deployment account via the STS compat     -> 000000000000

Evidence lands in ~/.coa-vs-onto-engine-local/evidence/secrets-binding-cases.jsonl.
Credential values are never printed.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from coa_common.secret_binding import check_secret_namespace_binding, deployment_account_id

REPO_ROOT = Path(__file__).resolve().parents[2]
ENDPOINT_SCRIPT = REPO_ROOT / "deploy" / "macos" / "vs-onto-engine-local" / "secrets_endpoint.py"
EVIDENCE_DIR = Path.home() / ".coa-vs-onto-engine-local" / "evidence"
HOST_KEY = "SECRETS_ENDPOINT_HOST"
PORT_KEY = "SECRETS_ENDPOINT_PORT"
CREDENTIALS_KEY = "JDBC_CREDENTIALS_FILE"

NS_A = "33333333-3333-4333-8333-333333333333"
NS_B = "44444444-4444-4444-8444-444444444444"
TAG_KEY = "coa:namespace"

ENTRIES = [
    {
        "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01",
        "username": "pc_app",
        "password": "case-only-password-not-a-real-secret",
        "tags": {TAG_KEY: NS_A},
    },
    {
        "arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/other-db-AbCdEf",
        "username": "other_user",
        "password": "case-only-password-not-a-real-secret-2",
        "tags": {TAG_KEY: NS_B},
    },
]


class Case:
    def __init__(self, name: str, check):
        self.name = name
        self.check = check


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_credentials(tmp_dir: Path) -> Path:
    file = tmp_dir / "case-jdbc-credentials.json"
    file.write_text(json.dumps({"version": 1, "secrets": ENTRIES}), encoding="utf-8")
    file.chmod(0o600)
    return file


def _wait_ping(url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"endpoint did not become ready at {url}")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    evidence_path = EVIDENCE_DIR / "secrets-binding-cases.jsonl"

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="vsjdbc-secrets-cases-") as tmp:
        credentials_file = _write_credentials(Path(tmp))
        env = {
            **os.environ,
            HOST_KEY: "127.0.0.1",
            PORT_KEY: str(port),
            CREDENTIALS_KEY: str(credentials_file),
            # Same service-level endpoint vars the script exports for the entry
            # and scan-worker processes (task 2.2 pointing).
            "AWS_ENDPOINT_URL_SECRETS_MANAGER": base,
            "AWS_ENDPOINT_URL_STS": base,
            "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "AWS_DEFAULT_REGION": "us-east-1",
            "AWS_REGION": "us-east-1",
            "AWS_EC2_METADATA_DISABLED": "true",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "HTTP_PROXY": "",
            "HTTPS_PROXY": "",
            "http_proxy": "",
            "https_proxy": "",
        }
        proc = subprocess.Popen(
            [sys.executable, str(ENDPOINT_SCRIPT)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # The verdicts run in THIS process: same service-level endpoint vars,
        # or boto3 would silently hit real AWS (the trap the native clients
        # face without the pointing, per secret_binding's own docstring).
        os.environ["AWS_ENDPOINT_URL_SECRETS_MANAGER"] = base
        os.environ["AWS_ENDPOINT_URL_STS"] = base
        results: list[dict] = []
        try:
            _wait_ping(f"{base}/ping")
            cases = [
                Case("bound", lambda: check_secret_namespace_binding(ENTRIES[0]["arn"], NS_A)),
                Case("not-listed", lambda: check_secret_namespace_binding(ENTRIES[1]["arn"], NS_A)),
                Case(
                    "unknown-arn",
                    lambda: check_secret_namespace_binding(
                        "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/missing-000000", NS_A
                    ),
                ),
                Case("no-secret", lambda: check_secret_namespace_binding(None, NS_A)),
            ]
            for case in cases:
                verdict = case.check()
                results.append(
                    {"case": case.name, "ok": verdict.ok, "reason": verdict.reason, "retryable": verdict.retryable}
                )
            account = deployment_account_id()
            results.append({"case": "sts-account", "account": account})
            # Task 2.3 contrast: with the dependency UNREACHABLE the same check
            # must be retryable (native route maps that to 503), while the
            # unbound-credential refusals above are definite (mapped to 400).
            dead_port = _free_port()
            os.environ["AWS_ENDPOINT_URL_SECRETS_MANAGER"] = f"http://127.0.0.1:{dead_port}"
            try:
                verdict = check_secret_namespace_binding(ENTRIES[0]["arn"], NS_A)
                results.append(
                    {
                        "case": "endpoint-unreachable",
                        "ok": verdict.ok,
                        "reason": verdict.reason,
                        "retryable": verdict.retryable,
                    }
                )
            finally:
                os.environ["AWS_ENDPOINT_URL_SECRETS_MANAGER"] = base
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    failures = []
    for r in results:
        if r.get("case") == "bound":
            ok = r["ok"] and r["reason"] == "bound"
        elif r.get("case") == "not-listed":
            ok = not r["ok"] and r["reason"] == "not-listed" and not r["retryable"]
        elif r.get("case") == "unknown-arn":
            ok = not r["ok"] and r["reason"] == "unverifiable" and not r["retryable"]
        elif r.get("case") == "no-secret":
            ok = r["ok"] and r["reason"] == "no-secret"
        elif r.get("case") == "sts-account":
            ok = r["account"] == "000000000000"
        elif r.get("case") == "endpoint-unreachable":
            ok = not r["ok"] and r["reason"] == "unverifiable" and r["retryable"]
        else:
            ok = False
        r["pass"] = ok
        if not ok:
            failures.append(r)

    with open(evidence_path, "a", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r) + "\n")

    for r in results:
        print(f"  case {r['case']}: {'PASS' if r['pass'] else 'FAIL'} {r}")
    if failures:
        print(f"FAIL: {len(failures)}/{len(results)} case(s) failed", file=sys.stderr)
        return 1
    print(f"all {len(results)} secrets-binding cases passed; evidence -> {evidence_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
