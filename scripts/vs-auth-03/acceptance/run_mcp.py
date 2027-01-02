# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-AUTH-03 HTTP MCP route acceptance (task 2.1).

Starts the real ``coa-local-http-mcp`` process with both issuers registered and
drives ``tools/call describe_schema`` with each platform's own tokens. The MCP
route re-runs the whole chain per request: transport source checks, one Bearer
credential, the shared token validator, the MCP client allow-list, per-request
principal resolution, then the tool's own namespace and Cedar authorization.

An authorized call therefore proves the MCP route accepts both platforms' MCP
client tokens and reaches an ``ALLOWED`` decision. The data stage behind that
decision needs a Fuseki endpoint that this environment does not provide, so an
authorized call is expected to record ``ALLOWED`` followed by a discovery
failure; the summary reports that boundary instead of hiding it. Cross-domain
calls must stop before any data read.

Tokens stay in this process; only sanitized status, reject layer, decision code
and counters are written to ``acceptance/out``.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]


def load_module(name: str, path: Path) -> ModuleType:
    """Import one acceptance helper module under a unique name."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


matrix = load_module("vs_auth03_matrix", HERE / "run_matrix.py")  # this change's fixtures and helpers

OUT = matrix.OUT
RETAIL = matrix.RETAIL
LOGISTICS = matrix.LOGISTICS
MCP_PORT = int(os.environ.get("COA_VSAUTH03_MCP_PORT", "8933"))
AUDIT = OUT / "audit-mcp.jsonl"


def log(message: str) -> None:
    """Print one progress line with a monotonic timestamp."""
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


@dataclass
class McpCase:
    """One MCP tool call with its expected guard or authorization outcome."""

    name: str
    platform: str
    namespace: str = RETAIL
    header: str | None = None
    duplicate: bool = False
    status: int = 200
    layers: tuple[str, ...] = ("",)
    decision: str = ""
    code: str = ""


@dataclass
class McpEvidence:
    """Sanitized outcome of one MCP case."""

    platform: str
    name: str
    namespace: str
    status: int
    reject_layer: str
    decision_code: str
    code: str
    detail: str
    base_reads: int
    probe_calls: int
    expected_status: int
    expected_layers: list[str]
    passed: bool
    failures: list[str] = field(default_factory=list)


class McpServer:
    """One ``coa-local-http-mcp`` process on a loopback port with its audit file."""

    def __init__(self, oidc_config: Path, trust: Path, state: Path) -> None:
        self._audit = AUDIT
        self._audit.write_text("", encoding="utf-8")
        self._seen = 0
        env = matrix.auth_env()
        env["COA_VS01_READER_USER"] = os.environ.get("COA_VS01_READER_USER") or "coa-vs-auth03-reader"
        env["COA_VS01_READER_PASSWORD"] = os.environ.get("COA_VS01_READER_PASSWORD") or secrets.token_urlsafe(24)
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "coa_mcp.local_http.main",
                "--host",
                "127.0.0.1",
                "--port",
                str(MCP_PORT),
                "--oidc-config",
                str(oidc_config),
                "--trust-config",
                str(trust),
                "--state",
                str(state),
                "--mcp-allowed-client",
                "coa-local-mcp",
                "--mcp-allowed-client",
                "coa-casdoor-mcp",
                "--audit-jsonl",
                str(self._audit),
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.time() + 45
        while time.time() < deadline:
            if self._process.poll() is not None:
                output = self._process.stdout.read() if self._process.stdout else ""
                raise SystemExit(f"mcp exited early: {output[-600:]}")
            try:
                status, _ = self.call(RETAIL, None)
            except OSError:
                time.sleep(0.3)
                continue
            if status == 401:
                self._seen = len(self._audit.read_text(encoding="utf-8").splitlines())
                return
            time.sleep(0.3)
        raise SystemExit("mcp did not become ready")

    def call(self, namespace: str, header: str | None, *, duplicate: bool = False) -> tuple[int, dict[str, Any]]:
        """One ``tools/call describe_schema`` POST; raw client keeps duplicate headers exact."""
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "describe_schema", "arguments": {"namespaceId": namespace}},
            }
        ).encode("utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", MCP_PORT, timeout=60)
        try:
            connection.putrequest("POST", "/mcp")
            connection.putheader("Accept", "application/json, text/event-stream")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(len(body)))
            if header is not None:
                connection.putheader("Authorization", header)
                if duplicate:
                    connection.putheader("Authorization", header)
            connection.endheaders(body)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"raw": raw[:400]}
            return response.status, payload
        finally:
            connection.close()

    def _new_audit_record(self) -> dict[str, Any]:
        deadline = time.time() + 5
        while time.time() < deadline:
            lines = self._audit.read_text(encoding="utf-8").splitlines()
            if len(lines) > self._seen:
                self._seen = len(lines)
                return json.loads(lines[-1])
            time.sleep(0.1)
        raise SystemExit("mcp produced no audit record for the last request")

    def run(self, case: McpCase) -> McpEvidence:
        """Execute one case and compare status, reject layer and decision code."""
        status, _ = self.call(case.namespace, case.header, duplicate=case.duplicate)
        audit = self._new_audit_record()
        failures: list[str] = []
        if status != case.status:
            failures.append(f"status {status} != {case.status}")
        layer = str(audit.get("reject_layer", ""))
        if layer not in case.layers:
            failures.append(f"layer {layer!r} not in {list(case.layers)}")
        if case.decision and str(audit.get("decision_code", "")) != case.decision:
            failures.append(f"decision {audit.get('decision_code')!r} != {case.decision!r}")
        if case.code and str(audit.get("code", "")) != case.code:
            failures.append(f"code {audit.get('code')!r} != {case.code!r}")
        return McpEvidence(
            platform=case.platform,
            name=case.name,
            namespace=case.namespace,
            status=status,
            reject_layer=layer,
            decision_code=str(audit.get("decision_code", "")),
            code=str(audit.get("code", "")),
            detail=str(audit.get("detail", "")),
            base_reads=int(audit.get("base_reads", 0)),
            probe_calls=int(audit.get("probe_calls", 0)),
            expected_status=case.status,
            expected_layers=list(case.layers),
            passed=not failures,
            failures=failures,
        )

    def close(self) -> None:
        """Stop the process and release the port."""
        self._process.terminate()
        try:
            self._process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=20)


def mcp_cases(tokens: dict[str, dict[str, str]]) -> list[McpCase]:
    """The MCP-route matrix shared by both platforms."""
    auth_failed = ("authentication-failed",)
    allowed = ("", "discovery-failed")
    cases: list[McpCase] = []
    for platform in ("keycloak", "casdoor"):
        cases += [
            McpCase("missing_authorization", platform, header=None, status=401, layers=auth_failed),
            McpCase(
                "duplicate_authorization",
                platform,
                header=matrix.bearer(tokens[platform]["mcp"]),
                duplicate=True,
                status=401,
                layers=auth_failed,
            ),
            McpCase(
                "tampered_signature",
                platform,
                header=matrix.bearer(matrix.tamper(tokens[platform]["mcp"])),
                status=401,
                layers=auth_failed,
            ),
            McpCase(
                "web_client_token_not_permitted",
                platform,
                header=matrix.bearer(tokens[platform]["web"]),
                status=401,
                layers=auth_failed,
            ),
            McpCase(
                "mcp_client_authorized_domain",
                platform,
                header=matrix.bearer(tokens[platform]["mcp"]),
                layers=allowed,
                decision="ALLOWED",
            ),
            McpCase(
                "mcp_client_cross_domain",
                platform,
                namespace=LOGISTICS,
                header=matrix.bearer(tokens[platform]["mcp"]),
                layers=("cedar-denied", "namespace-restricted"),
                code="NAMESPACE_UNAVAILABLE",
            ),
        ]
    cases.append(
        McpCase(
            "casdoor_client_id_audience_fallback",
            "casdoor",
            header=matrix.bearer(tokens["casdoor"]["no_resource"]),
            status=401,
            layers=auth_failed,
        )
    )
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state",
        type=Path,
        default=OUT / "state",
        help="model state directory for the MCP process; the data stage needs control.sqlite3 and a Fuseki endpoint",
    )
    args = parser.parse_args()

    missing = [name for name in matrix.REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"missing environment: {', '.join(missing)}")

    keycloak: ModuleType = matrix.load_module("vs_auth02_login", REPO_ROOT / "scripts/vs-auth-02/acceptance/login.py")
    casdoor: ModuleType = matrix.load_module(
        "vs_auth03_casdoor_login", REPO_ROOT / "scripts/vs-auth-03/casdoor/login.py"
    )

    paths = matrix.prepare()
    matrix.ensure_keycloak_user(keycloak)
    tokens = matrix.collect_tokens(keycloak, casdoor)
    for platform in ("keycloak", "casdoor"):
        matrix.bind_subject(platform, paths, tokens)

    args.state.mkdir(parents=True, exist_ok=True)
    server = McpServer(paths["both"], paths["trust"], args.state)
    log(f"mcp route ready on http://127.0.0.1:{MCP_PORT}/mcp (both issuers)")
    evidence: list[McpEvidence] = []
    try:
        for case in mcp_cases(tokens):
            evidence.append(server.run(case))
    finally:
        server.close()

    data_stage = [
        f"{item.platform}:{item.name}"
        for item in evidence
        if item.decision_code == "ALLOWED" and item.reject_layer == "discovery-failed"
    ]
    summary = {
        "change": "vs-auth-003-casdoor-oidc",
        "task": "2.1",
        "route": f"http://127.0.0.1:{MCP_PORT}/mcp",
        "tool": "describe_schema",
        "cases": len(evidence),
        "passed": sum(1 for item in evidence if item.passed),
        "failed": [item.name for item in evidence if not item.passed],
        "authorized_but_discovery_failed": data_stage,
        "evidence": [item.__dict__ for item in evidence],
    }
    matrix.write_json(OUT / "mcp-summary.json", summary)

    for item in evidence:
        mark = "PASS" if item.passed else "FAIL"
        print(
            f"{mark} [{item.platform}] {item.name}: {item.status} {item.reject_layer or 'allowed'}"
            f" decision={item.decision_code or '-'} code={item.code or '-'}",
            flush=True,
        )
        for failure in item.failures:
            print(f"     {failure}", flush=True)
    log(f"{summary['passed']}/{summary['cases']} MCP cases passed; summary: {OUT / 'mcp-summary.json'}")
    if summary["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
