# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-AUTH-03 dual-platform acceptance matrix (task 2.1).

One command drives the whole matrix against the live loopback verify probe,
which shares the local API authorization chain (token validator, OIDC identity
provider, Cedar authorization service):

1. Keycloak configuration: unbound rejection, binding, authorized-domain
   access, cross-domain rejection, token rejection matrix, expired token,
   foreign-issuer token;
2. Casdoor configuration: the same matrix plus the client-id audience fallback
   that appears when the client sends no RFC 8707 ``resource``;
3. switch back to the Keycloak configuration: the original Keycloak user still
   reaches the authorized domain and Casdoor tokens are refused;
4. key-source dependency fault: an unreachable JWKS address with no cache is a
   503 that never reads a binding.

Every login is a real authorization-code + PKCE S256 exchange against the live
identity platform. Tokens stay in this process; only sanitized status, reject
layer and read counters are written to ``acceptance/out``.

``--serve`` prepares the same fixtures, binds both subjects and keeps one probe
with both issuers registered on ``COA_VSAUTH03_BROWSER_PROBE_PORT`` for the
browser acceptance suite in ``packages/web-app/tests/vs-auth-03``.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import requests
from botocore.config import Config

REPO_ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "out"
PRINCIPAL = "vs-auth03"
RETAIL = "11111111-1111-4111-8111-111111111111"
LOGISTICS = "22222222-2222-4222-8222-222222222222"
KEYCLOAK_BASE = os.environ.get("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
KEYCLOAK_REALM = "coa-local-test"
KEYCLOAK_ISSUER = f"{KEYCLOAK_BASE}/realms/{KEYCLOAK_REALM}"
KEYCLOAK_USER = "vs-auth03-acceptance"
CASDOOR_STATE = Path(os.environ.get("COA_VSAUTH03_STATE", str(Path.home() / ".coa-vs-auth03-casdoor")))
PROBE_PORT = int(os.environ.get("COA_VSAUTH03_PROBE_PORT", "8931"))
BROWSER_PROBE_PORT = int(os.environ.get("COA_VSAUTH03_BROWSER_PROBE_PORT", "8932"))
BINDING_TABLE = os.environ.get("COA_AUTH_OIDC_BINDING_TABLE", "coa-poc-oidc-bindings")

REQUIRED_ENV = (
    "COA_VSAUTH02_ADMIN_PASSWORD",
    "COA_VSAUTH02_TEST_PASSWORD",
    "COA_VSAUTH03_TEST_PASSWORD",
    "COA_AUTH_ACCESS_KEY_ID",
    "COA_AUTH_SECRET_ACCESS_KEY",
)


def log(message: str) -> None:
    """Print one progress line with a monotonic timestamp."""
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def load_module(name: str, path: Path) -> ModuleType:
    """Import one acceptance helper module under a unique name."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def auth_env() -> dict[str, str]:
    """The controlled ExtendDB environment shared by the CLI and the probe."""
    env = dict(os.environ)
    env.setdefault("COA_AUTH_ENDPOINT", "http://127.0.0.1:18080")
    env.setdefault("COA_AUTH_ENDPOINT_PORT", "18080")
    env.setdefault("COA_AUTH_REGION", "us-east-1")
    env.setdefault("COA_AUTH_ROLES_TABLE", "coa-poc-roles")
    env.setdefault("COA_AUTH_RRM_TABLE", "coa-poc-resource-role-mappings")
    env["COA_AUTH_TRUST_CONFIG"] = str(OUT / "trust.json")
    return env


def coa_auth(*args: str) -> dict[str, Any]:
    """Run one ``coa-auth`` administrative command and return its JSON result."""
    executable = Path(sys.executable).parent / "coa-auth"
    result = subprocess.run(
        [str(executable), *args],
        env=auth_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"coa-auth {' '.join(args)} failed: {result.stderr.strip()[:400]}")
    return json.loads(result.stdout)


def dynamodb() -> Any:
    """One low-level client on the controlled endpoint."""
    return boto3.client(
        "dynamodb",
        region_name=os.environ.get("COA_AUTH_REGION", "us-east-1"),
        endpoint_url=os.environ.get("COA_AUTH_ENDPOINT", "http://127.0.0.1:18080"),
        aws_access_key_id=os.environ["COA_AUTH_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
        config=Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 0}),
    )


def clear_binding(issuer: str, subject: str) -> None:
    """Remove this change's own binding row so the unbound phase is reproducible."""
    dynamodb().delete_item(TableName=BINDING_TABLE, Key={"PK": {"S": issuer}, "SK": {"S": subject}})


def free_port() -> int:
    """A loopback port that nothing listens on right now."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write one pretty JSON document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def ensure_keycloak_user(keycloak: ModuleType) -> None:
    """Create this change's own realm user with the session password (idempotent).

    The account is additive: VS-AUTH-02's own acceptance user is left
    untouched, and the password only ever arrives through the environment.
    """
    password = os.environ["COA_VSAUTH02_TEST_PASSWORD"]
    headers = {"Authorization": f"Bearer {keycloak.admin_token()}", "Content-Type": "application/json"}
    users_url = f"{KEYCLOAK_BASE}/admin/realms/{KEYCLOAK_REALM}/users"
    existing = requests.get(f"{users_url}?exact=true&username={KEYCLOAK_USER}", headers=headers, timeout=15).json()
    profile = {
        "username": KEYCLOAK_USER,
        "enabled": True,
        "emailVerified": True,
        "email": f"{KEYCLOAK_USER}@coa-local.invalid",
        # Keycloak 26.4 verifies the declarative profile on first login for
        # API-created users; missing names would force VERIFY_PROFILE.
        "firstName": "Acceptance",
        "lastName": "VsAuth03",
    }
    if existing:
        user_id = existing[0]["id"]
        requests.put(f"{users_url}/{user_id}", headers=headers, data=json.dumps(profile), timeout=15).raise_for_status()
        requests.put(
            f"{users_url}/{user_id}/reset-password",
            headers=headers,
            data=json.dumps({"type": "password", "value": password, "temporary": False}),
            timeout=15,
        ).raise_for_status()
        log(f"keycloak user ready (updated): {KEYCLOAK_USER}")
        return
    created = requests.post(
        users_url,
        headers=headers,
        data=json.dumps({**profile, "credentials": [{"type": "password", "value": password, "temporary": False}]}),
        timeout=15,
    )
    if created.status_code not in (201, 409):
        raise SystemExit(f"keycloak user create failed: {created.status_code} {created.text[:200]}")
    log(f"keycloak user ready (created): {KEYCLOAK_USER}")


def prepare() -> dict[str, Path]:
    """Write the trusted files this change owns and install its one grant."""
    OUT.mkdir(parents=True, exist_ok=True)
    trust = OUT / "trust.json"
    write_json(
        trust,
        {
            "version": 1,
            "principals": {
                PRINCIPAL: {
                    "user_id": PRINCIPAL,
                    "email": "",
                    "email_verified": False,
                    "enabled": True,
                }
            },
            "groups": {},
        },
    )
    casdoor_oidc: dict[str, Any] = json.loads((CASDOOR_STATE / "oidc.json").read_text(encoding="utf-8"))
    keycloak_oidc: dict[str, Any] = {
        "version": 1,
        "issuers": [
            {
                "issuer": KEYCLOAK_ISSUER,
                "jwks_uri": f"{KEYCLOAK_ISSUER}/protocol/openid-connect/certs",
                "clients": ["coa-local-web", "coa-local-mcp"],
                "audience": "coa-local-api",
            }
        ],
    }
    paths = {
        "trust": trust,
        "keycloak": OUT / "oidc-keycloak.json",
        "casdoor": OUT / "oidc-casdoor.json",
        "both": OUT / "oidc-both.json",
    }
    write_json(paths["keycloak"], keycloak_oidc)
    write_json(paths["casdoor"], casdoor_oidc)
    # The browser phase serves one probe with both issuers registered; the two
    # clients sets are disjoint, so the shared client allow-list stays valid.
    write_json(
        paths["both"],
        {"version": 1, "issuers": [keycloak_oidc["issuers"][0], casdoor_oidc["issuers"][0]]},
    )

    broken = free_port()
    write_json(
        OUT / "oidc-keycloak-nojwks.json",
        {
            "version": 1,
            "issuers": [{**keycloak_oidc["issuers"][0], "jwks_uri": f"http://127.0.0.1:{broken}/jwks"}],
        },
    )
    write_json(
        OUT / "oidc-casdoor-nojwks.json",
        {
            "version": 1,
            "issuers": [{**casdoor_oidc["issuers"][0], "jwks_uri": f"https://127.0.0.1:{broken}/jwks"}],
        },
    )
    paths["keycloak-nojwks"] = OUT / "oidc-keycloak-nojwks.json"
    paths["casdoor-nojwks"] = OUT / "oidc-casdoor-nojwks.json"

    tables = coa_auth("oidc", "init")
    log(f"binding table ready: {tables['binding_table']} ({tables['status']})")
    grant = coa_auth(
        "grant",
        "--principal-type",
        "User",
        "--principal-id",
        PRINCIPAL,
        "--resource-type",
        "Namespace",
        "--resource-id",
        RETAIL,
        "--role",
        "namespace-owner",
    )
    log(f"grant ready: {grant['PK']} {grant['SK']}")
    return paths


@dataclass
class Case:
    """One probe request with its expected outcome."""

    name: str
    namespace: str = RETAIL
    header: str | None = None
    duplicate: bool = False
    status: int = 200
    layer: str = ""
    binding_reads: int | None = None
    probe_calls: int | None = None


@dataclass
class Evidence:
    """Sanitized outcome of one case."""

    platform: str
    name: str
    namespace: str
    status: int
    reject_layer: str
    binding_reads: int
    base_reads: int
    probe_calls: int
    detail: str
    expected_status: int
    expected_layer: str
    passed: bool
    failures: list[str] = field(default_factory=list)


class Probe:
    """One loopback verify-probe process with its audit file."""

    def __init__(self, name: str, oidc_config: Path, trust: Path, *, port: int = PROBE_PORT) -> None:
        self._audit = OUT / f"audit-{name}.jsonl"
        self._audit.write_text("", encoding="utf-8")
        self._offset = 0
        self._port = port
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "coa_mcp.run_vs_auth02_probe",
                "--port",
                str(port),
                "--oidc-config",
                str(oidc_config),
                "--trust-config",
                str(trust),
                "--audit-jsonl",
                str(self._audit),
            ],
            env=auth_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.time() + 30
        while time.time() < deadline:
            if self._process.poll() is not None:
                output = self._process.stdout.read() if self._process.stdout else ""
                raise SystemExit(f"probe exited early: {output[-400:]}")
            try:
                status, _ = self.request(RETAIL, None)
            except OSError:
                time.sleep(0.3)
                continue
            if status == 401:
                return
            time.sleep(0.3)
        raise SystemExit("probe did not become ready")

    def request(self, namespace: str, header: str | None, *, duplicate: bool = False) -> tuple[int, dict[str, Any]]:
        """One GET against the probe; the readiness probe discards its audit line."""
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=20)
        try:
            connection.putrequest("GET", f"/_verify/namespaces/{namespace}")
            if header is not None:
                connection.putheader("Authorization", header)
                if duplicate:
                    connection.putheader("Authorization", header)
            connection.endheaders()
            response = connection.getresponse()
            body = json.loads(response.read().decode("utf-8"))
            return response.status, body
        finally:
            connection.close()

    def run(self, platform: str, case: Case) -> Evidence:
        """Execute one case and compare status, layer and read counters."""
        status, body = self.request(case.namespace, case.header, duplicate=case.duplicate)
        audit = self._new_audit_record()
        failures: list[str] = []
        if status != case.status:
            failures.append(f"status {status} != {case.status}")
        if audit.get("reject_layer", "") != case.layer:
            failures.append(f"layer {audit.get('reject_layer')!r} != {case.layer!r}")
        if case.binding_reads is not None and audit.get("binding_reads") != case.binding_reads:
            failures.append(f"binding_reads {audit.get('binding_reads')} != {case.binding_reads}")
        if case.probe_calls is not None and audit.get("probe_calls") != case.probe_calls:
            failures.append(f"probe_calls {audit.get('probe_calls')} != {case.probe_calls}")
        if body.get("decision") not in {"allowed", "rejected"}:
            failures.append(f"unexpected body decision {body.get('decision')!r}")
        return Evidence(
            platform=platform,
            name=case.name,
            namespace=case.namespace,
            status=status,
            reject_layer=str(audit.get("reject_layer", "")),
            binding_reads=int(audit.get("binding_reads", 0)),
            base_reads=int(audit.get("base_reads", 0)),
            probe_calls=int(audit.get("probe_calls", 0)),
            detail=str(audit.get("detail", "")),
            expected_status=case.status,
            expected_layer=case.layer,
            passed=not failures,
            failures=failures,
        )

    def _new_audit_record(self) -> dict[str, Any]:
        lines = self._audit.read_text(encoding="utf-8").splitlines()
        if len(lines) <= self._offset:
            raise SystemExit("probe produced no audit record for the last request")
        record = json.loads(lines[-1])
        self._offset = len(lines)
        return record

    def close(self) -> None:
        """Stop the probe and release the port."""
        self._process.terminate()
        try:
            self._process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=15)

    def wait(self) -> None:
        """Block until the probe process exits on its own."""
        self._process.wait()


def bearer(token: str) -> str:
    """One well-formed Bearer header."""
    return f"Bearer {token}"


def tamper(token: str) -> str:
    """Flip the last signature character, keeping the token well formed."""
    last = "A" if token[-1] != "A" else "B"
    return token[:-1] + last


def rejection_cases(web_token: str, id_token: str) -> list[Case]:
    """The 401-class matrix shared by both platforms."""
    return [
        Case("missing_authorization", header=None, status=401, layer="authentication-failed", binding_reads=0),
        Case("malformed_token", header=bearer("not-a-jwt"), status=401, layer="authentication-failed", binding_reads=0),
        Case(
            "tampered_signature",
            header=bearer(tamper(web_token)),
            status=401,
            layer="authentication-failed",
            binding_reads=0,
        ),
        Case(
            "id_token_as_access_token",
            header=bearer(id_token),
            status=401,
            layer="authentication-failed",
            binding_reads=0,
        ),
        Case(
            "non_bearer_scheme", header=f"Basic {web_token}", status=401, layer="authentication-failed", binding_reads=0
        ),
        Case(
            "duplicate_authorization",
            header=bearer(web_token),
            duplicate=True,
            status=401,
            layer="authentication-failed",
            binding_reads=0,
        ),
    ]


def platform_issuer(platform: str, paths: dict[str, Path]) -> str:
    """The registered issuer string of one platform's trusted configuration."""
    if platform == "keycloak":
        return KEYCLOAK_ISSUER
    return str(json.loads(paths["casdoor"].read_text(encoding="utf-8"))["issuers"][0]["issuer"])


def bind_subject(platform: str, paths: dict[str, Path], tokens: dict[str, dict[str, str]]) -> None:
    """Bind this platform's verified subject to this change's principal (idempotent)."""
    issuer = platform_issuer(platform, paths)
    subject = tokens[platform]["sub"]
    bound = coa_auth(
        "oidc",
        "bind",
        "--issuer",
        issuer,
        "--subject",
        subject,
        "--user-id",
        PRINCIPAL,
        "--oidc-config",
        str(paths[platform]),
        "--operator",
        "vs-auth03",
    )
    log(f"{platform}: bound {subject[:8]}... to {PRINCIPAL} (idempotent={bound['idempotent']})")


def run_platform(
    platform: str,
    paths: dict[str, Path],
    tokens: dict[str, dict[str, str]],
) -> list[Evidence]:
    """Unbound rejection, binding, then the full matrix for one platform."""
    evidence: list[Evidence] = []
    clear_binding(platform_issuer(platform, paths), tokens[platform]["sub"])

    probe = Probe(f"{platform}-bound", paths[platform], paths["trust"])
    try:
        evidence.append(
            probe.run(
                platform,
                Case(
                    "unbound_authorized_domain",
                    header=bearer(tokens[platform]["web"]),
                    status=403,
                    layer="identity-denied",
                    binding_reads=1,
                    probe_calls=0,
                ),
            )
        )
    finally:
        probe.close()

    bind_subject(platform, paths, tokens)

    probe = Probe(f"{platform}-matrix", paths[platform], paths["trust"])
    try:
        evidence.append(
            probe.run(
                platform,
                Case(
                    "authorized_domain_web_client",
                    header=bearer(tokens[platform]["web"]),
                    binding_reads=1,
                    probe_calls=1,
                ),
            )
        )
        evidence.append(
            probe.run(
                platform,
                Case(
                    "authorized_domain_mcp_client",
                    header=bearer(tokens[platform]["mcp"]),
                    binding_reads=1,
                    probe_calls=1,
                ),
            )
        )
        evidence.append(
            probe.run(
                platform,
                Case(
                    "cross_domain",
                    namespace=LOGISTICS,
                    header=bearer(tokens[platform]["web"]),
                    status=403,
                    layer="cedar-denied",
                    binding_reads=1,
                    probe_calls=0,
                ),
            )
        )
        for case in rejection_cases(tokens[platform]["web"], tokens[platform]["id"]):
            evidence.append(probe.run(platform, case))
        evidence.append(
            probe.run(
                platform,
                Case(
                    "foreign_issuer_token",
                    header=bearer(tokens["casdoor" if platform == "keycloak" else "keycloak"]["web"]),
                    status=401,
                    layer="authentication-failed",
                    binding_reads=0,
                ),
            )
        )
        if platform == "casdoor":
            evidence.append(
                probe.run(
                    platform,
                    Case(
                        "client_id_audience_fallback",
                        header=bearer(tokens["casdoor"]["no_resource"]),
                        status=401,
                        layer="authentication-failed",
                        binding_reads=0,
                    ),
                )
            )
    finally:
        probe.close()
    return evidence


def expired_keycloak_token(keycloak: ModuleType) -> str:
    """One real Keycloak token that is already past its expiry.

    The live acceptance clients carry a client-level ``access.token.lifespan``
    override, so the realm-wide lifespan has no effect on them. The override is
    shortened for this single login and restored immediately afterwards.
    """
    headers = {"Authorization": f"Bearer {keycloak.admin_token()}", "Content-Type": "application/json"}
    clients_url = f"{KEYCLOAK_BASE}/admin/realms/{KEYCLOAK_REALM}/clients"
    listing = requests.get(f"{clients_url}?clientId={keycloak.CLIENT_WEB}", headers=headers, timeout=15)
    listing.raise_for_status()
    client = next(entry for entry in listing.json() if entry.get("clientId") == keycloak.CLIENT_WEB)
    original = dict(client.get("attributes") or {})
    client_url = f"{clients_url}/{client['id']}"
    shortened = {**original, "access.token.lifespan": "5"}
    requests.put(
        client_url,
        headers=headers,
        data=json.dumps({**client, "attributes": shortened}),
        timeout=15,
    ).raise_for_status()
    try:
        tokens = keycloak.login(KEYCLOAK_REALM, keycloak.CLIENT_WEB, keycloak.REDIRECT_WEB)
        claims = keycloak.decode(tokens.access_token)
        log(f"keycloak short-lived token lifespan: {int(claims['exp']) - int(claims['iat'])}s")
        time.sleep(7)
        if float(claims["exp"]) > time.time():
            raise SystemExit("short-lived token is not expired; the client lifespan override was not applied")
        return tokens.access_token
    finally:
        requests.put(
            client_url,
            headers=headers,
            data=json.dumps({**client, "attributes": original}),
            timeout=15,
        ).raise_for_status()
        log(f"keycloak client {keycloak.CLIENT_WEB} access.token.lifespan restored")


def collect_tokens(keycloak: Any, casdoor: Any) -> dict[str, dict[str, str]]:
    """Real logins for both platforms; tokens never leave this process."""
    keycloak.TEST_USER = KEYCLOAK_USER
    keycloak.TEST_PASSWORD = os.environ["COA_VSAUTH02_TEST_PASSWORD"]
    keycloak_web = keycloak.login(KEYCLOAK_REALM, keycloak.CLIENT_WEB, keycloak.REDIRECT_WEB)
    keycloak_mcp = keycloak.login(KEYCLOAK_REALM, keycloak.CLIENT_MCP, keycloak.REDIRECT_MCP)
    casdoor_web = casdoor.login(casdoor.CLIENT_WEB, casdoor.REDIRECT_WEB)
    casdoor_mcp = casdoor.login(casdoor.CLIENT_MCP, casdoor.REDIRECT_MCP)
    casdoor_plain = casdoor.login(casdoor.CLIENT_WEB, casdoor.REDIRECT_WEB, resource=None)
    return {
        "keycloak": {
            "web": keycloak_web.access_token,
            "mcp": keycloak_mcp.access_token,
            "id": keycloak_web.id_token,
            "sub": str(keycloak_web.claims["sub"]),
        },
        "casdoor": {
            "web": casdoor_web.access_token,
            "mcp": casdoor_mcp.access_token,
            "id": casdoor_web.id_token,
            "no_resource": casdoor_plain.access_token,
            "sub": str(casdoor_web.claims["sub"]),
        },
    }


def serve_browser_phase(paths: dict[str, Path], tokens: dict[str, dict[str, str]]) -> None:
    """Bind both subjects and keep one probe up for the browser acceptance suite."""
    for platform in ("keycloak", "casdoor"):
        bind_subject(platform, paths, tokens)
    probe = Probe("browser", paths["both"], paths["trust"], port=BROWSER_PROBE_PORT)
    log(f"browser probe ready on http://127.0.0.1:{BROWSER_PROBE_PORT} (both issuers); Ctrl-C to stop")
    try:
        probe.wait()
    except KeyboardInterrupt:
        pass
    finally:
        probe.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-expired", action="store_true", help="skip the Keycloak expired-token case")
    parser.add_argument(
        "--serve",
        action="store_true",
        help="prepare, bind both subjects and keep one probe running for the browser suite",
    )
    args = parser.parse_args()

    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"missing environment: {', '.join(missing)}")

    keycloak = load_module("vs_auth02_login", REPO_ROOT / "scripts/vs-auth-02/acceptance/login.py")
    casdoor = load_module("vs_auth03_casdoor_login", REPO_ROOT / "scripts/vs-auth-03/casdoor/login.py")

    paths = prepare()
    ensure_keycloak_user(keycloak)
    tokens = collect_tokens(keycloak, casdoor)
    log(f"keycloak sub={tokens['keycloak']['sub']} casdoor sub={tokens['casdoor']['sub']}")

    if args.serve:
        serve_browser_phase(paths, tokens)
        return

    evidence: list[Evidence] = []
    evidence += run_platform("keycloak", paths, tokens)
    evidence += run_platform("casdoor", paths, tokens)

    if not args.skip_expired:
        expired = expired_keycloak_token(keycloak)
        probe = Probe("keycloak-expired", paths["keycloak"], paths["trust"])
        try:
            evidence.append(
                probe.run(
                    "keycloak",
                    Case(
                        "expired_token",
                        header=bearer(expired),
                        status=401,
                        layer="authentication-failed",
                        binding_reads=0,
                    ),
                )
            )
        finally:
            probe.close()

    probe = Probe("switch-back", paths["keycloak"], paths["trust"])
    try:
        evidence.append(
            probe.run(
                "keycloak",
                Case(
                    "switch_back_original_user",
                    header=bearer(tokens["keycloak"]["web"]),
                    binding_reads=1,
                    probe_calls=1,
                ),
            )
        )
        evidence.append(
            probe.run(
                "keycloak",
                Case(
                    "switch_back_casdoor_token_rejected",
                    header=bearer(tokens["casdoor"]["web"]),
                    status=401,
                    layer="authentication-failed",
                    binding_reads=0,
                ),
            )
        )
    finally:
        probe.close()

    for platform in ("keycloak", "casdoor"):
        probe = Probe(f"{platform}-nojwks", paths[f"{platform}-nojwks"], paths["trust"])
        try:
            evidence.append(
                probe.run(
                    platform,
                    Case(
                        "jwks_unavailable",
                        header=bearer(tokens[platform]["web"]),
                        status=503,
                        layer="service-unavailable",
                        binding_reads=0,
                        probe_calls=0,
                    ),
                )
            )
        finally:
            probe.close()

    summary = {
        "change": "vs-auth-003-casdoor-oidc",
        "task": "2.1",
        "principal": PRINCIPAL,
        "authorized_domain": RETAIL,
        "cross_domain": LOGISTICS,
        "keycloak_issuer": KEYCLOAK_ISSUER,
        "keycloak_subject": tokens["keycloak"]["sub"],
        "casdoor_subject": tokens["casdoor"]["sub"],
        "cases": len(evidence),
        "passed": sum(1 for item in evidence if item.passed),
        "failed": [item.name for item in evidence if not item.passed],
        "evidence": [item.__dict__ for item in evidence],
    }
    write_json(OUT / "summary.json", summary)

    for item in evidence:
        mark = "PASS" if item.passed else "FAIL"
        print(f"{mark} [{item.platform}] {item.name}: {item.status} {item.reject_layer or 'allowed'}", flush=True)
        for failure in item.failures:
            print(f"     {failure}", flush=True)
    log(f"{summary['passed']}/{summary['cases']} cases passed; summary: {OUT / 'summary.json'}")
    if summary["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
