# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Group 5 live acceptance driver: real ExtendDB, real Fuseki, real stdio processes.

The driver builds a disposable dual-domain environment and executes the task
5.1-5.4 acceptance path end to end:

1. ``coa-auth init`` seeds the authorization tables on a pinned ExtendDB image.
2. Two domains (retail, logistics) are registered in a real LocalControl state
   directory and their ontologies are loaded into one shared Fuseki TDB2 dataset
   through the deploy identity, which is then sealed to the read-only config.
3. Real ``authorized_stdio`` MCP processes (stdio_client) run per scenario; the
   C07 revocation scenario keeps two processes alive across a real ``revoke``
   and records each process's first post-delete decision.

Evidence is written as JSONL records plus a summary JSON. Credentials stay in
the environment; evidence carries no secrets.

Usage (from the repo root, via uv so the workspace packages resolve)::

    export COA_AUTH_ACCESS_KEY_ID=... COA_AUTH_SECRET_ACCESS_KEY=...
    uv run python scripts/vs-auth-01/run_group5.py --output /tmp/vs-auth01-g5
"""

from __future__ import annotations

import argparse
import asyncio
import http.client
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTENDDB_IMAGE = "extenddb/extenddb-dev@sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074"
FUSEKI_IMAGE = "openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2"
FUSEKI_PORT = 13031
EXTENDDB_PORT = 18080
OPERATOR = "vs-auth01"  # must match the unit-test module it imports
RETAIL_UUID = "11111111-1111-4111-8111-111111111111"
LOGISTICS_UUID = "22222222-2222-4222-8222-222222222222"
COLD_UUID = "4c7a1e92-8b3d-4f0a-9c15-2e6d7a4b1c08"
READER_USER = "coa-reader"
READER_PASSWORD = "g5-reader-acceptance"
DEPLOY_PASSWORD = "g5-deploy-acceptance"


class Driver:
    """Lifecycle and evidence helpers for one acceptance run."""

    def __init__(self, output: Path, run_id: str) -> None:
        self.output = output
        self.run_id = run_id
        self.state_dir = output / "state"
        self.config_dir = output / "fuseki"
        self.manifest: list[str] = []
        self.volumes: list[str] = []
        self.records: list[dict[str, Any]] = []

    # ── evidence ───────────────────────────────────────────────────────────

    def record(self, case: str, expected: str, actual: str, **detail: Any) -> None:
        entry = {"case": case, "expected": expected, "actual": actual, "run_id": self.run_id, **detail}
        self.records.append(entry)
        print(json.dumps(entry, ensure_ascii=False))

    def save(self, summary: dict[str, Any]) -> None:
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output / "evidence.jsonl").write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in self.records) + "\n", encoding="utf-8"
        )
        (self.output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    # ── container lifecycle ────────────────────────────────────────────────

    def _run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(args, capture_output=True, text=True, check=False)
        if check and result.returncode != 0:
            raise RuntimeError(f"command failed ({result.returncode}): {' '.join(args)}\n{result.stderr[-800:]}")
        return result

    def docker_up(self, name: str, image: str, *options: str, command: list[str] | None = None) -> None:
        args = ["docker", "run", "-d", "--name", name, *options, image, *(command or [])]
        self._run("docker", "rm", "-f", name, check=False)
        self._run(*args)
        self.volumes.append(f"{name}-data")
        self.manifest.append(name)
        self.volumes.append(f"{name}-data")

    def docker_down(self) -> None:
        for name in reversed(self.manifest):
            self._run("docker", "rm", "-f", name, check=False)
        for volume in reversed(self.volumes):
            self._run("docker", "volume", "rm", volume, check=False)
        self.manifest.clear()
        self.volumes.clear()

    def wait_extenddb(self, timeout_s: float = 60.0) -> None:
        deadline = time.monotonic() + timeout_s
        probe = (
            "import boto3;from botocore.config import Config;"
            "boto3.client('dynamodb',region_name='us-east-1',"
            "endpoint_url='http://127.0.0.1:18080',"
            "config=Config(connect_timeout=2,read_timeout=5,retries={'max_attempts':0})).list_tables()"
        )
        env = dict(os.environ)
        env.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        env.setdefault("AWS_ACCESS_KEY_ID", env.get("COA_AUTH_ACCESS_KEY_ID", ""))
        env.setdefault("AWS_SECRET_ACCESS_KEY", env.get("COA_AUTH_SECRET_ACCESS_KEY", ""))
        last_error = ""
        while time.monotonic() < deadline:
            result = subprocess.run([sys.executable, "-c", probe], capture_output=True, env=env, check=False)
            if result.returncode == 0:
                return
            last_error = (result.stderr or b"").decode(errors="replace")[-400:]
            time.sleep(1.0)
        raise RuntimeError(f"ExtendDB did not become ready; last probe error: {last_error}")

    def wait_fuseki(self, name: str, timeout_s: float = 90.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{FUSEKI_PORT}/$/ping", timeout=2) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError, http.client.HTTPException):
                # The JVM closes early connections during startup; retry until ready.
                pass
            time.sleep(1.0)
        raise RuntimeError(f"Fuseki container {name} did not become ready")

    # ── environment construction ───────────────────────────────────────────

    def _load_group5_module(self) -> SimpleNamespace:
        """Import the unit-test module as the single source of graph fixtures."""
        source = REPO_ROOT / "packages/mcp-server/tests/unit/test_dual_domain_integration.py"
        spec = importlib.util.spec_from_file_location("vs_auth01_g5_fixtures", source)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module  # type: ignore[return-value]

    def build_control_state(self, module: Any) -> dict[str, list[str]]:
        from coa_ontology.local import LocalArtifacts, LocalControl, initialize_state

        initialize_state(self.state_dir, RETAIL_UUID, module.RETAIL, operator=OPERATOR)
        initialize_state(self.state_dir, LOGISTICS_UUID, module.LOGISTICS, operator=OPERATOR)
        initialize_state(self.state_dir, COLD_UUID, module.COLD, operator=OPERATOR)
        control = LocalControl(self.state_dir / "control.sqlite3", admin_operators=frozenset({OPERATOR}))
        artifacts = LocalArtifacts(self.state_dir)
        try:
            graphs = {
                "retail": module._seed_domain(artifacts, control, module.RETAIL, "A", module.RETAIL_SOURCES),
                "logistics": module._seed_domain(artifacts, control, module.LOGISTICS, "A", module.LOGISTICS_SOURCES),
            }
            for domain in (module.RETAIL, module.LOGISTICS):
                control.set_active(
                    domain,
                    "A",
                    expected_seq=0,
                    operator=OPERATOR,
                    dataset="tdb-coa",
                    read_endpoint=f"http://127.0.0.1:{FUSEKI_PORT}/coa/query",
                )
        finally:
            control.close()
        return graphs

    def write_trust_config(self, module: Any) -> Path:
        from coa_mcp.local_auth.identity import GroupRecord, PrincipalRecord, TrustConfig, atomic_save

        principals = {
            p.alias: PrincipalRecord(user_id=p.user_id, email=p.email, email_verified=bool(p.email), enabled=True)
            for p in module.fixtures.PRINCIPALS
        }
        groups = {"retail-stewards": GroupRecord("retail-stewards", True, frozenset({"bob"}))}
        path = self.output / "trust.json"
        atomic_save(TrustConfig(principals=principals, groups=groups), path)
        return path

    def cli_env(self, trust_path: Path) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "COA_AUTH_ENDPOINT_PORT": str(EXTENDDB_PORT),
                "COA_AUTH_TRUST_CONFIG": str(trust_path),
                "PYTHONPATH": ":".join(
                    [
                        "packages/mcp-server/src",
                        "packages/context-manager/src",
                        "packages/ontology-engine/src",
                        "libs/common/src",
                        "libs/model-runtime/src",
                        "packages/control-plane/src",
                        "packages/data-layer/src",
                    ]
                ),
            }
        )
        return env

    def cli(self, env: dict[str, str], *args: str) -> dict[str, Any]:
        result = subprocess.run(
            [sys.executable, "-m", "coa_mcp.local_auth.cli", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"coa-auth {' '.join(args)} failed: {result.stderr[-500:]}")
        return json.loads(result.stdout)

    # ── Fuseki loading and sealing ─────────────────────────────────────────

    def _fuseki_volumes(self) -> list[str]:
        return ["-v", f"{self.config_dir}:/etc/coa-fuseki:ro"]

    def load_fuseki(self, module: Any) -> None:
        """Load both domains' graphs through the deploy identity, then seal read-only."""
        import base64

        config_dir = REPO_ROOT / "deploy/macos/vs01/fuseki"
        rendered = self.config_dir
        rendered.mkdir(parents=True, exist_ok=True)
        for name in ("coa-deploy.ttl", "coa-online.ttl"):
            (rendered / name).write_text((config_dir / name).read_text(encoding="utf-8"), encoding="utf-8")
        shiro = (config_dir / "shiro.ini").read_text(encoding="utf-8")
        shiro = shiro.replace("${COA_READER_PASSWORD}", READER_PASSWORD).replace(
            "${COA_DEPLOY_PASSWORD}", DEPLOY_PASSWORD
        )
        (rendered / "shiro.ini").write_text(shiro, encoding="utf-8")

        loader = "vs-auth01-g5-fuseki-load"
        loader_volume = f"{loader}-data"
        # The image refuses to start without FUSEKI_MANAGE_SHIRO=false plus a
        # shiro.ini at $FUSEKI_BASE, which is the volume root (a bind mount onto
        # the volume path loses the race with prepare_base, per VS01 compose).
        self._run("docker", "volume", "create", loader_volume)
        self.volumes.append(loader_volume)
        self._run(
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "/bin/sh",
            "-v",
            f"{loader_volume}:/fuseki",
            "-v",
            f"{self.config_dir}:/seed:ro",
            FUSEKI_IMAGE,
            "-c",
            "cp /seed/shiro.ini /fuseki/shiro.ini",
        )
        self.docker_up(
            loader,
            FUSEKI_IMAGE,
            "-e",
            "FUSEKI_MANAGE_SHIRO=false",
            "-p",
            f"127.0.0.1:{FUSEKI_PORT}:3030",
            *self._fuseki_volumes(),
            "-v",
            f"{loader_volume}:/fuseki",
            command=["--", "/jena-fuseki/fuseki-server", "--config=/etc/coa-fuseki/coa-deploy.ttl"],
        )
        self.wait_fuseki(loader)
        auth = base64.b64encode(f"coa-deploy:{DEPLOY_PASSWORD}".encode()).decode()
        for domain, sources in (("retail", module.RETAIL_SOURCES), ("logistics", module.LOGISTICS_SOURCES)):
            for name, turtle in sources.items():
                iri = module.graph_iri_for(domain, name)
                request = urllib.request.Request(
                    f"http://127.0.0.1:{FUSEKI_PORT}/coa/data?graph={iri}",
                    data=turtle.encode("utf-8"),
                    method="PUT",
                    headers={"Authorization": f"Basic {auth}", "Content-Type": "text/turtle"},
                )
                with urllib.request.urlopen(request, timeout=30) as response:
                    assert response.status in (200, 201), f"GSP PUT failed for {iri}"
        # Stop the loader but keep its volume: the sealed online container reads
        # the same TDB2 directory through the read-only config.
        self._run("docker", "rm", "-f", loader, check=False)
        self.manifest.remove(loader)

        online = "vs-auth01-g5-fuseki-online"
        self.docker_up(
            online,
            FUSEKI_IMAGE,
            "-e",
            "FUSEKI_MANAGE_SHIRO=false",
            "-p",
            f"127.0.0.1:{FUSEKI_PORT}:3030",
            *self._fuseki_volumes(),
            "-v",
            f"{loader_volume}:/fuseki",
            command=["--", "/jena-fuseki/fuseki-server", "--config=/etc/coa-fuseki/coa-online.ttl"],
        )
        self.wait_fuseki(online)

    # ── stdio sessions ─────────────────────────────────────────────────────

    def stdio_params(self, trust_path: Path, subject: str, namespace_id: str) -> Any:
        from mcp import StdioServerParameters

        return StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "coa_mcp.authorized_stdio",
                "--state",
                str(self.state_dir),
                "--namespace-id",
                namespace_id,
                "--trust-config",
                str(trust_path),
                "--subject",
                subject,
            ],
            env={
                "COA_AUTH_ENDPOINT_PORT": str(EXTENDDB_PORT),
                "COA_AUTH_ACCESS_KEY_ID": os.environ["COA_AUTH_ACCESS_KEY_ID"],
                "COA_AUTH_SECRET_ACCESS_KEY": os.environ["COA_AUTH_SECRET_ACCESS_KEY"],
                "COA_VS01_READER_USER": READER_USER,
                "COA_VS01_READER_PASSWORD": READER_PASSWORD,
                "PYTHONPATH": self.cli_env(trust_path)["PYTHONPATH"],
            },
        )


async def _call(client: Any, namespace_id: str, **params: Any) -> dict[str, Any]:
    result = await client.call_tool("describe_schema", {"namespaceId": namespace_id, **params})
    return result.structuredContent["result"]


async def run_scenarios(driver: Driver, module: Any, trust_path: Path) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    env = driver.cli_env(trust_path)
    retail_params = driver.stdio_params(trust_path, "bob", RETAIL_UUID)
    logistics_params = driver.stdio_params(trust_path, "bob", LOGISTICS_UUID)

    # 5.1/5.2: Bob's retail session reads the schema; the logistics binding denies.
    async with stdio_client(retail_params) as (read, write), ClientSession(read, write) as retail_session:
        await retail_session.initialize()
        tools = [tool.name for tool in (await retail_session.list_tools()).tools]
        driver.record("S2-tools", "only describe_schema", json.dumps(tools))
        started = time.monotonic()
        retail = await _call(retail_session, RETAIL_UUID)
        latency_ms = int((time.monotonic() - started) * 1000)
        assert retail["state"] == "OK", retail
        order_props = sorted(
            p["uri"].rsplit("#", 1)[1]
            for c in retail["classes"]
            if c["uri"] == module.EX + "Order"
            for p in c["properties"]
        )
        customer_props = sorted(
            p["uri"].rsplit("#", 1)[1]
            for c in retail["classes"]
            if c["uri"] == module.EX + "Customer"
            for p in c["properties"]
        )
        driver.record(
            "S1-retail-allowed",
            "allowed with version A and retail-only properties",
            f"version={retail['ontologyVersion']}; order={order_props}; "
            f"customer={customer_props}; latency_ms={latency_ms}",
            classes=len(retail["classes"]),
        )

        async with stdio_client(logistics_params) as (lread, lwrite), ClientSession(lread, lwrite) as logistics_session:
            await logistics_session.initialize()
            denied = await _call(logistics_session, LOGISTICS_UUID)
            driver.record(
                "S2-bob-logistics-denied",
                "NAMESPACE_UNAVAILABLE with zero graph reads",
                denied["code"],
            )

    # 5.1: David's logistics session records the logistics-only property set for
    # the same shared IRIs, proving neither domain's schema mixes in the other.
    david_params = driver.stdio_params(trust_path, "david", LOGISTICS_UUID)
    async with stdio_client(david_params) as (dread, dwrite), ClientSession(dread, dwrite) as david_session:
        await david_session.initialize()
        logistics = await _call(david_session, LOGISTICS_UUID)
        assert logistics["state"] == "OK", logistics
        logistics_order = sorted(
            p["uri"].rsplit("#", 1)[1]
            for c in logistics["classes"]
            if c["uri"] == module.EX + "Order"
            for p in c["properties"]
        )
        logistics_customer = sorted(
            p["uri"].rsplit("#", 1)[1]
            for c in logistics["classes"]
            if c["uri"] == module.EX + "Customer"
            for p in c["properties"]
        )
        driver.record(
            "S1-logistics-allowed",
            "allowed with version A and logistics-only properties",
            f"version={logistics['ontologyVersion']}; order={logistics_order}; customer={logistics_customer}",
            classes=len(logistics["classes"]),
        )

    # 5.2: Alice's logistics analyst role is a Cedar denial, not an empty grant.
    grant = driver.cli(
        env,
        "grant",
        "--principal-type",
        "User",
        "--principal-id",
        "alice",
        "--role",
        "data-analyst",
        "--resource-type",
        "Namespace",
        "--resource-id",
        LOGISTICS_UUID,
    )
    assert "PK" in grant and "SK" in grant, grant
    check = driver.cli(env, "check", "--user-id", "alice", "--namespace-id", LOGISTICS_UUID)
    driver.record(
        "S2-alice-analyst-cedar-denial",
        "deny with data-analyst reaching Cedar, zero probes",
        f"allowed={check['allowed']}; roles={check['resource_roles']}; base_reads={check['base_reads']}",
    )

    # 5.3 (C07): two live processes, real revokes, immediate first decisions.
    # First create the overlapping direct grant so Bob holds group + direct.
    driver.cli(
        env,
        "grant",
        "--principal-type",
        "User",
        "--principal-id",
        "bob",
        "--role",
        "data-steward",
        "--resource-type",
        "Namespace",
        "--resource-id",
        RETAIL_UUID,
    )
    warm_params = driver.stdio_params(trust_path, "bob", RETAIL_UUID)
    async with stdio_client(retail_params) as (aread, awrite), ClientSession(aread, awrite) as session_a:
        await session_a.initialize()
        assert (await _call(session_a, RETAIL_UUID))["state"] == "OK"
        async with stdio_client(warm_params) as (bread, bwrite), ClientSession(bread, bwrite) as session_b:
            await session_b.initialize()
            assert (await _call(session_b, RETAIL_UUID))["state"] == "OK"
            # Step 1: revoke one of the two overlapping grants; the remaining
            # direct grant must keep authorizing the next request.
            driver.cli(
                env,
                "revoke",
                "--principal-type",
                "Group",
                "--principal-id",
                "retail-stewards",
                "--role",
                "data-steward",
                "--resource-type",
                "Namespace",
                "--resource-id",
                RETAIL_UUID,
            )
            overlap = await _call(session_a, RETAIL_UUID)
            driver.record(
                "S3-c07-overlap",
                "remaining direct grant keeps authorizing after partial revocation",
                str(overlap.get("code") or overlap.get("state")),
            )
            # Step 2: revoke the last grant while both processes are ready.
            driver.cli(
                env,
                "revoke",
                "--principal-type",
                "User",
                "--principal-id",
                "bob",
                "--role",
                "data-steward",
                "--resource-type",
                "Namespace",
                "--resource-id",
                RETAIL_UUID,
            )
            first_a = await _call(session_a, RETAIL_UUID)
            first_b = await _call(session_b, RETAIL_UUID)
            driver.record(
                "S3-c07-first-decisions",
                "both processes deny on the first post-delete retry",
                f"A={first_a['code']}; B={first_b['code']}",
            )
            second_a = await _call(session_a, RETAIL_UUID)
            driver.record(
                "S3-c07-stable",
                "denial persists after index convergence",
                second_a["code"],
            )

    # 5.4: re-granting restores access on the first request after convergence.
    driver.cli(
        env,
        "grant",
        "--principal-type",
        "Group",
        "--principal-id",
        "retail-stewards",
        "--role",
        "data-steward",
        "--resource-type",
        "Namespace",
        "--resource-id",
        RETAIL_UUID,
    )
    async with stdio_client(retail_params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        restored = await _call(session, RETAIL_UUID)
        driver.record(
            "S4-restore",
            "allowed again on the first post-grant request",
            str(restored.get("code") or restored.get("state")),
        )

    # 5.4: undeployed domain denies with zero graph reads; enabled principal required.
    eve_params = driver.stdio_params(trust_path, "eve", COLD_UUID)
    async with stdio_client(eve_params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        cold = await _call(session, COLD_UUID)
        driver.record("S4-undeployed", "NAMESPACE_UNAVAILABLE with zero graph reads", cold["code"])

    return {"records": len(driver.records)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--run-id", default="g5-live")
    args = parser.parse_args()

    src_dirs = [
        "packages/mcp-server/src",
        "packages/context-manager/src",
        "packages/ontology-engine/src",
        "libs/common/src",
        "libs/model-runtime/src",
        "packages/control-plane/src",
        "packages/data-layer/src",
    ]
    sys.path[:0] = [str(REPO_ROOT / d) for d in src_dirs]

    output = Path(args.output)
    # The state directory and trust config are rebuilt every run; evidence is overwritten.
    import shutil

    for stale in (output / "state", output / "fuseki", output / "trust.json"):
        if stale.is_dir():
            shutil.rmtree(stale)
        elif stale.exists():
            stale.unlink()

    driver = Driver(output, args.run_id)
    module = driver._load_group5_module()
    started = time.monotonic()
    try:
        extenddb = "vs-auth01-g5-extenddb"
        driver.docker_up(
            extenddb,
            EXTENDDB_IMAGE,
            "-p",
            f"127.0.0.1:{EXTENDDB_PORT}:18080",
            "-v",
            f"{extenddb}-data:/var/lib/extenddb",
        )
        driver.wait_extenddb()

        trust_path = driver.write_trust_config(module)
        init = driver.cli(driver.cli_env(trust_path), "init")
        driver.record(
            "S0-init",
            "two tables, seven policies, eight grants",
            f"policies={init['policies']}; grants={init['grants']}; digest={init['policy_digest'][:12]}",
        )

        driver.load_fuseki(module)
        graphs = driver.build_control_state(module)
        driver.record(
            "S1-graph-sets",
            "retail and logistics release A graph sets",
            json.dumps({k: len(v) for k, v in graphs.items()}),
        )

        summary = asyncio.run(run_scenarios(driver, module, trust_path))
        summary["elapsed_s"] = round(time.monotonic() - started, 1)
        driver.save(summary)
        print(f"acceptance complete: {summary}")
    finally:
        driver.docker_down()


if __name__ == "__main__":
    main()
