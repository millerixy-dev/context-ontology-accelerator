# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VS-POC-01 验证驱动入口。所有原生模块经 poc_driver.runtime 导入。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from poc_driver import authz as authz_module  # noqa: E402
from poc_driver import faults as faults_module  # noqa: E402
from poc_driver import p01 as p01_module  # noqa: E402
from poc_driver import watcher as watcher_module  # noqa: E402
from poc_driver import writes as writes_module  # noqa: E402
from poc_driver.backends import (  # noqa: E402
    assert_existing_unchanged,
    build_spec,
    existing_resources,
    restart,
    start,
    stop,
)
from poc_driver.config import DEFAULT_BASELINE, DOMAINS  # noqa: E402
from poc_driver.environment import BACKENDS, from_process_env  # noqa: E402
from poc_driver.evidence import EvidenceWriter, RunManifest, redact  # noqa: E402
from poc_driver.report import summarize  # noqa: E402
from poc_driver.runtime import prepare  # noqa: E402
from poc_driver.signature import probe as signature_probe  # noqa: E402


def _endpoint(alias: str):
    if alias not in BACKENDS:
        raise SystemExit(f"未知后端别名: {alias}")
    return BACKENDS[alias]


def _credentials() -> dict[str, str]:
    missing = [name for name in ("VS_POC_ACCESS_KEY_ID", "VS_POC_SECRET_ACCESS_KEY") if not os.environ.get(name)]
    if missing:
        raise SystemExit("缺少凭据环境变量: " + ", ".join(missing))
    return {
        "access_key_id": os.environ["VS_POC_ACCESS_KEY_ID"],
        "secret_access_key": os.environ["VS_POC_SECRET_ACCESS_KEY"],
    }


def _preflight(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    env = from_process_env(endpoint)
    report = prepare(Path(args.baseline), env, backend_alias=args.backend)
    print(
        json.dumps(
            {
                "commit": report.commit,
                "python": report.python,
                "platform": report.platform,
                "versions": report.versions,
                "origins": report.origins,
                "policy_digests": report.policy_digests,
                "lock_digest": report.lock_digest,
                "errors": report.errors,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _backend_up(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    from_process_env(endpoint)  # 校验端点与凭据配置，失败时不创建资源
    spec = build_spec(args.backend, args.run_id)
    before_containers, before_volumes = existing_resources()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest(
        run_id=args.run_id,
        backend=args.backend,
        before_containers=sorted(before_containers),
        before_volumes=sorted(before_volumes),
        path=output / f"manifest-{args.backend}.json",
    )
    manifest.save()
    start(spec, manifest, credentials=_credentials())
    print(
        json.dumps(
            {
                "run_id": args.run_id,
                "backend": args.backend,
                "endpoint": endpoint.url,
                "container": spec.container,
                "volume": spec.volume,
                "image": spec.image,
                "manifest": str(manifest.path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _load_manifest(path: Path) -> RunManifest:
    data = json.loads(path.read_text(encoding="utf-8"))
    return RunManifest(
        run_id=data["run_id"],
        backend=data["backend"],
        created=data["created"],
        before_containers=data.get("before_containers", []),
        before_volumes=data.get("before_volumes", []),
        path=path,
    )


def _backend_down(args: argparse.Namespace) -> None:
    manifest = _load_manifest(Path(args.manifest))
    spec = build_spec(manifest.backend, manifest.run_id)
    stop(spec, manifest)
    assert_existing_unchanged((set(manifest.before_containers), set(manifest.before_volumes)))
    print(json.dumps({"cleaned": manifest.run_id, "backend": manifest.backend}, ensure_ascii=False))


def _signature(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    env = from_process_env(endpoint)
    report = prepare(Path(args.baseline), env, backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    credentials = _credentials()
    result = signature_probe(
        endpoint_url=endpoint.url,
        region=env["AWS_REGION"],
        access_key_id=credentials["access_key_id"],
        secret_access_key=credentials["secret_access_key"],
    )
    output = Path(args.output)
    writer = EvidenceWriter(output / "signature.jsonl", args.run_id, args.backend)
    writer.record(
        f"SIG-{args.backend}-{args.expect}",
        stage="signature",
        expected=args.expect,
        actual=result["outcome"],
        error_type=result["error_type"],
        notes=result["error_message"],
    )
    print(json.dumps(result, ensure_ascii=False))


def _case_runner(args: argparse.Namespace, module: object, case_id: str) -> None:
    endpoint = _endpoint(args.backend)
    report = prepare(Path(args.baseline), from_process_env(endpoint), backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    output = Path(args.output)
    writer = EvidenceWriter(output / f"{case_id}.jsonl", args.run_id, args.backend)
    result = module.run(writer)  # type: ignore[attr-defined]
    print(json.dumps(redact({"case": case_id, "backend": args.backend, "result": result}), ensure_ascii=False))


def _p01(args: argparse.Namespace) -> None:
    _case_runner(args, p01_module, "P01")


def _writes(args: argparse.Namespace) -> None:
    _case_runner(args, writes_module, "P07-P08")


def _authz(args: argparse.Namespace) -> None:
    _case_runner(args, authz_module, "P02-P05")


def _decision_cmd(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    report = prepare(Path(args.baseline), from_process_env(endpoint), backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    principal = next(item for item in authz_module.PRINCIPALS if item.alias == args.subject)
    result = authz_module.decision_once(principal, args.domain, probe=authz_module.Probe())
    print(json.dumps(redact(result), ensure_ascii=False))


def _decision_watcher(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    report = prepare(Path(args.baseline), from_process_env(endpoint), backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    result = watcher_module.serve(
        ready=Path(args.ready),
        trigger=Path(args.trigger),
        result=Path(args.result),
        subject=args.subject,
        domain=args.domain,
        decide=lambda subject, domain: authz_module.decision_once(
            next(item for item in authz_module.PRINCIPALS if item.alias == subject),
            domain,
            probe=authz_module.Probe(),
        ),
    )
    print(json.dumps(redact(result), ensure_ascii=False))


def _faults(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    report = prepare(Path(args.baseline), from_process_env(endpoint), backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    output = Path(args.output)
    writer = EvidenceWriter(output / "F01-F07.jsonl", args.run_id, args.backend)
    os.environ["VS_POC_BACKEND"] = args.backend
    os.environ["VS_POC_RUN_ID"] = args.run_id
    manifest_path = output / f"manifest-{args.backend}.json"
    spec = build_spec(args.backend, args.run_id) if manifest_path.is_file() else None
    result = faults_module.run(writer, output, spec)
    print(json.dumps(redact({"case": "F01-F07", "backend": args.backend, "result": result}), ensure_ascii=False))


def _p01_restart(args: argparse.Namespace) -> None:
    endpoint = _endpoint(args.backend)
    report = prepare(Path(args.baseline), from_process_env(endpoint), backend_alias=args.backend)
    if not report.ok:
        raise SystemExit("基线预检失败: " + ", ".join(report.errors))
    output = Path(args.output)
    manifest = _load_manifest(output / f"manifest-{args.backend}.json")
    spec = build_spec(args.backend, args.run_id)
    restart(spec, manifest, credentials=_credentials())
    writer = EvidenceWriter(output / "P01.jsonl", args.run_id, args.backend)
    verified = p01_module.verify(writer)
    paged = p01_module.pagination(writer)
    print(
        json.dumps(
            redact(
                {
                    "case": "P01-restart",
                    "result": {"verify": verified, "pagination": paged},
                }
            ),
            ensure_ascii=False,
        )
    )


def _report(args: argparse.Namespace) -> None:
    result = summarize(Path(args.output))
    path = Path(args.output) / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="VS-POC-01 本地授权兼容性验证驱动")
    commands = parser.add_subparsers(dest="command", required=True)

    preflight = commands.add_parser("preflight", help="核对基线、依赖与端点，不发起请求")
    preflight.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    preflight.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    preflight.set_defaults(handler=_preflight)

    up = commands.add_parser("backend-up", help="启动本轮后端容器")
    up.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    up.add_argument("--run-id", required=True)
    up.add_argument("--output", required=True)
    up.set_defaults(handler=_backend_up)

    down = commands.add_parser("backend-down", help="按清单清理本轮资源")
    down.add_argument("--manifest", required=True)
    down.set_defaults(handler=_backend_down)

    for name, help_text, handler in (
        ("p01", "建表、初始化与索引分页", _p01),
        ("writes", "条件更新与事务原子性", _writes),
        ("authz", "P02-P05 授权决策组合路径", _authz),
        ("faults", "F01-F07 撤权与故障注入", _faults),
        ("p01-restart", "重启后端后读回本轮数据", _p01_restart),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--backend", choices=sorted(BACKENDS), required=True)
        command.add_argument("--baseline", default=str(DEFAULT_BASELINE))
        command.add_argument("--run-id", required=True)
        command.add_argument("--output", required=True)
        command.set_defaults(handler=handler)

    decision = commands.add_parser("decision", help="单次原生授权决策，供第二进程调用")
    decision.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    decision.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    decision.add_argument("--run-id", required=True)
    decision.add_argument("--output", required=True)
    decision.add_argument("--subject", required=True)
    decision.add_argument("--domain", choices=sorted(DOMAINS), required=True)
    decision.set_defaults(handler=_decision_cmd)

    watch = commands.add_parser("decision-watcher", help="预启动就绪后按信号执行单次决策")
    watch.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    watch.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    watch.add_argument("--run-id", required=True)
    watch.add_argument("--output", required=True)
    watch.add_argument("--subject", required=True)
    watch.add_argument("--domain", choices=sorted(DOMAINS), required=True)
    watch.add_argument("--ready", required=True)
    watch.add_argument("--trigger", required=True)
    watch.add_argument("--result", required=True)
    watch.set_defaults(handler=_decision_watcher)

    report_cmd = commands.add_parser("report", help="汇总两轮脱敏证据")
    report_cmd.add_argument("--output", required=True)
    report_cmd.set_defaults(handler=_report)

    signature = commands.add_parser("signature-probe", help="记录一次存储签名请求结果")
    signature.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    signature.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    signature.add_argument("--run-id", required=True)
    signature.add_argument("--output", required=True)
    signature.add_argument("--expect", choices=("accepted", "rejected"), required=True)
    signature.set_defaults(handler=_signature)

    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
